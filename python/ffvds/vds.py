# ff-vds: Flashforge VDS filament dryer support for Klipper
#
# Talks to a Flashforge VDS over its serial link (115200 8N1, ASCII
# G-code-like commands, one reply line per command). Protocol details are in
# PROTOCOL.md. The protocol was reverse engineered from the Creator 5 stock
# screen firmware and checked against the Parallel-7 flashforge-api-docs wiki
# (VDS firmware V1.0.1). It has not been tested on hardware yet.
#
# Runs on Zmod (ff_vds.py at the top of the repository) and Kiln OS
# (extras/ff_vds.py). Serial I/O uses only the standard library: termios for
# /dev/tty* ports, usbfs for USB-serial chips on kernels without drivers
# (Kiln OS on the AD5X), named usb:<port>.
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import os
import queue
import sys
import threading
import time

from . import flash
from .transport import serial_port, usb_serial
from .transport.serial_port import SerialError

LOG = logging.getLogger('ff_vds')

# The Creator 5 has a VDS socket wired to this UART.
C5_PORT = '/dev/ttyS3'
# The AD5X's IFS socket. A VDS may use it if the socket wiring matches the
# C5's VDS socket (unconfirmed, see PROTOCOL.md).
IFS_PORT = '/dev/ttyS4'
C5_MARKERS = ('/usr/data/config/rw/general.json',)
ZMOD_GIT_CONFIG = '/usr/data/zmod/zmod/.git/config'
KILN_VERSION_FILES = ('/etc/kiln-version', '/etc/ad5x-version')
STOCK_SCREEN = 'firmwareExe'

CHAMBER_IDS = {'A': 0, 'B': 1}
STATE_NAMES = {2: 'drying', 1: 'dehumidifying'}
# v0 while a timed dry is paused (M12): heater and timer stop, v1 stays 2
# (seen on VDS firmware V1.0.3)
CONTROL_PAUSED = 3
# Status fields v7..v10 (VDS firmware V1.0.1)
FAULT_NAMES = ('humidity_sensor', 'thermistor', 'over_temperature', 'fan')
# Error codes the stock screen shows for each fault (E002..E009)
FAULT_CODES = {'A': ('E002', 'E003', 'E004', 'E005'),
               'B': ('E006', 'E007', 'E008', 'E009')}
CONFIG_KEYS = 'ABCDEFGHIJ'
CONFIG_BOOL_KEYS = 'CD'
CONFIG_HUMIDITY_KEYS = 'AB'
CONFIG_PRESETS = (('E', 'F'), ('G', 'H'), ('I', 'J'))
# Valid M10 ranges. The VDS ignores a command with a value outside them and
# sends no reply at all.
TEMP_MIN, TEMP_MAX = 45, 85
MINUTES_MIN, MINUTES_MAX = 60, 48 * 60
# The VDS gives no error replies, so a missing reply is the only sign of a
# bad command. Wait at least this long.
MIN_TIMEOUT = 2.
# The port VDS_SET_PORT saves, next to printer.cfg. Used when [ff_vds] has
# no serial: (or serial: auto) on a printer without a known VDS socket.
PORT_FILE = 'ff-vds-port.txt'
# Seconds between tries to read a still unknown version (M16) or config (M22)
INFO_RETRY = 30.
# Commands never sent through VDS_SEND
BLOCKED_RAW = ('M17',)          # enters the bootloader (VDS_FLASH sends it)
CONFIRM_RAW = ('M20',)          # factory reset
# Seconds the VDS gets to start its new firmware after an update, and tries
# to read its version then
APP_START_WAIT = 2.
VERSION_TRIES = 5
# Lines of the last update's log kept in the status
FLASH_LOG_LINES = 40


######################################################################
# Protocol helpers (no Klipper dependencies, unit tested in test_vds.py)
######################################################################

def build_dry(chamber, temp, minutes):
    return "M10 C%d L%d S%d" % (chamber, temp, minutes)

def build_stop(chamber):
    return "M11 C%d" % (chamber,)

def build_pause(chamber):
    return "M12 C%d" % (chamber,)

def build_auto_dehumidify(chamber, enable):
    return "M13 C%d L%d" % (chamber, 1 if enable else 0)

def build_set_config(cfg):
    parts = ["M21"]
    for key in CONFIG_KEYS:
        val = cfg[key]
        if key in CONFIG_BOOL_KEYS:
            val = 1 if val else 0
        parts.append("%s%d" % (key, val))
    return " ".join(parts)

def build_clear_counters():
    return "M15"

def reply_ok(line):
    return line is not None and 'ok.' in line

def _to_int(tok):
    return int(tok.strip(), 10)

def parse_status(line):
    """Parse an M14 reply. Returns a dict, or None if the frame is unusable.

    Format: M14 ok. <comm_fault> A:<v0> <v1>..<v10> B:<v0> <v1>..<v10>
    VDS firmware V1.0.1 always sends 0 for comm_fault; the stock screen
    still treats non-zero as error E001.
    """
    if line is None:
        return None
    line = line.strip()
    if 'Boot' in line:
        return {'bootloader': True}
    toks = line.split()
    if len(toks) < 3 or toks[0] != 'M14' or toks[1] != 'ok.':
        return None
    out = {'bootloader': False, 'comm_fault': False, 'chambers': {}}
    idx = 2
    if not (toks[idx].startswith('A:') or toks[idx].startswith('B:')):
        out['comm_fault'] = _to_int(toks[idx]) != 0
        idx += 1
    current = None
    for tok in toks[idx:]:
        if tok.startswith('A:') or tok.startswith('B:'):
            current = tok[0]
            vals = out['chambers'].setdefault(current, [])
            if len(tok) > 2:
                vals.append(_to_int(tok[2:]))
        elif current is not None and len(out['chambers'][current]) <= 10:
            out['chambers'][current].append(_to_int(tok))
    for name in ('A', 'B'):
        vals = out['chambers'].get(name)
        if vals is None or len(vals) < 11:
            return None   # the stock firmware drops incomplete frames too
    return out

# Humidity (v2) and temperature (v3) readings flip by 1 between polls
# while idle; a change this small is not worth a log line.
STATUS_LOG_TOLERANCE = {2: 1, 3: 1}

def status_changed(old_line, new_line):
    """True if new_line differs from old_line (the last logged M14 reply)
    by more than a 1-step humidity or temperature change."""
    if old_line == new_line:
        return False
    old, new = parse_status(old_line), parse_status(new_line)
    if (not old or not new or old.get('bootloader') or new.get('bootloader')
            or old['comm_fault'] != new['comm_fault']):
        return True
    for name in ('A', 'B'):
        for i, (a, b) in enumerate(zip(old['chambers'][name][:11],
                                       new['chambers'][name][:11])):
            if abs(a - b) > STATUS_LOG_TOLERANCE.get(i, 0):
                return True
    return False

def chamber_from_values(name, vals):
    paused = vals[1] == 2 and vals[0] == CONTROL_PAUSED
    state = 'paused' if paused else STATE_NAMES.get(vals[1], 'idle')
    faults = [FAULT_NAMES[i] for i in range(4) if vals[7 + i]]
    codes = [FAULT_CODES[name][i] for i in range(4) if vals[7 + i]]
    return {
        'state': state,
        'drying': vals[1] == 2 and not paused,
        'paused': paused,
        'dehumidifying': vals[1] == 1,
        'humidity': vals[2],
        'temperature': vals[3],
        'remaining_minutes': vals[4],
        'humidity_mode': bool(vals[5]),
        'total_drying_minutes': vals[6],
        'faults': faults,
        'fault_codes': codes,
        # Run state of a second control list inside the VDS; the stock
        # screen ignores it
        'control_state': vals[0],
        'raw': list(vals[:11]),
    }

def parse_config(line):
    """Parse an M22 reply: M22 ok. a b c d e f g h i j"""
    if line is None:
        return None
    toks = line.strip().split()
    if len(toks) < 6 or toks[0] != 'M22' or toks[1] != 'ok.':
        return None
    vals = [_to_int(t) for t in toks[2:12]]
    cfg = {}
    for key, val in zip(CONFIG_KEYS, vals):
        cfg[key] = bool(val) if key in CONFIG_BOOL_KEYS else val
    if len(cfg) != len(CONFIG_KEYS):
        return None
    return cfg

def parse_version(line):
    """Parse an M16 reply: M16 ok. V<version>_<suffix>"""
    if line is None or 'M16 ok.' not in line:
        return None
    pos = line.find('V', line.find('M16 ok.') + 7)
    if pos < 0:
        return None
    ver = line[pos:].strip()
    if '_' in ver:
        ver = ver[:ver.find('_')]
    return ver


def detect_model(git_config=ZMOD_GIT_CONFIG, markers=C5_MARKERS,
                 kiln_files=KILN_VERSION_FILES):
    """Return 'c5', 'ad5x' or None for the printer this runs on."""
    # Kiln OS runs on the AD5X only (the Creator 5 port is not released)
    if any(os.path.exists(k) for k in kiln_files):
        return 'ad5x'
    try:
        with open(git_config) as f:
            text = f.read()
        if 'z_c5pro' in text:
            return 'c5'
        if 'z_ad5x' in text:
            return 'ad5x'
    except (IOError, OSError):
        pass
    if any(os.path.exists(m) for m in markers):
        return 'c5'
    return None

def own_kernel(cmdline='/proc/cmdline'):
    """True on Kiln OS's own kernel (ad5x.kernel=own): it has the USB serial
    drivers, and /dev/ttyUSB* / ttyACM* belong to group dialout, which
    klipper is in. False on the stock kernel Kiln falls back to only when
    its own kernel failed to start (no drivers) and everywhere else."""
    try:
        with open(cmdline) as f:
            return 'ad5x.kernel=own' in f.read().split()
    except (IOError, OSError):
        return False


SCREEN_ID = 'ff-vds'


def remove_old_screen_link(config_dir):
    """Removes config/helixscreen/plugins/ff-vds, the link to the VDS Dryer
    screen plugin that ff-vds v0.2.3 and older installed. HelixScreen 1.2
    and later show the VDS themselves, so ff-vds no longer ships a screen
    plugin and the old link points at nothing. Only a link into an ff-vds
    helixscreen folder is removed. A message when it removed something or
    failed, else None."""
    target = os.path.join(config_dir, 'helixscreen', 'plugins', SCREEN_ID)
    try:
        if not os.path.islink(target):
            return None
        source = os.readlink(target).rstrip('/')
        if not source.endswith(os.path.join('helixscreen', SCREEN_ID)):
            return None
        os.remove(target)
        return ("removed %s -> %s; HelixScreen shows the VDS in its own "
                "Dryer widget" % (target, source))
    except OSError as e:
        return "can't remove the old screen plugin link %s: %s" % (target, e)


def by_id_names(by_id='/dev/serial/by-id'):
    """{real tty path: /dev/serial/by-id path}: names that stay the same
    when the adapter is plugged into another port or the order changes."""
    names = {}
    try:
        entries = sorted(os.listdir(by_id))
    except OSError:
        return names
    for entry in entries:
        link = os.path.join(by_id, entry)
        names.setdefault(os.path.realpath(link), link)
    return names


def list_ports():
    """[(path, description)] of serial ports a VDS adapter could be on. A
    tty with a /dev/serial/by-id name is listed under that name."""
    out = []
    try:
        names = by_id_names()
        for path, vid, pid, product in serial_port.usb_serial_ports():
            stable = names.get(os.path.realpath(path))
            desc = "%s:%s %s" % (vid, pid, product)
            if stable:
                out.append((stable, "%s (%s)" % (desc, path)))
            else:
                out.append((path, desc))
        for path, vid, pid, product in usb_serial.usb_ports():
            out.append((path, "%s:%s %s" % (vid, pid, product)))
    except Exception as e:  # no usbfs access, unusual sysfs
        out.append(("usb:", "USB ports not readable (%s)" % (e,)))
    return out

def open_device_paths(proc='/proc'):
    """Real paths of every device some process (this one too) has open, for
    the processes we may read. Klipper's own MCU links are in /proc/self."""
    found = set()
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return found
    for pid in pids:
        fd_dir = os.path.join(proc, pid, 'fd')
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue        # gone, or another user's process
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target.startswith('/dev/'):
                found.add(os.path.realpath(target))
    return found

def read_line(port, timeout):
    """One reply line from a transport port (bytes without the line end),
    b'' on timeout."""
    deadline = time.monotonic() + timeout
    buf = bytearray()
    while b'\n' not in buf:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        buf += port.read(256, remaining)
    line = bytes(buf).split(b'\n', 1)[0]
    return line.rstrip(b'\r')

def probe_port(path, baud=115200, timeout=MIN_TIMEOUT):
    """Send M16 once to a port nothing else uses. Returns the firmware
    version if a VDS answered, else None. Raises SerialError/OSError when
    the port can't be opened."""
    port = usb_serial.make_port(path, baud)
    port.open()
    try:
        port.flush_input()
        port.write(b"M16\n", timeout)
        line = read_line(port, timeout).decode('ascii', 'replace').strip()
    finally:
        # The transport opens ttys exclusively (TIOCEXCL). Clear that first:
        # it outlives our close while any other fd is open on the port.
        fd = getattr(port, 'fd', None)
        if fd is not None:
            try:
                import fcntl, termios
                fcntl.ioctl(fd, termios.TIOCNXCL)
            except Exception:
                pass
        try:
            port.close()
        except Exception:
            pass
    if 'M16 ok.' not in line:
        return None
    return parse_version(line) or line

def valid_port_name(port):
    return (isinstance(port, str) and (port.startswith('/dev/')
                                       or port.startswith('usb:'))
            and len(port) < 200 and not any(c.isspace() for c in port))

def read_saved_port(path):
    try:
        with open(path) as f:
            port = f.read().strip()
    except (IOError, OSError):
        return None
    return port if valid_port_name(port) else None

def write_saved_port(path, port):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        f.write(port + '\n')
    os.replace(tmp, path)

def stock_screen_running(proc='/proc'):
    """True if Flashforge's stock screen program is running. It opens the
    VDS port itself, and two programs on one UART corrupt each other."""
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, 'cmdline'), 'rb') as f:
                args = f.read().split(b'\0')
        except (IOError, OSError):
            continue
        # Zmod may start it under gdb, so look at every argument
        for a in args:
            if os.path.basename(a.decode('utf-8', 'replace')) == STOCK_SCREEN:
                return True
    return False


######################################################################
# Temperature sensor glue ([temperature_sensor] with sensor_type: ff_vds)
######################################################################

class VDSTemperatureSensor:
    def __init__(self, config, vds):
        self.vds = vds
        self.chamber = config.getchoice('vds_chamber', {'A': 'A', 'B': 'B'})
        self.callback = None
        vds.sensors.append(self)

    def setup_minmax(self, min_temp, max_temp):
        pass

    def setup_callback(self, callback):
        self.callback = callback

    def get_report_time_delta(self):
        return self.vds.poll_interval

    def report(self, read_time, chamber_status):
        if self.callback is not None and chamber_status is not None:
            self.callback(read_time, float(chamber_status['temperature']))


######################################################################
# Main object
######################################################################

class VDS:
    def __init__(self, config, platform='klipper'):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.platform = platform
        self.model = detect_model()
        port = config.get('serial', 'auto')
        self.serial_explicit = port != 'auto'
        self.port_file = self._port_file_path()
        if self.port_file:
            note = remove_old_screen_link(os.path.dirname(self.port_file))
            if note:
                logging.info("ff-vds: %s", note)
        saved = read_saved_port(self.port_file) if self.port_file else None
        self.port_saved = False
        setup_error = None
        if port == 'auto':
            if self.model == 'c5':
                port = C5_PORT
            elif saved:
                port = saved
                self.port_saved = True
            else:
                # Not fatal: Klipper must still start when the plugin is
                # enabled before the adapter is configured.
                port = None
                setup_error = (
                    "set 'serial:' in [ff_vds]: a /dev/serial/by-id path "
                    "or /dev/ttyUSB0 with a USB serial driver (Zmod, Kiln "
                    "OS), usb:<vid>:<pid> such as usb:1a86:7523 without one. "
                    "VDS_PORTS PROBE=1 finds "
                    "it, VDS_SET_PORT "
                    "saves it. Only the Creator 5 has a known VDS socket.")
        self.port = port
        self.allow_stock_screen = config.getboolean('allow_stock_screen',
                                                    False)
        self.log_traffic = config.getboolean('log_traffic', True)
        # VDS in the AD5X's IFS socket (/dev/ttyS4): stop Zmod's zmod_ifs
        # thread, which keeps polling that port even with no IFS attached
        self.take_over_ifs_port = config.getboolean('take_over_ifs_port',
                                                    False)
        self.start_delay = 0.
        self.last_status_line = None
        self.info_next = 0.
        self.probing = False
        self.probe_id = 0
        self.flashing = False
        self.baud = config.getint('baud', 115200)
        self.poll_interval = config.getfloat('poll_interval', 2., minval=0.1)
        self.timeout = config.getfloat('timeout', MIN_TIMEOUT,
                                       minval=MIN_TIMEOUT)
        self.max_temp = config.getint('max_temp', TEMP_MAX, minval=TEMP_MIN,
                                      maxval=TEMP_MAX)
        self.max_minutes = config.getint('max_minutes', MINUTES_MAX,
                                         minval=MINUTES_MIN,
                                         maxval=MINUTES_MAX)
        self.sensors = []
        self.queue = queue.Queue()
        self.thread = None
        self.running = False
        self.ser = None
        self.open_error = None
        self.status = {
            'connected': False, 'bootloader': False, 'comm_fault': False,
            'version': None, 'last_update': 0., 'error': setup_error,
            'chamber_a': None, 'chamber_b': None, 'config': None,
            'port': self.port, 'model': self.model, 'raw_status': None,
            'platform': platform,
            # Limits of VDS_DRY here, for screens that build the command
            'max_temp': self.max_temp, 'max_minutes': self.max_minutes,
            # True when the port came from VDS_SET_PORT's file
            'port_saved': self.port_saved,
            # Last VDS_PORTS PROBE=1: state 'idle' | 'running' | 'done',
            # id (counts up per probe), found [{port, version}], lines
            'probe': {'state': 'idle', 'id': 0, 'found': [], 'lines': []},
            # A port VDS_SET_PORT saved that needs a RESTART to be used
            'restart_needed': False,
            # Last VDS_FLASH: state 'idle' | 'running' | 'done' | 'failed',
            # progress 0..100, file, message, log (lines)
            'flash': {'state': 'idle', 'progress': 0, 'file': None,
                      'message': None, 'log': []},
        }
        heaters = self.printer.load_object(config, 'heaters')
        heaters.add_sensor_factory(
            'ff_vds', lambda cfg: VDSTemperatureSensor(cfg, self))
        self.printer.register_event_handler('klippy:ready', self._start)
        self.printer.register_event_handler('klippy:disconnect', self._stop)
        gc = self.gcode
        gc.register_command('VDS_STATUS', self.cmd_VDS_STATUS,
                            desc=self.cmd_VDS_STATUS_help)
        gc.register_command('VDS_DRY', self.cmd_VDS_DRY,
                            desc=self.cmd_VDS_DRY_help)
        gc.register_command('VDS_STOP', self.cmd_VDS_STOP,
                            desc=self.cmd_VDS_STOP_help)
        gc.register_command('VDS_PAUSE', self.cmd_VDS_PAUSE,
                            desc=self.cmd_VDS_PAUSE_help)
        gc.register_command('VDS_CLEAR_COUNTERS',
                            self.cmd_VDS_CLEAR_COUNTERS,
                            desc=self.cmd_VDS_CLEAR_COUNTERS_help)
        gc.register_command('VDS_AUTO_DEHUMIDIFY',
                            self.cmd_VDS_AUTO_DEHUMIDIFY,
                            desc=self.cmd_VDS_AUTO_DEHUMIDIFY_help)
        gc.register_command('VDS_VERSION', self.cmd_VDS_VERSION,
                            desc=self.cmd_VDS_VERSION_help)
        gc.register_command('VDS_CONFIG', self.cmd_VDS_CONFIG,
                            desc=self.cmd_VDS_CONFIG_help)
        gc.register_command('VDS_SET_CONFIG', self.cmd_VDS_SET_CONFIG,
                            desc=self.cmd_VDS_SET_CONFIG_help)
        gc.register_command('VDS_FACTORY_RESET', self.cmd_VDS_FACTORY_RESET,
                            desc=self.cmd_VDS_FACTORY_RESET_help)
        gc.register_command('VDS_SEND', self.cmd_VDS_SEND,
                            desc=self.cmd_VDS_SEND_help)
        gc.register_command('VDS_REPORT', self.cmd_VDS_REPORT,
                            desc=self.cmd_VDS_REPORT_help)
        gc.register_command('VDS_PORTS', self.cmd_VDS_PORTS,
                            desc=self.cmd_VDS_PORTS_help)
        gc.register_command('VDS_SET_PORT', self.cmd_VDS_SET_PORT,
                            desc=self.cmd_VDS_SET_PORT_help)
        gc.register_command('VDS_FLASH', self.cmd_VDS_FLASH,
                            desc=self.cmd_VDS_FLASH_help)

    # ------------------------------------------------------------------
    # Worker thread (all serial I/O happens here)
    # ------------------------------------------------------------------
    def _start(self):
        if self.thread is not None:
            return
        if self.port is None:
            LOG.warning("ff_vds: %s", self.status['error'])
            return
        owner_error = self._check_ifs_port()
        if owner_error is not None:
            self.status['error'] = owner_error
            LOG.warning("ff_vds: %s", owner_error)
            return
        self.running = True
        self.thread = threading.Thread(target=self._worker, name='vds')
        self.thread.daemon = True
        self.thread.start()
        self._enqueue(['M16'], self._on_version, quiet=True)

    @staticmethod
    def _zmod_ifs_port(zmod_ifs):
        """The port Zmod's zmod_ifs opens: its module's PORT, which
        zmod_afc_full's ifs_port moves (a LaneTag Hub on USB, leaving the
        IFS socket free for a VDS). The IFS socket when it can't be read."""
        mod = sys.modules.get(type(zmod_ifs).__module__)
        port = getattr(mod, 'PORT', None)
        return port if isinstance(port, str) and port else IFS_PORT

    def _check_ifs_port(self):
        """Error text when an IFS driver owns our port, else None. Stops
        Zmod's zmod_ifs thread when take_over_ifs_port is set."""
        port = os.path.realpath(self.port)
        lookup = self.printer.lookup_object
        mcu = lookup('mcu ifs', None)
        if mcu is not None and port == os.path.realpath(IFS_PORT):
            return ("%s is the IFS's Klipper MCU port ([mcu ifs]). A VDS "
                    "in the IFS socket needs the IFS on Flashforge "
                    "firmware" % (self.port,))
        kiln_ifs = lookup('ifs', None)
        if kiln_ifs is not None and port == os.path.realpath(
                getattr(kiln_ifs, 'serial_port', IFS_PORT)):
            return ("Kiln's [ifs] module uses %s. For a VDS in the IFS "
                    "socket, add '[ifs]' 'enable: False' to local.cfg and "
                    "RESTART" % (self.port,))
        zmod_ifs = lookup('zmod_ifs', None)
        zmod_port = (self._zmod_ifs_port(zmod_ifs)
                     if zmod_ifs is not None else None)
        if zmod_port is not None and port == os.path.realpath(zmod_port) \
                and os.path.realpath(zmod_port) != os.path.realpath(IFS_PORT):
            # The IFS moved to that port on purpose (zmod_afc_full
            # ifs_port, a LaneTag Hub on USB): never stop it
            return ("Zmod's zmod_ifs uses %s for the IFS (zmod_afc_full "
                    "ifs_port). Set 'serial:' in [ff_vds] to the VDS's own "
                    "port: the IFS socket, %s, is free now" % (
                        self.port, IFS_PORT))
        if zmod_port is not None and port == os.path.realpath(zmod_port):
            if not self.take_over_ifs_port:
                return ("Zmod's zmod_ifs keeps polling %s even with the IFS "
                        "unplugged. For a VDS in the IFS socket, set "
                        "'take_over_ifs_port: True' in [ff_vds]"
                        % (self.port,))
            # Its reader loop checks stop_thread each round and closes the
            # port; one round is at most ~1.5 s (read timeouts + sleep 1)
            zmod_ifs.stop_thread = True
            zmod_ifs.ifs = False
            self.start_delay = 3.
            self.gcode.respond_info(
                "ff_vds: stopped Zmod's IFS polling on %s (VDS in the IFS "
                "socket). IFS functions are off until "
                "take_over_ifs_port is removed and the printer rebooted."
                % (self.port,))
        return None

    def _stop(self):
        self.running = False
        self.queue.put(None)
        if self.thread is not None:
            self.thread.join(2.)
            self.thread = None
        # A running update keeps the port until it ends: closing it under
        # the transfer would leave the VDS with half a firmware
        if not self.flashing:
            self._close()

    def _open(self):
        if self.ser is not None:
            return True
        if not self.allow_stock_screen and stock_screen_running():
            self._post_status(
                error="the stock screen (%s) is running and owns the VDS "
                      "port; use HelixScreen/headless, or set "
                      "allow_stock_screen: True" % (STOCK_SCREEN,),
                connected=False)
            return False
        if self.port.startswith('/') and not os.path.exists(self.port):
            self.open_error = (
                "%s does not exist. Check 'serial:' in [ff_vds] (IFS socket "
                "on the AD5X: /dev/ttyS4, letter S). VDS_PORTS lists ports"
                % (self.port,))
            self._post_status(error=self.open_error, connected=False)
            return False
        try:
            port = usb_serial.make_port(self.port, self.baud)
            port.open()
            self.ser = port
            self.open_error = None
            return True
        except (SerialError, OSError) as e:
            # Kept so the status poll does not replace it with "no reply"
            self.open_error = "open %s: %s" % (self.port, e)
            self._post_status(error=self.open_error, connected=False)
            self.ser = None
            return False

    def _readline(self, timeout):
        """One reply line (bytes without the line end), b'' on timeout."""
        return read_line(self.ser, timeout)

    def _close(self):
        if self.ser is not None:
            # The transport opens ttys exclusively (TIOCEXCL), and that
            # outlives the close while any other fd is open on the port:
            # clear it, or the next open fails with EBUSY
            fd = getattr(self.ser, 'fd', None)
            if fd is not None:
                try:
                    import fcntl, termios
                    fcntl.ioctl(fd, termios.TIOCNXCL)
                except Exception:
                    pass
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def _transact(self, cmd):
        """Send one command, return the reply line or None."""
        for attempt in range(2):
            if not self._open():
                return None
            try:
                self.ser.flush_input()
                self.ser.write((cmd + "\n").encode('ascii'), self.timeout)
                raw = self._readline(self.timeout)
            except (SerialError, OSError) as e:
                LOG.info("ff_vds: %s failed: %s", cmd, e)
                self._close()
                raw = b''
            line = raw.decode('ascii', 'replace').strip()
            if self.log_traffic and cmd != 'M14':
                LOG.info("ff_vds: >> %s  << %s", cmd, line or '(no reply)')
            if line:
                return line
            if attempt == 0:
                time.sleep(0.1)
        return None

    def _worker(self):
        if self.start_delay:
            # Let a stopped IFS driver close the port first
            time.sleep(self.start_delay)
        next_poll = 0.
        while self.running:
            wait = max(0., next_poll - time.time())
            try:
                item = self.queue.get(timeout=wait)
            except queue.Empty:
                item = 'poll'
            if item is None:
                break
            if isinstance(item, dict) and 'flash' in item:
                self._run_flash(item['flash'], item['send_m17'])
                next_poll = 0.
                continue
            if item == 'poll':
                next_poll = time.time() + self.poll_interval
                line = self._transact('M14')
                self._handle_status(line)
                if line:
                    self._fetch_missing_info()
                continue
            cmds, callback, quiet = item
            replies = [self._transact(c) for c in cmds]
            self.reactor.register_async_callback(
                (lambda e, c=cmds, r=replies, cb=callback, q=quiet:
                 cb(c, r, q)))

    def _fetch_missing_info(self):
        """Worker thread: read the firmware version (M16) and the stored
        config (M22, the presets) while either is still unknown. The M16 at
        start can go unanswered (the VDS powering up, the IFS driver still
        closing the port), and nothing else reads M22. At most every
        INFO_RETRY seconds."""
        now = time.time()
        if now < self.info_next:
            return
        self.info_next = now + INFO_RETRY
        if self.status.get('version') is None:
            ver = parse_version(self._transact('M16'))
            if ver is not None:
                self._post_status(version=ver)
        if self.status.get('config') is None:
            cfg = parse_config(self._transact('M22'))
            if cfg is not None:
                self._post_status(config=cfg)

    def _enqueue(self, cmds, callback=None, quiet=False):
        if self.port is None:
            raise self.gcode.error("ff_vds: " + self.status['error'])
        if self.flashing:
            raise self.gcode.error("ff_vds: a VDS firmware update is running")
        if self.thread is None:
            raise self.gcode.error("ff_vds: not running: %s" % (
                self.status['error'] or "Klipper not ready",))
        self.queue.put((list(cmds), callback or self._on_generic, quiet))

    # ------------------------------------------------------------------
    # Results, run in the reactor thread
    # ------------------------------------------------------------------
    def _post_status(self, **kw):
        self.reactor.register_async_callback(
            lambda e: self.status.update(kw))

    def _handle_status(self, line):
        # Status polls are frequent; log the raw line only when it changes
        # more than the humidity/temperature reading wobbling by 1
        parsed = parse_status(line)
        if self.log_traffic and status_changed(self.last_status_line, line):
            LOG.info("ff_vds: M14 << %s", line)
            self.last_status_line = line
        now_info = {}
        if line is None:
            now_info = {'connected': False,
                        'error': self.open_error or
                        'no reply from VDS on %s' % (self.port,)}
        elif parsed is None:
            now_info = {'connected': True,
                        'error': 'unparsed status: %s' % (line[:120],)}
        elif parsed.get('bootloader'):
            now_info = {'connected': True, 'bootloader': True, 'error': None}
        else:
            now_info = {
                'connected': True, 'bootloader': False, 'error': None,
                'comm_fault': parsed['comm_fault'],
                'chamber_a': chamber_from_values('A', parsed['chambers']['A']),
                'chamber_b': chamber_from_values('B', parsed['chambers']['B']),
            }

        now_info['raw_status'] = line

        def apply(eventtime, info=now_info):
            self.status.update(info)
            if 'chamber_a' in info:
                self.status['last_update'] = eventtime
                for s in self.sensors:
                    s.report(eventtime, self.status['chamber_' +
                                                    s.chamber.lower()])
        self.reactor.register_async_callback(apply)

    def _on_generic(self, cmds, replies, quiet):
        for cmd, rep in zip(cmds, replies):
            if rep is None:
                self.gcode.respond_info(
                    "VDS: %s -> no reply (the VDS also stays silent on a "
                    "missing or out-of-range argument)" % (cmd,))
            elif not quiet or not reply_ok(rep):
                self.gcode.respond_info("VDS: %s -> %s" % (cmd, rep))

    def _on_version(self, cmds, replies, quiet):
        ver = parse_version(replies[0])
        if ver is not None:
            self.status['version'] = ver
        if not quiet:
            self.gcode.respond_info("VDS firmware: %s (raw: %s)"
                                    % (ver, replies[0]))

    def _on_config(self, cmds, replies, quiet):
        cfg = parse_config(replies[-1])
        if cfg is None:
            self.gcode.respond_info("VDS: could not read config (%s)"
                                    % (replies[-1],))
            return
        self.status['config'] = cfg
        if not quiet:
            self.gcode.respond_info(
                "VDS config: humidity limit A=%(A)d%% B=%(B)d%% "
                "sound(C)=%(C)d "
                "notify(D)=%(D)d PLA %(E)dC/%(F)dmin PETG %(G)dC/%(H)dmin "
                "ABS %(I)dC/%(J)dmin" % cfg)

    # ------------------------------------------------------------------
    # G-code commands
    # ------------------------------------------------------------------
    def _get_chambers(self, gcmd, allow_both=True):
        name = gcmd.get('CHAMBER', 'A').upper()
        if name == 'BOTH' and allow_both:
            return [0, 1], 'BOTH'
        if name not in CHAMBER_IDS:
            raise gcmd.error("CHAMBER must be A, B%s"
                             % (" or BOTH" if allow_both else ""))
        return [CHAMBER_IDS[name]], name

    cmd_VDS_STATUS_help = "Report Flashforge VDS dryer status"
    def cmd_VDS_STATUS(self, gcmd):
        st = self.status
        lines = ["VDS on %s: %s" % (self.port, "connected" if st['connected']
                                    else "not connected")]
        if st['error']:
            lines.append("error: %s" % (st['error'],))
        if st['bootloader']:
            lines.append("VDS is in bootloader mode (needs firmware)")
        if st['comm_fault']:
            lines.append("VDS reports E001 screen communication fault")
        for name in ('A', 'B'):
            ch = st['chamber_' + name.lower()]
            if ch is None:
                continue
            txt = ("Chamber %s: %s, %dC, %d%% RH" % (
                name, ch['state'], ch['temperature'], ch['humidity']))
            if ch['humidity_mode']:
                txt += ", humidity mode on"
            if ch['drying']:
                txt += ", %d:%02d left" % (ch['remaining_minutes'] // 60,
                                           ch['remaining_minutes'] % 60)
            if ch['fault_codes']:
                txt += ", FAULT %s" % (" ".join(ch['fault_codes']),)
            lines.append(txt)
        if st['version']:
            lines.append("firmware %s" % (st['version'],))
        fl = st['flash']
        if fl['state'] == 'running':
            lines.append("firmware update running: %d%%" % (fl['progress'],))
        elif fl['state'] == 'failed':
            lines.append("last firmware update failed: %s" % (fl['message'],))
        gcmd.respond_info("\n".join(lines))

    cmd_VDS_DRY_help = ("Start drying: VDS_DRY CHAMBER=A|B|BOTH TEMP=<C> "
                        "MINUTES=<min>")
    def cmd_VDS_DRY(self, gcmd):
        ids, name = self._get_chambers(gcmd)
        temp = gcmd.get_int('TEMP', minval=TEMP_MIN, maxval=self.max_temp)
        minutes = gcmd.get_int('MINUTES', minval=MINUTES_MIN,
                               maxval=self.max_minutes)
        chamber = 2 if name == 'BOTH' else ids[0]
        self._enqueue([build_dry(chamber, temp, minutes)])
        gcmd.respond_info("VDS: drying chamber %s at %dC for %d min"
                          % (name, temp, minutes))

    cmd_VDS_STOP_help = "Stop drying: VDS_STOP CHAMBER=A|B|BOTH"
    def cmd_VDS_STOP(self, gcmd):
        ids, name = self._get_chambers(gcmd)
        self._enqueue([build_stop(i) for i in ids])

    cmd_VDS_PAUSE_help = ("Pause drying (heater and timer stop; VDS_DRY "
                          "starts over, VDS_STOP ends it): VDS_PAUSE "
                          "CHAMBER=A|B|BOTH")
    def cmd_VDS_PAUSE(self, gcmd):
        ids, name = self._get_chambers(gcmd)
        self._enqueue([build_pause(i) for i in ids])

    cmd_VDS_CLEAR_COUNTERS_help = ("Reset both chambers' total drying time "
                                   "(M15)")
    def cmd_VDS_CLEAR_COUNTERS(self, gcmd):
        self._enqueue([build_clear_counters()])

    cmd_VDS_AUTO_DEHUMIDIFY_help = ("Auto-dehumidification on/off: "
                                    "VDS_AUTO_DEHUMIDIFY CHAMBER=A|B|BOTH "
                                    "ENABLE=0|1 (0 also stops a running "
                                    "chamber)")
    def cmd_VDS_AUTO_DEHUMIDIFY(self, gcmd):
        ids, name = self._get_chambers(gcmd)
        enable = gcmd.get_int('ENABLE', minval=0, maxval=1)
        self._enqueue([build_auto_dehumidify(i, enable) for i in ids])

    cmd_VDS_VERSION_help = "Query VDS firmware version"
    def cmd_VDS_VERSION(self, gcmd):
        self._enqueue(['M16'], self._on_version)

    cmd_VDS_CONFIG_help = "Read VDS stored config (M22)"
    def cmd_VDS_CONFIG(self, gcmd):
        self._enqueue(['M22'], self._on_config)

    cmd_VDS_SET_CONFIG_help = ("Change VDS stored config fields A..J, e.g. "
                               "VDS_SET_CONFIG E=55 F=480 (read first with "
                               "VDS_CONFIG)")
    def cmd_VDS_SET_CONFIG(self, gcmd):
        cfg = self.status.get('config')
        if cfg is None:
            raise gcmd.error("Run VDS_CONFIG first so unchanged fields "
                             "are kept")
        new = dict(cfg)
        changed = False
        for key in CONFIG_KEYS:
            val = gcmd.get_int(key, None)
            if val is None:
                continue
            new[key] = bool(val) if key in CONFIG_BOOL_KEYS else val
            changed = True
        if not changed:
            raise gcmd.error("No fields given (A..J)")
        for key in CONFIG_HUMIDITY_KEYS:
            if not 0 <= new[key] <= 100:
                raise gcmd.error("%s=%d out of range 0..100 (%% RH)"
                                 % (key, new[key]))
        for t, m in CONFIG_PRESETS:
            if not TEMP_MIN <= new[t] <= self.max_temp:
                raise gcmd.error("%s=%d out of range %d..%d"
                                 % (t, new[t], TEMP_MIN, self.max_temp))
            if not MINUTES_MIN <= new[m] <= self.max_minutes:
                raise gcmd.error("%s=%d out of range %d..%d"
                                 % (m, new[m], MINUTES_MIN,
                                    self.max_minutes))
        self._enqueue([build_set_config(new), 'M22'], self._on_config)

    cmd_VDS_FACTORY_RESET_help = "Factory reset the VDS (needs CONFIRM=1)"
    def cmd_VDS_FACTORY_RESET(self, gcmd):
        if gcmd.get_int('CONFIRM', 0) != 1:
            raise gcmd.error("This resets all VDS settings. "
                             "Run VDS_FACTORY_RESET CONFIRM=1")
        self._enqueue(['M20'])

    cmd_VDS_SEND_help = ("EXPERIMENTAL: send a raw VDS command, "
                         "e.g. VDS_SEND CMD=\"M15\"")
    def cmd_VDS_SEND(self, gcmd):
        cmd = gcmd.get('CMD').strip()
        word = cmd.split()[0].upper() if cmd else ''
        if word in BLOCKED_RAW:
            raise gcmd.error("%s is blocked: the VDS restarts into its "
                             "bootloader and waits for new firmware. "
                             "VDS_FLASH updates the firmware" % word)
        if word in CONFIRM_RAW and gcmd.get_int('CONFIRM', 0) != 1:
            raise gcmd.error("%s needs CONFIRM=1" % word)
        self._enqueue([cmd])

    cmd_VDS_REPORT_help = ("Print everything ff-vds knows, for pasting into "
                           "a test report")
    def cmd_VDS_REPORT(self, gcmd):
        st = self.status
        lines = ["ff-vds report",
                 "model: %s  port: %s" % (st['model'], st['port']),
                 "connected: %s  bootloader: %s  comm_fault: %s" % (
                     st['connected'], st['bootloader'], st['comm_fault']),
                 "error: %s" % (st['error'],),
                 "version: %s" % (st['version'],),
                 "raw M14: %s" % (st['raw_status'],),
                 "config: %s" % (st['config'],),
                 "flash: %s %s%% %s: %s" % (
                     st['flash']['state'], st['flash']['progress'],
                     st['flash']['file'], st['flash']['message'])]
        for name in ('a', 'b'):
            ch = st['chamber_' + name]
            if ch is not None:
                lines.append("chamber %s: %s raw=%s" % (
                    name.upper(), ch['state'], ch['raw']))
        gcmd.respond_info("\n".join(lines))

    cmd_VDS_PORTS_help = ("List serial ports a VDS adapter could be on; "
                          "PROBE=1 asks each free one for a VDS")
    def cmd_VDS_PORTS(self, gcmd):
        probe = gcmd.get_int('PROBE', 0, minval=0, maxval=1)
        ports = list_ports()
        lines = ["VDS_PORTS (current: %s)" % (self.port,)]
        lines += ["%s  %s" % p for p in ports] or ["no USB serial ports found"]
        if self.platform == 'kiln':
            if own_kernel():
                lines.append("Kiln OS: use the /dev/serial/by-id/... name")
            else:
                lines.append("Kiln OS is running its stock fallback kernel, "
                             "which has no USB serial drivers: a USB adapter "
                             "works again once Kiln's own kernel is back (see "
                             "the kernel warning in Fluidd)")
        if probe:
            if self.probing:
                raise gcmd.error("VDS_PORTS: a probe is already running")
            if self.flashing:
                raise gcmd.error("VDS_PORTS: a VDS firmware update is "
                                 "running")
            lines.append("Probing the free ports for a VDS (M16, about %ds "
                         "each)..." % (int(self.timeout),))
        elif ports:
            lines.append("VDS_PORTS PROBE=1 finds which one is the VDS")
        gcmd.respond_info("\n".join(lines))
        if probe:
            self.probing = True
            self.probe_id += 1
            self.status['probe'] = {'state': 'running', 'id': self.probe_id,
                                    'found': [], 'lines': []}
            threading.Thread(target=self._probe_ports,
                             args=([p for p, _ in ports],),
                             name="ff_vds_probe", daemon=True).start()

    def _probe_ports(self, paths):
        """Background thread: ask each port nobody has open for a VDS. A
        port some program (Klipper's MCUs included) has open is skipped, so
        the probe never writes into another device's link."""
        lines = ["VDS_PORTS probe:"]
        found = []
        try:
            busy = open_device_paths()
            mine = self.port if self.ser is not None else None
            for path in paths:
                if path == 'usb:':
                    continue
                if path == mine:
                    lines.append("%s  in use by ff-vds (%s)" % (
                        path, "VDS connected" if self.status['connected']
                        else "no reply"))
                    continue
                if path.startswith('/') and os.path.realpath(path) in busy:
                    lines.append("%s  skipped: another program has it open"
                                 % (path,))
                    continue
                try:
                    ver = probe_port(path, self.baud, self.timeout)
                except (SerialError, OSError) as e:
                    lines.append("%s  skipped: %s" % (path, e))
                    continue
                if ver:
                    found.append({'port': path, 'version': ver})
                    lines.append("%s  VDS found, firmware %s" % (path, ver))
                else:
                    lines.append("%s  no VDS reply" % (path,))
            if found:
                lines.append("Save it with VDS_SET_PORT PORT=%s and RESTART "
                             "(or set serial: %s in [ff_vds])"
                             % (found[0]['port'], found[0]['port']))
            elif not any(l.endswith("(VDS connected)") for l in lines):
                lines.append("No VDS answered. Check the adapter wiring "
                             "(swap A and B) and that the VDS is on")
        except Exception as e:
            LOG.exception("ff_vds: probe failed")
            lines.append("probe failed: %s" % (e,))
        finally:
            text = "\n".join(lines)
            LOG.info("ff_vds: %s", text.replace("\n", " | "))
            result = {'state': 'done', 'id': self.probe_id, 'found': found,
                      'lines': lines[1:]}
            def done(eventtime):
                self.probing = False
                self.status['probe'] = result
                self.gcode.respond_info(text)
            self.reactor.register_async_callback(done)

    cmd_VDS_SET_PORT_help = ("Save the VDS port for serial: auto "
                             "(VDS_SET_PORT PORT=/dev/ttyUSB0, or PORT=NONE); "
                             "used after RESTART")
    def cmd_VDS_SET_PORT(self, gcmd):
        port = gcmd.get('PORT').strip()
        if self.serial_explicit:
            raise gcmd.error(
                "VDS_SET_PORT: [ff_vds] sets serial: %s, which wins over a "
                "saved port. Delete the serial: line (and take_over_ifs_port"
                ") first, then RESTART" % (self.port,))
        if self.model == 'c5':
            raise gcmd.error("VDS_SET_PORT: the Creator 5 uses its VDS "
                             "socket (%s) with serial: auto" % (C5_PORT,))
        if self.port_file is None:
            raise gcmd.error("VDS_SET_PORT: can't tell where printer.cfg is")
        if port.upper() == 'NONE':
            try:
                os.remove(self.port_file)
            except OSError:
                pass
            self.status['restart_needed'] = self.port is not None
            gcmd.respond_info("VDS: saved port removed; RESTART to apply")
            return
        if not valid_port_name(port):
            raise gcmd.error("VDS_SET_PORT: PORT must be a /dev/... or "
                             "usb:... name, as VDS_PORTS shows")
        try:
            write_saved_port(self.port_file, port)
        except (IOError, OSError) as e:
            raise gcmd.error("VDS_SET_PORT: can't write %s: %s"
                             % (self.port_file, e))
        self.status['restart_needed'] = port != self.port
        gcmd.respond_info("VDS: port %s saved in %s. %s" % (
            port, self.port_file, "RESTART to use it"
            if port != self.port else "Already in use"))

    # ------------------------------------------------------------------
    # Firmware update
    # ------------------------------------------------------------------
    def _flash_dirs(self):
        """Folders a relative FILE= is looked up in: the config folder (where
        Mainsail/Fluidd upload into 'config'), then the gcodes folder."""
        dirs = []
        try:
            cfg = self.printer.get_start_args().get('config_file')
            if cfg:
                dirs.append(os.path.dirname(os.path.abspath(cfg)))
        except Exception:
            pass
        sd = self.printer.lookup_object('virtual_sdcard', None)
        sd_dir = getattr(sd, 'sdcard_dirname', None)
        if sd_dir:
            dirs.append(sd_dir)
        return dirs

    def _find_flash_file(self, name):
        if os.path.isabs(name):
            return name if os.path.isfile(name) else None
        for d in self._flash_dirs():
            path = os.path.join(d, name)
            if os.path.isfile(path):
                return path
        return None

    def _flash_blocker(self, force):
        """Why an update can't start now, or None."""
        if self.flashing:
            return "an update is already running"
        if self.probing:
            return "VDS_PORTS PROBE=1 is running"
        if self.thread is None:
            return "ff-vds is not running: %s" % (
                self.status['error'] or "Klipper not ready",)
        ps = self.printer.lookup_object('print_stats', None)
        if ps is not None:
            now = getattr(self.reactor, 'monotonic', time.monotonic)()
            if ps.get_status(now).get('state') in ('printing', 'paused'):
                return "the printer is printing"
        st = self.status
        busy = [n for n in ('A', 'B') if st['chamber_' + n.lower()]
                and st['chamber_' + n.lower()]['state'] != 'idle']
        if busy and st['connected'] and not st['bootloader']:
            return ("chamber %s is not idle: VDS_STOP CHAMBER=BOTH first"
                    % (" and ".join(busy),))
        if not st['connected'] and not force:
            return ("the VDS does not answer on %s. If it waits in its "
                    "bootloader after a failed update, switch it off and on "
                    "and add FORCE=1 (skips M17)" % (self.port,))
        return None

    cmd_VDS_FLASH_help = ("Update the VDS firmware: VDS_FLASH FILE=VDS_V1.0.5"
                          ".hex checks the file, add CONFIRM=1 to flash it")
    def cmd_VDS_FLASH(self, gcmd):
        name = (gcmd.get('FILE', '') or '').strip()
        if not name:
            raise gcmd.error(
                "VDS_FLASH: FILE= is needed: a VDS_V*.hex file uploaded to "
                "the config folder, or a full path")
        path = self._find_flash_file(name)
        if path is None:
            raise gcmd.error("VDS_FLASH: %s not found (looked in %s)" % (
                name, ", ".join(self._flash_dirs()) or "no folders"))
        try:
            image = flash.load_image(path)
        except flash.FlashError as e:
            raise gcmd.error("VDS_FLASH: %s. Nothing was sent" % (e,))
        confirm = gcmd.get_int('CONFIRM', 0, minval=0, maxval=1)
        force = gcmd.get_int('FORCE', 0, minval=0, maxval=1)
        st = self.status
        current = ("in its bootloader" if st['bootloader'] else
                   "on firmware %s" % (st['version'],) if st['version'] else
                   "connected" if st['connected'] else "not answering")
        lines = ["VDS_FLASH: %s" % (image.summary(),),
                 "The VDS on %s is %s." % (self.port, current)]
        if image.version and image.version == st['version']:
            lines.append("It already runs %s." % (image.version,))
        if not confirm:
            problem = self._flash_blocker(force)
            if problem:
                lines.append("Can't flash now: %s." % (problem,))
            lines.append(
                "The file checks out; nothing was sent. To flash it, run "
                "VDS_FLASH FILE=%s CONFIRM=1%s. It takes about a minute: "
                "keep the VDS and the printer powered until it reports done."
                % (name, " FORCE=1" if force else ""))
            gcmd.respond_info("\n".join(lines))
            return
        problem = self._flash_blocker(force)
        if problem:
            raise gcmd.error("VDS_FLASH: %s" % (problem,))
        send_m17 = not (st['bootloader'] or force)
        self.flashing = True
        self.status['flash'] = {'state': 'running', 'progress': 0,
                                'file': image.name, 'message': None,
                                'log': []}
        lines.append("Starting the update%s. Keep the VDS and the printer "
                     "powered until it reports done." % (
                         "" if send_m17 else
                         " (no M17: the bootloader should be waiting)"))
        gcmd.respond_info("\n".join(lines))
        self.queue.put({'flash': image, 'send_m17': send_m17})

    def _flash_post(self, **kw):
        """Worker thread: update status['flash'] in the reactor; 'line'
        appends to its log, 'say' prints to the console."""
        line = kw.pop('line', None)
        say = kw.pop('say', None)
        if line:
            LOG.info("ff_vds: flash: %s", line)

        def apply(eventtime):
            fl = dict(self.status['flash'])
            fl.update(kw)
            if line:
                fl['log'] = (fl['log'] + [line])[-FLASH_LOG_LINES:]
            self.status['flash'] = fl
            if 'state' in kw and kw['state'] != 'running':
                self.flashing = False
            if say:
                self.gcode.respond_info(say)
        self.reactor.register_async_callback(apply)

    def _run_flash(self, image, send_m17):
        """Worker thread: the whole update, then a version check."""
        marks = set()

        def progress(done, total):
            pct = done * 100 // total
            say = None
            for mark in (25, 50, 75):
                if pct >= mark and mark not in marks:
                    marks.add(mark)
                    say = "VDS_FLASH: %d%% (%d/%d blocks)" % (pct, done, total)
            self._flash_post(progress=pct, say=say)

        error = None
        flasher = None
        try:
            if not self._open():
                raise flash.FlashError("can't open %s: %s" % (
                    self.port, self.open_error or "see VDS_STATUS"))
            flasher = flash.Flasher(self.ser,
                                    log=lambda t: self._flash_post(line=t),
                                    progress=progress)
            flasher.run(image, send_m17)
        except flash.FlashError as e:
            error = e
            # After a serial error start over with a fresh open
            self._close()
        if error is not None:
            hint = []
            if error.written:
                hint.append(
                    "The VDS firmware is incomplete now and the VDS can't "
                    "dry until an update finishes. Switch the VDS off and "
                    "on, then run VDS_FLASH FILE=%s CONFIRM=1 FORCE=1"
                    % (image.name,))
            else:
                if 'nothing was written' not in str(error):
                    hint.append("Nothing was written")
                if flasher is not None and flasher.m17_sent:
                    hint.append(
                        "The VDS may be waiting in its bootloader: "
                        "VDS_STATUS shows it, and VDS_FLASH then skips M17 "
                        "(add FORCE=1 if the VDS doesn't answer at all)")
            msg = ". ".join([str(error)] + hint)
            self._flash_post(state='failed', message=msg, line=str(error),
                             say="VDS_FLASH failed: %s" % (msg,))
            return
        self._flash_post(progress=100, line="transfer complete")
        # The bootloader starts the new firmware; read its version
        time.sleep(APP_START_WAIT)
        version = None
        for _ in range(VERSION_TRIES):
            version = parse_version(self._transact('M16'))
            if version is not None:
                break
            time.sleep(1.)
        self.info_next = 0.         # re-read the presets (M22) too
        self._post_status(version=version, config=None)
        if version is None:
            msg = ("transfer complete, but the VDS doesn't answer M16 yet; "
                   "check VDS_STATUS")
        elif image.version and version != image.version:
            msg = ("transfer complete, but the VDS reports %s, not %s"
                   % (version, image.version))
        else:
            msg = "done, the VDS runs %s" % (version,)
        self._flash_post(state='done', message=msg, line=msg,
                         say="VDS_FLASH: %s" % (msg,))

    def _port_file_path(self):
        try:
            cfg = self.printer.get_start_args().get('config_file')
        except Exception:
            return None
        if not cfg:
            return None
        return os.path.join(os.path.dirname(os.path.abspath(cfg)), PORT_FILE)

    def get_status(self, eventtime):
        return dict(self.status)


def load_config(config, platform='klipper'):
    return VDS(config, platform)
