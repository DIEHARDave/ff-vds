#!/usr/bin/env python3
"""Offline tests for ff_vds.py: protocol helpers plus an end-to-end run of the
worker thread against a fake VDS on a pseudo-terminal. Linux/WSL only
(needs pty + pyserial). Run: python3 test_ff_vds.py
"""
import os
import pty
import sys
import threading
import time
import tty

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "python"))
from ffvds import vds  # noqa: E402

STATUS_IDLE = "M14 ok. 0 A:0 0 41 24 0 0 0 0 0 0 0 B:0 0 38 25 0 0 0 0 0 0 0"


def test_helpers():
    assert vds.build_dry(2, 55, 480) == "M10 C2 L55 S480"
    assert vds.build_stop(1) == "M11 C1"
    assert vds.build_auto_dehumidify(0, True) == "M13 C0 L1"
    assert vds.build_pause(1) == "M12 C1"
    assert vds.build_clear_counters() == "M15"
    cfg = dict(A=40, B=20, C=True, D=False, E=55, F=480, G=65, H=480,
               I=80, J=480)
    assert vds.build_set_config(cfg) == \
        "M21 A40 B20 C1 D0 E55 F480 G65 H480 I80 J480"

    st = vds.parse_status(
        "M14 ok. 0 A:7 2 15 55 125 1 60 0 0 0 1 B:0 1 30 26 0 0 0 1 0 0 0")
    a = vds.chamber_from_values('A', st['chambers']['A'])
    b = vds.chamber_from_values('B', st['chambers']['B'])
    assert a['state'] == 'drying' and a['temperature'] == 55
    assert a['humidity'] == 15 and a['remaining_minutes'] == 125
    assert a['faults'] == ['fan'] and a['fault_codes'] == ['E005']
    assert a['control_state'] == 7 and a['total_drying_minutes'] == 60
    assert a['humidity_mode'] is True and b['humidity_mode'] is False
    assert b['faults'] == ['humidity_sensor']
    assert b['state'] == 'dehumidifying' and b['fault_codes'] == ['E006']
    assert st['comm_fault'] is False
    assert a['paused'] is False and a['drying'] is True
    # Paused (M12): v0 = 3, v1 stays 2 (tester, VDS firmware V1.0.3)
    st = vds.parse_status(
        "M14 ok. 0 A:3 2 12 70 118 0 150 0 0 0 0 B:0 0 29 22 0 0 50 0 0 0 0")
    a = vds.chamber_from_values('A', st['chambers']['A'])
    assert a['state'] == 'paused' and a['paused'] is True
    assert a['drying'] is False and a['remaining_minutes'] == 118
    assert vds.parse_status("M14 ok. 1 " + STATUS_IDLE[9:])['comm_fault']
    assert vds.parse_status("M14 ok.Boot") == {'bootloader': True}
    # incomplete chamber B -> dropped like the stock firmware does
    assert vds.parse_status("M14 ok. 0 A:0 0 41 24 0 0 0 0 0 0 0 B:0 1") \
        is None
    assert vds.parse_status("garbage") is None
    assert vds.parse_status(None) is None

    c = vds.parse_config("M22 ok. 40 20 1 0 55 480 65 480 80 480")
    assert c == cfg
    assert vds.parse_config("M22 err") is None
    assert vds.parse_version("M16 ok. V1.0.3_20261020") == "V1.0.3"
    assert vds.parse_version("M16 ok. V2.1") == "V2.1"
    assert vds.parse_version("M16 ok. V1.0.1") == "V1.0.1"
    assert vds.reply_ok("M10 ok.") and not vds.reply_ok("M10 error")
    print("helpers OK")


def test_status_changed():
    a24 = "M14 ok. 0 A:0 0 24 20 0 0 880 0 0 0 0 B:0 0 25 20 0 0 630 0 0 0 0"
    a25 = "M14 ok. 0 A:0 0 25 20 0 0 880 0 0 0 0 B:0 0 25 20 0 0 630 0 0 0 0"
    t19 = "M14 ok. 0 A:0 0 25 19 0 0 880 0 0 0 0 B:0 0 25 20 0 0 630 0 0 0 0"
    a26 = "M14 ok. 0 A:0 0 26 20 0 0 880 0 0 0 0 B:0 0 25 20 0 0 630 0 0 0 0"
    dry = "M14 ok. 0 A:0 2 24 20 0 0 880 0 0 0 0 B:0 0 25 20 0 0 630 0 0 0 0"
    assert not vds.status_changed(a24, a24)
    assert not vds.status_changed(a24, a25)     # humidity wobble
    assert not vds.status_changed(a25, t19)     # temperature wobble
    assert vds.status_changed(a24, a26)         # 2 % is a real change
    assert vds.status_changed(a24, dry)         # state change
    assert vds.status_changed(None, a24)        # first reply
    assert vds.status_changed(a24, None)        # lost the VDS
    assert vds.status_changed(a24, "M14 ok.Boot")
    assert vds.status_changed(a24, "garbage")
    print("status_changed OK")


class FakeVDS(threading.Thread):
    """Answers like a VDS would (per PROTOCOL.md)."""

    def __init__(self, fd):
        threading.Thread.__init__(self, daemon=True)
        self.fd = fd
        self.log = []
        self.cfg = [40, 20, 1, 0, 55, 480, 65, 480, 80, 480]
        self.state = {0: [0, 0, 41, 24, 0], 1: [0, 0, 38, 25, 0]}

    def status(self):
        def blk(n, s):
            return "%s:%d %s 0 0 0 0 0 0" % (n, s[0], " ".join(map(str, s[1:])))
        return "M14 ok. 0 %s %s" % (blk('A', self.state[0]),
                                    blk('B', self.state[1]))

    def run(self):
        buf = b''
        while True:
            try:
                data = os.read(self.fd, 256)
            except OSError:
                return
            buf += data
            while b'\n' in buf:
                line, buf = buf.split(b'\n', 1)
                cmd = line.decode().strip()
                self.log.append(cmd)
                w = cmd.split()
                if w[0] == 'M14':
                    rep = self.status()
                elif w[0] == 'M10':
                    ch, temp, mins = int(w[1][1:]), int(w[2][1:]), int(w[3][1:])
                    for c in ([0, 1] if ch == 2 else [ch]):
                        self.state[c] = [0, 2, 30, temp, mins]
                    rep = "M10 ok."
                elif w[0] == 'M11':
                    self.state[int(w[1][1:])][1] = 0
                    rep = "M11 ok."
                elif w[0] == 'M16':
                    rep = "M16 ok. V1.0.3_20261020"
                elif w[0] == 'M22':
                    rep = "M22 ok. " + " ".join(map(str, self.cfg))
                elif w[0] == 'M21':
                    self.cfg = [int(t[1:]) for t in w[1:]]
                    rep = "M21 ok."
                else:
                    rep = "%s ok." % w[0]
                # VDS firmware V1.0.1 ends replies with CR LF
                os.write(self.fd, (rep + "\r\n").encode())


class Stub:
    """Minimal stand-ins for the Klipper objects vds.VDS touches."""

    class Error(Exception):
        pass

    class Reactor:
        def __init__(self):
            self.lock = threading.Lock()

        def register_async_callback(self, cb):
            with self.lock:
                cb(time.time())

    class GCode:
        error = Exception

        def __init__(self):
            self.cmds = {}
            self.out = []

        def register_command(self, name, fn, desc=None):
            self.cmds[name] = fn

        def respond_info(self, msg):
            self.out.append(msg)

    class GCmd:
        error = Exception

        def __init__(self, gcode, params):
            self.gcode = gcode
            self.p = params

        def get(self, k, default=None):
            return self.p.get(k, default)

        def get_int(self, k, default=None, minval=None, maxval=None):
            v = self.p.get(k, default)
            if v is None:
                return None
            v = int(v)
            if (minval is not None and v < minval) or \
                    (maxval is not None and v > maxval):
                raise Exception("%s=%d out of range" % (k, v))
            return v

        def respond_info(self, msg):
            self.gcode.out.append(msg)

    class Heaters:
        def add_sensor_factory(self, name, fn):
            self.factory = fn

    class Printer:
        def __init__(self):
            self.reactor = Stub.Reactor()
            self.gcode = Stub.GCode()
            self.heaters = Stub.Heaters()
            self.handlers = {}
            self.objects = {'gcode': self.gcode}

        def get_reactor(self):
            return self.reactor

        def lookup_object(self, name, default=None):
            return self.objects.get(name, default)

        def load_object(self, config, name):
            return self.heaters

        def register_event_handler(self, ev, fn):
            self.handlers[ev] = fn

    class Config:
        error = Exception

        def __init__(self, printer, opts):
            self.printer = printer
            self.opts = opts

        def get_printer(self):
            return self.printer

        def get(self, k, default=None):
            return self.opts.get(k, default)

        def getint(self, k, default=None, **kw):
            return int(self.opts.get(k, default))

        def getfloat(self, k, default=None, **kw):
            return float(self.opts.get(k, default))

        def getboolean(self, k, default=None):
            return bool(self.opts.get(k, default))

        def getchoice(self, k, choices, default=None):
            return choices[self.opts.get(k, default)]


def wait_for(pred, timeout=5.):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_end_to_end():
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    fake = FakeVDS(master)
    fake.start()
    printer = Stub.Printer()
    cfg = Stub.Config(printer, {'serial': os.ttyname(slave),
                                'poll_interval': 0.2})
    obj = vds.VDS(cfg)
    temps = []
    sensor = printer.heaters.factory(Stub.Config(printer, {'vds_chamber': 'B'}))
    sensor.setup_callback(lambda t, v: temps.append(v))
    printer.handlers['klippy:ready']()
    g = printer.gcode

    assert wait_for(lambda: obj.status['chamber_a'] is not None), obj.status
    assert wait_for(lambda: obj.status['version'] == 'V1.0.3'), obj.status
    # The presets (M22) are read without VDS_CONFIG
    assert wait_for(lambda: obj.status['config'] is not None), obj.status
    assert obj.status['config']['E'] == 55
    assert obj.status['chamber_a']['humidity'] == 41
    assert temps and temps[-1] == 25.0

    g.cmds['VDS_DRY'](Stub.GCmd(g, {'CHAMBER': 'BOTH', 'TEMP': '55',
                                    'MINUTES': '240'}))
    assert wait_for(lambda: obj.status['chamber_b'] and
                    obj.status['chamber_b']['drying'])
    assert 'M10 C2 L55 S240' in fake.log
    assert obj.status['chamber_a']['remaining_minutes'] == 240

    for bad in ({'TEMP': '40', 'MINUTES': '240'},
                {'TEMP': '90', 'MINUTES': '240'},
                {'TEMP': '55', 'MINUTES': '30'},
                {'TEMP': '55', 'MINUTES': '2881'}):
        bad['CHAMBER'] = 'A'
        try:
            g.cmds['VDS_DRY'](Stub.GCmd(g, bad))
            raise AssertionError("VDS_DRY accepted %s" % (bad,))
        except Exception as e:
            assert 'out of range' in str(e), e

    g.cmds['VDS_PAUSE'](Stub.GCmd(g, {'CHAMBER': 'BOTH'}))
    assert wait_for(lambda: 'M12 C1' in fake.log)
    assert 'M12 C0' in fake.log
    g.cmds['VDS_CLEAR_COUNTERS'](Stub.GCmd(g, {}))
    assert wait_for(lambda: 'M15' in fake.log)

    g.cmds['VDS_STOP'](Stub.GCmd(g, {'CHAMBER': 'A'}))
    assert wait_for(lambda: not obj.status['chamber_a']['drying'])
    assert obj.status['chamber_b']['drying']

    g.cmds['VDS_CONFIG'](Stub.GCmd(g, {}))
    assert wait_for(lambda: obj.status['config'] is not None)
    g.cmds['VDS_SET_CONFIG'](Stub.GCmd(g, {'E': '50', 'F': '360'}))
    assert wait_for(lambda: obj.status['config']['E'] == 50)
    assert 'M21 A40 B20 C1 D0 E50 F360 G65 H480 I80 J480' in fake.log
    for bad in ({'E': '40'}, {'F': '30'}, {'A': '101'}):
        try:
            g.cmds['VDS_SET_CONFIG'](Stub.GCmd(g, bad))
            raise AssertionError("VDS_SET_CONFIG accepted %s" % (bad,))
        except Exception as e:
            assert 'out of range' in str(e), e

    try:
        g.cmds['VDS_SEND'](Stub.GCmd(g, {'CMD': 'M17'}))
        raise AssertionError("M17 not blocked")
    except Exception as e:
        assert 'blocked' in str(e)

    g.cmds['VDS_STATUS'](Stub.GCmd(g, {}))
    print(g.out[-1])
    printer.handlers['klippy:disconnect']()
    print("end-to-end OK")


def test_detection():
    import tempfile
    d = tempfile.mkdtemp()
    git = os.path.join(d, 'config')
    with open(git, 'w') as f:
        f.write('url = https://github.com/ghzserg/z_c5pro.git\n')
    assert vds.detect_model(git, (), ()) == 'c5'
    with open(git, 'w') as f:
        f.write('url = https://github.com/ghzserg/z_ad5x.git\n')
    assert vds.detect_model(git, (), ()) == 'ad5x'
    assert vds.detect_model(os.path.join(d, 'none'), (), ()) is None
    assert vds.detect_model(os.path.join(d, 'none'), (git,), ()) == 'c5'
    # Kiln OS (AD5X) wins over everything else
    assert vds.detect_model(git, (git,), (git,)) == 'ad5x'

    proc = os.path.join(d, 'proc')
    os.makedirs(os.path.join(proc, '12'))
    with open(os.path.join(proc, '12', 'cmdline'), 'wb') as f:
        f.write(b'/bin/sh\0-c\0sleep\0')
    assert not vds.stock_screen_running(proc)
    os.makedirs(os.path.join(proc, '13'))
    with open(os.path.join(proc, '13', 'cmdline'), 'wb') as f:
        f.write(b'gdb\0/usr/prog/PROGRAM/software/firmwareExe\0')
    assert vds.stock_screen_running(proc)

    # auto port off the C5: Klipper still starts, ff-vds stays idle
    printer = Stub.Printer()
    orig = vds.detect_model
    vds.detect_model = lambda: 'ad5x'
    try:
        obj = vds.VDS(Stub.Config(printer, {'poll_interval': 1}), 'kiln')
    finally:
        vds.detect_model = orig
    assert obj.port is None and 'serial' in obj.status['error']
    printer.handlers['klippy:ready']()
    assert obj.thread is None
    g = printer.gcode
    try:
        g.cmds['VDS_DRY'](Stub.GCmd(g, {'CHAMBER': 'A', 'TEMP': '50',
                                        'MINUTES': '60'}))
        raise AssertionError("command accepted without a port")
    except Exception as e:
        assert 'serial' in str(e)
    g.cmds['VDS_PORTS'](Stub.GCmd(g, {}))
    assert g.out[-1].startswith('VDS_PORTS') and 'Kiln' in g.out[-1]
    # A mistyped port (zero for S) must show as such, not as "no reply"
    bad = vds.VDS(Stub.Config(Stub.Printer(), {'serial': '/dev/tty04',
                                               'poll_interval': 1}), 'zmod')
    assert bad._transact('M14') is None
    bad._handle_status(None)
    assert 'does not exist' in bad.status['error'], bad.status['error']
    print("detection OK")


def test_ifs_port():
    class Obj:
        pass

    def make(extra_objects, opts):
        printer = Stub.Printer()
        printer.objects.update(extra_objects)
        o = {'serial': '/dev/ttyS4', 'poll_interval': 1}
        o.update(opts)
        obj = vds.VDS(Stub.Config(printer, o), 'zmod')
        printer.handlers['klippy:ready']()
        return obj, printer

    # Zmod zmod_ifs without the opt-in: refused, zmod_ifs untouched
    zi = Obj()
    zi.stop_thread = False
    zi.ifs = True
    obj, _ = make({'zmod_ifs': zi}, {})
    assert obj.thread is None and 'take_over_ifs_port' in obj.status['error']
    assert zi.stop_thread is False

    # with the opt-in: zmod_ifs stopped, ff-vds starts after a delay
    zi = Obj()
    zi.stop_thread = False
    zi.ifs = True
    obj, printer = make({'zmod_ifs': zi}, {'take_over_ifs_port': True})
    assert zi.stop_thread is True and zi.ifs is False
    assert obj.thread is not None and obj.start_delay == 3.
    assert 'stopped Zmod' in printer.gcode.out[-1]
    printer.handlers['klippy:disconnect']()

    # Kiln [ifs] on the same port: refused, with the fix in the message
    ki = Obj()
    ki.serial_port = '/dev/ttyS4'
    obj, _ = make({'ifs': ki}, {})
    assert obj.thread is None and 'enable: False' in obj.status['error']

    # IFS on Klipper firmware: its MCU owns the port
    obj, _ = make({'mcu ifs': Obj()}, {})
    assert obj.thread is None and 'mcu ifs' in obj.status['error']

    # Zmod's zmod_ifs moved to USB (zmod_afc_full ifs_port, a LaneTag Hub):
    # the IFS socket is free for the VDS, no opt-in, zmod_ifs keeps running
    import types
    mod = types.ModuleType('fake_zmod_ifs')
    mod.PORT = '/dev/serial/by-id/usb-Seeed_hub-if00'
    sys.modules['fake_zmod_ifs'] = mod
    ZmodIfs = type('ZmodIfs', (), {'__module__': 'fake_zmod_ifs'})
    zi = ZmodIfs()
    zi.stop_thread = False
    zi.ifs = True
    obj, printer = make({'zmod_ifs': zi}, {})
    assert obj.thread is not None, obj.status.get('error')
    assert zi.stop_thread is False and zi.ifs is True
    printer.handlers['klippy:disconnect']()
    # ... and a VDS set to that USB port is refused, even with the opt-in:
    # zmod_ifs keeps it (that is the IFS), the error names the free socket
    obj, _ = make({'zmod_ifs': zi}, {'serial': mod.PORT,
                                     'take_over_ifs_port': True})
    assert obj.thread is None and 'is free now' in obj.status['error']
    assert zi.stop_thread is False and zi.ifs is True
    # ifs_port: /dev/ttyS4 (the socket, set explicitly): still refused
    mod.PORT = '/dev/ttyS4'
    obj, _ = make({'zmod_ifs': zi}, {})
    assert obj.thread is None and 'take_over_ifs_port' in obj.status['error']
    del sys.modules['fake_zmod_ifs']

    # an IFS driver on another port does not matter
    ki = Obj()
    ki.serial_port = '/dev/ttyS4'
    obj, printer = make({'ifs': ki}, {'serial': '/dev/ttyUSB9'})
    assert obj.thread is not None
    printer.handlers['klippy:disconnect']()
    print("IFS port guard OK")


def test_entry_points():
    """Each platform's entry file loads the package with its platform."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for rel, platform in (('ff_vds.py', 'zmod'),
                          (os.path.join('extras', 'ff_vds.py'), 'kiln'),
                          (os.path.join('klipper', 'ff_vds.py'), 'klipper')):
        spec = importlib.util.spec_from_file_location(
            'entry_' + platform, os.path.join(here, rel))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        printer = Stub.Printer()
        obj = mod.load_config(Stub.Config(printer, {'serial': '/dev/null',
                                                    'poll_interval': 1}))
        assert obj.platform == platform, (rel, obj.platform)
        assert 'VDS_STATUS' in printer.gcode.cmds
    # the entry points reload the package; use the fresh one from here on
    global vds
    from ffvds import vds as fresh
    vds = fresh
    print("entry points OK")


def _pty_port(with_vds):
    """A pty whose far end is a fake VDS (or silent). Returns (path, master,
    slave_fd). The slave stays open (closing it ends the master side)."""
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    if with_vds:
        FakeVDS(master).start()
    return os.ttyname(slave), master, slave


def test_probe():
    vds_path, _, s1 = _pty_port(True)
    silent_path, _, s2 = _pty_port(False)
    busy_path, _, s3 = _pty_port(False)
    # This process has the slaves open, so they count as in use
    assert os.path.realpath(busy_path) in vds.open_device_paths()
    assert vds.probe_port(vds_path, timeout=0.5) == "V1.0.3"
    assert vds.probe_port(silent_path, timeout=0.5) is None

    printer = Stub.Printer()
    obj = vds.VDS(Stub.Config(printer, {'serial': '/dev/ttyUSB9'}))
    obj.timeout = 0.5
    g = printer.gcode
    orig = vds.list_ports, vds.open_device_paths
    vds.open_device_paths = lambda: {os.path.realpath(busy_path)}
    vds.list_ports = lambda: [(silent_path, "1a86:7523 USB Serial"),
                              (vds_path, "1a86:7523 USB Serial"),
                              (busy_path, "2e8a:0003 Klipper MCU")]
    try:
        g.cmds['VDS_PORTS'](Stub.GCmd(g, {'PROBE': '1'}))
        assert 'Probing' in g.out[-1], g.out[-1]
        assert obj.status['probe']['state'] in ('running', 'done')
        assert wait_for(lambda: g.out[-1].startswith("VDS_PORTS probe:"))
    finally:
        vds.list_ports, vds.open_device_paths = orig
    out = g.out[-1]
    print(out)
    assert "%s  VDS found, firmware V1.0.3" % vds_path in out
    assert "%s  no VDS reply" % silent_path in out
    assert "%s  skipped: another program has it open" % busy_path in out
    assert "VDS_SET_PORT PORT=%s" % vds_path in out
    assert obj.probing is False
    pr = obj.status['probe']
    assert pr['state'] == 'done' and pr['id'] == 1, pr
    assert pr['found'] == [{'port': vds_path, 'version': 'V1.0.3'}], pr
    for fd in (s1, s2, s3):
        os.close(fd)
    print("probe OK")


def test_set_port():
    import tempfile
    d = tempfile.mkdtemp()
    cfg_file = os.path.join(d, 'printer.cfg')
    port_file = os.path.join(d, vds.PORT_FILE)

    def printer():
        pr = Stub.Printer()
        pr.get_start_args = lambda: {'config_file': cfg_file}
        return pr

    orig = vds.detect_model
    vds.detect_model = lambda: 'ad5x'
    try:
        pr = printer()
        obj = vds.VDS(Stub.Config(pr, {}))
        assert obj.port is None and obj.status['port_saved'] is False
        g = pr.gcode
        for bad in ('ttyUSB0', '/dev/tty USB0'):
            try:
                g.cmds['VDS_SET_PORT'](Stub.GCmd(g, {'PORT': bad}))
                raise AssertionError("accepted %r" % (bad,))
            except Exception as e:
                assert 'must be' in str(e), e
        g.cmds['VDS_SET_PORT'](Stub.GCmd(g, {'PORT': '/dev/ttyUSB7'}))
        assert 'RESTART' in g.out[-1], g.out[-1]
        assert obj.status['restart_needed'] is True
        with open(port_file) as f:
            assert f.read() == '/dev/ttyUSB7\n'
        # After a RESTART: serial: auto (or none) uses the saved port
        obj = vds.VDS(Stub.Config(printer(), {'serial': 'auto'}))
        assert obj.port == '/dev/ttyUSB7' and obj.status['port_saved'] is True
        assert obj.status['error'] is None
        # An explicit serial: wins and refuses to save
        pr = printer()
        obj = vds.VDS(Stub.Config(pr, {'serial': '/dev/ttyS4'}))
        assert obj.port == '/dev/ttyS4' and obj.status['port_saved'] is False
        try:
            pr.gcode.cmds['VDS_SET_PORT'](Stub.GCmd(pr.gcode, {'PORT': '/dev/ttyUSB0'}))
            raise AssertionError("explicit serial: not refused")
        except Exception as e:
            assert 'Delete the serial: line' in str(e), e
        # NONE removes it
        pr = printer()
        obj = vds.VDS(Stub.Config(pr, {}))
        pr.gcode.cmds['VDS_SET_PORT'](Stub.GCmd(pr.gcode, {'PORT': 'NONE'}))
        assert not os.path.exists(port_file)
        # The Creator 5 keeps its socket
        vds.detect_model = lambda: 'c5'
        pr = printer()
        obj = vds.VDS(Stub.Config(pr, {}))
        assert obj.port == vds.C5_PORT
    finally:
        vds.detect_model = orig
    print("set port OK")


def test_kiln_ports():
    import tempfile
    d = tempfile.mkdtemp()
    try:
        cmd = os.path.join(d, 'cmdline')
        with open(cmd, 'w') as f:
            f.write("console=ttyS0 rootwait ad5x.kernel=own panic=10\n")
        assert vds.own_kernel(cmd)
        with open(cmd, 'w') as f:
            f.write("console=ttyS0 rootwait\n")
        assert not vds.own_kernel(cmd)
        assert not vds.own_kernel(os.path.join(d, 'missing'))
        by_id = os.path.join(d, 'by-id')
        os.mkdir(by_id)
        tty = os.path.join(d, 'ttyUSB0')
        open(tty, 'w').close()
        link = os.path.join(by_id, 'usb-1a86_USB_Serial-if00-port0')
        os.symlink(tty, link)
        assert vds.by_id_names(by_id) == {os.path.realpath(tty): link}
        assert vds.by_id_names(os.path.join(d, 'none')) == {}
    finally:
        import shutil
        shutil.rmtree(d)
    print("kiln ports OK")


def test_old_screen_link():
    import shutil
    import tempfile
    d = tempfile.mkdtemp()
    try:
        # No HelixScreen: nothing to do
        assert vds.remove_old_screen_link(d) is None
        plugins = os.path.join(d, 'helixscreen', 'plugins')
        os.makedirs(plugins)
        target = os.path.join(plugins, 'ff-vds')
        # The old link (dangling now that helixscreen/ is gone): removed
        os.symlink('../../mod_data/plugins/ff-vds/helixscreen/ff-vds', target)
        assert vds.remove_old_screen_link(d).startswith('removed')
        assert not os.path.lexists(target)
        # A link somewhere else, or a real folder: left alone
        os.symlink('/somewhere/else', target)
        assert vds.remove_old_screen_link(d) is None
        assert os.path.islink(target)
        os.remove(target)
        os.mkdir(target)
        assert vds.remove_old_screen_link(d) is None
        assert os.path.isdir(target)
    finally:
        shutil.rmtree(d)
    print("old screen link OK")


if __name__ == '__main__':
    test_helpers()
    test_status_changed()
    test_detection()
    test_ifs_port()
    test_entry_points()
    test_end_to_end()
    test_probe()
    test_set_port()
    test_kiln_ports()
    test_old_screen_link()
