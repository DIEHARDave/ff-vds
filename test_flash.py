#!/usr/bin/env python3
"""Offline tests for the VDS firmware update (python/ffvds/flash.py and
VDS_FLASH): hex checks, frames, and full updates against a fake VDS on a
pseudo-terminal that plays both the application and the bootloader (per
PROTOCOL.md "Firmware update"). Linux or macOS. Run: python3 test_flash.py

VDS_HEX=/path/to/VDS_V1.0.5.hex python3 test_flash.py also runs the checks and
a fake update with a real image (never commit one: Flashforge's file).
"""
import os
import pty
import shutil
import struct
import sys
import tempfile
import threading
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "python"))
sys.path.insert(0, HERE)
from ffvds import flash, vds  # noqa: E402
from ffvds.transport.serial_port import SerialPort  # noqa: E402
from test_ff_vds import Stub, wait_for  # noqa: E402

# Short timeouts so failure cases take seconds, not minutes
flash.DRAIN_SECONDS = 0.3
flash.SYNC_TIMEOUT = 0.4
flash.FRAME_TIMEOUT = 0.4
flash.M17_REPLY_TIMEOUT = 0.5
vds.APP_START_WAIT = 0.2

BASE = flash.APP_BASE


def make_image(size=4500, version=b"V%d.%d.%d_2026.12.22_Test"):
    """A small image shaped like VDS firmware: vector table, the M16 reply
    text, filler."""
    body = bytearray(struct.pack('<II', 0x200022c8, BASE + 0x12d))
    body += bytes((i * 7 + 3) & 0xff for i in range(200))
    body += b"M16 ok. " + version + b"\0"
    while len(body) < size:
        body += bytes((len(body) * 13) & 0xff for _ in range(1))
    return bytes(body[:size])


def to_hex(base, data, rec=16, start=True):
    """Intel hex text for data at base (type 04 records for the upper half)."""
    out = []

    def line(rtype, addr, payload):
        raw = bytearray([len(payload), (addr >> 8) & 0xff, addr & 0xff, rtype])
        raw += payload
        raw.append((-sum(raw)) & 0xff)
        out.append(':' + raw.hex().upper())
    upper = None
    for off in range(0, len(data), rec):
        addr = base + off
        if addr >> 16 != upper:
            upper = addr >> 16
            line(4, 0, struct.pack('>H', upper))
        line(0, addr & 0xffff, data[off:off + rec])
    if start:
        line(5, 0, struct.pack('>I', base + 0x115))
    line(1, 0, b'')
    return "\n".join(out) + "\n"


class FakeVDS(threading.Thread):
    """A VDS on a pty master: application mode answers text commands; M17
    (after an optional reply) restarts it into a bootloader that takes the
    1030-byte frames. Knobs say how either side misbehaves."""

    def __init__(self, fd, version="V1.0.3_2026.9.28_Alpha",
                 new_version="V1.0.5_2026.10.22_Alpha", boot=False,
                 m17_reply="M17 ok.", reset_delay=0.2, banner=b"",
                 boot_m14="M14 Boot", sync_reply=flash.ACK, sync_ignore=0,
                 drop_ack=(), nak_once=(), nak_always=(), eot_reply=flash.ACK,
                 drying=False):
        threading.Thread.__init__(self, daemon=True)
        self.fd = fd
        self.version = version
        self.new_version = new_version
        self.boot = boot
        self.m17_reply = m17_reply
        self.reset_delay = reset_delay
        self.banner = banner
        self.boot_m14 = boot_m14
        self.sync_reply = sync_reply
        self.sync_ignore = sync_ignore
        self.drop_ack = set(drop_ack)
        self.nak_once = set(nak_once)
        self.nak_always = set(nak_always)
        self.eot_reply = eot_reply
        self.drying = drying
        self.log = []
        self.blocks = {}
        self.frames_seen = []
        self.synced = False
        self.flashed = None
        self.buf = bytearray()
        self.mute_until = 0.

    def send(self, data):
        try:
            os.write(self.fd, data)
        except OSError:
            pass        # the test closed the pty: the VDS is "unplugged"

    def status(self):
        st = 2 if self.drying else 0
        return ("M14 ok. 0 A:0 %d 30 25 0 0 0 0 0 0 0 B:0 0 31 24 0 0 0 0 0 "
                "0 0" % (st,))

    def app_line(self, cmd):
        w = cmd.split()
        if not w:
            return
        if w[0] == 'M14':
            rep = self.status()
        elif w[0] == 'M16':
            rep = "M16 ok. " + self.version
        elif w[0] == 'M22':
            rep = "M22 ok. 50 30 1 1 50 480 60 480 80 480"
        elif w[0] == 'M17':
            if self.m17_reply:
                self.send((self.m17_reply + "\r\n").encode())
            self.mute_until = time.time() + self.reset_delay
            self.boot = True
            if self.banner:
                threading.Timer(self.reset_delay, self.send,
                                (self.banner,)).start()
            return
        else:
            rep = "%s ok." % (w[0],)
        self.send((rep + "\r\n").encode())

    def boot_step(self):
        """Handle what is at the front of the buffer in bootloader mode.
        False when more bytes are needed."""
        b = self.buf[0]
        if b == ord('C'):
            del self.buf[0]
            self.log.append('C')
            if self.sync_ignore:
                self.sync_ignore -= 1
            elif self.sync_reply is not None:
                self.synced = self.sync_reply == flash.ACK
                self.send(bytes([self.sync_reply]))
            return True
        if b == flash.SOH and self.synced:
            if len(self.buf) < 1030:
                return False
            frame = bytes(self.buf[:1030])
            del self.buf[:1030]
            seq, count = frame[1], struct.unpack('<H', frame[2:4])[0]
            data = frame[4:1028]
            crc = struct.unpack('<H', frame[1028:1030])[0]
            self.frames_seen.append(seq)
            if crc != flash.crc16(data) or count > 1024:
                self.send(bytes([flash.NAK]))
            elif seq in self.nak_always:
                self.send(bytes([flash.NAK]))
            elif seq in self.nak_once:
                self.nak_once.discard(seq)
                self.send(bytes([flash.NAK]))
            else:
                self.blocks[seq] = data[:count]
                if seq in self.drop_ack:
                    self.drop_ack.discard(seq)     # written, ACK lost
                else:
                    self.send(bytes([flash.ACK]))
            return True
        if b == flash.EOT and self.synced:
            del self.buf[0]
            self.log.append('EOT')
            if self.eot_reply is not None:
                self.send(bytes([self.eot_reply]))
            if self.eot_reply == flash.ACK:
                self.flashed = b''.join(self.blocks[i]
                                        for i in sorted(self.blocks))
                self.version = self.new_version
                self.boot = False
                self.synced = False
            return True
        if b in b'MG':
            if b'\n' not in self.buf:
                return False
            line, _, rest = bytes(self.buf).partition(b'\n')
            self.buf = bytearray(rest)
            cmd = line.decode('ascii', 'replace').strip()
            self.log.append('boot:' + cmd)
            if cmd.startswith('M14') and self.boot_m14:
                self.send((self.boot_m14 + "\r\n").encode())
            return True
        del self.buf[0]         # noise
        return True

    def run(self):
        while True:
            try:
                data = os.read(self.fd, 2048)
            except OSError:
                return
            if time.time() < self.mute_until:
                continue        # restarting: the UART is not listening
            self.buf += data
            while self.buf:
                if self.boot:
                    if not self.boot_step():
                        break
                    continue
                if b'\n' not in self.buf:
                    break
                line, _, rest = bytes(self.buf).partition(b'\n')
                self.buf = bytearray(rest)
                cmd = line.decode('ascii', 'replace').strip()
                self.log.append(cmd)
                self.app_line(cmd)


def pty_pair():
    master, slave = pty.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    return master, slave, os.ttyname(slave)


def write_hex(d, name, base, data):
    path = os.path.join(d, name)
    with open(path, 'w') as f:
        f.write(to_hex(base, data))
    return path


def expect_error(fn, text):
    try:
        fn()
    except flash.FlashError as e:
        assert text in str(e), (text, str(e))
        return e
    raise AssertionError("no FlashError (%s)" % (text,))


def test_hex_checks():
    assert flash.crc16(b"123456789") == 0x31C3
    data = make_image()
    d = tempfile.mkdtemp()
    try:
        img = flash.load_image(write_hex(d, "VDS_V1.0.5.hex", BASE, data))
        assert img.base == BASE and img.data == data
        assert img.version == 'V1.0.5' and len(img.frames) == 5
        assert flash.version_from_name("VDS_V1.0.1_0.hex") == 'V1.0.1'
        assert flash.version_from_name("vds.hex") is None
        last = img.frames[-1]
        assert len(last) == 1030 and last[0] == flash.SOH and last[1] == 4
        assert struct.unpack('<H', last[2:4])[0] == 4500 - 4096
        assert last[4 + 404:1028] == b'\xff' * (1024 - 404)
        assert struct.unpack('<H', last[1028:])[0] == \
            flash.crc16(last[4:1028])
        # An IFS / printer board image (application at 0x08010000)
        expect_error(lambda: flash.load_image(
            write_hex(d, "ifs.hex", 0x08010000, data)), "not at the VDS")
        # No M16 reply text: not VDS firmware
        other = data.replace(b"M16 ok.", b"XYZ ok.")
        expect_error(lambda: flash.load_image(
            write_hex(d, "x.hex", BASE, other)), "not VDS firmware")
        # Reset vector outside the image
        bad = struct.pack('<II', 0x200022c8, 0x08000101) + data[8:]
        expect_error(lambda: flash.load_image(
            write_hex(d, "x.hex", BASE, bad)), "reset vector")
        # Too big
        expect_error(lambda: flash.load_image(
            write_hex(d, "x.hex", BASE, make_image(0xc000))), "too much")
        # Broken files
        text = to_hex(BASE, data)
        lines = text.splitlines()
        broken = list(lines)
        broken[5] = broken[5][:-2] + ("00" if broken[5][-2:] != "00" else "01")
        expect_error(lambda: flash.parse_hex("\n".join(broken)), "checksum")
        expect_error(lambda: flash.parse_hex("\n".join(lines[:-1])),
                     "no end record")
        expect_error(lambda: flash.parse_hex("hello\n"), "not an Intel hex")
        dup = "\n".join(lines[:3] + lines[2:])
        expect_error(lambda: flash.image_from_records(flash.parse_hex(dup)),
                     "given twice")
        # A gap is filled with 0xFF
        recs = [(BASE, data[:100]), (BASE + 200, data[200:300])]
        base, img2 = flash.image_from_records(recs)
        assert base == BASE and img2[100:200] == b'\xff' * 100
    finally:
        shutil.rmtree(d)
    print("hex checks OK")


def run_flasher(image, **knobs):
    """One Flasher run against a fake VDS. Returns (fake, error or None)."""
    send_m17 = knobs.pop('send_m17', True)
    master, slave, path = pty_pair()
    fake = FakeVDS(master, **knobs)
    fake.start()
    port = SerialPort(path)
    port.open()
    lines = []
    steps = []
    try:
        flash.Flasher(port, log=lines.append,
                      progress=lambda d, t: steps.append((d, t))).run(
                          image, send_m17)
        err = None
    except flash.FlashError as e:
        err = e
    finally:
        port.close()
        os.close(slave)
    fake.lines = lines
    fake.steps = steps
    return fake, err


def test_flasher():
    d = tempfile.mkdtemp()
    try:
        img = flash.load_image(write_hex(d, "VDS_V1.0.5.hex", BASE,
                                         make_image()))
    finally:
        shutil.rmtree(d)
    want = img.data

    fake, err = run_flasher(img, banner=b"Boot\r\n")
    assert err is None, err
    assert fake.flashed == want and fake.log[0] == 'M17'
    assert fake.steps[-1] == (5, 5) and fake.version.startswith('V1.0.5')
    assert any("M17 -> M17 ok." in l for l in fake.lines), fake.lines
    assert any("bootloader said" in l for l in fake.lines), fake.lines

    # M17 unanswered (the wiki says the VDS just restarts): carries on
    fake, err = run_flasher(img, m17_reply=None)
    assert err is None and fake.flashed == want, err

    # Already in the bootloader: no M17
    fake, err = run_flasher(img, boot=True, send_m17=False)
    assert err is None and fake.flashed == want, err
    assert 'M17' not in fake.log

    # The first two 'C' go unanswered (bootloader still starting)
    fake, err = run_flasher(img, sync_ignore=2)
    assert err is None and fake.flashed == want, err
    assert fake.log.count('C') == 3

    # A lost ACK and a NAK: each block is sent once more
    fake, err = run_flasher(img, drop_ack=(1,), nak_once=(3,))
    assert err is None and fake.flashed == want, err
    assert fake.frames_seen == [0, 1, 1, 2, 3, 3, 4], fake.frames_seen

    # Failures before anything is written
    fake, err = run_flasher(img, sync_reply=None)
    assert err is not None and not err.written, err
    assert "did not answer" in str(err) and fake.frames_seen == []
    assert fake.log.count('C') == flash.SYNC_TRIES
    fake, err = run_flasher(img, sync_reply=flash.REFUSED)
    assert err is not None and not err.written and "refused" in str(err)
    assert fake.frames_seen == []

    # Failures after blocks went out
    fake, err = run_flasher(img, nak_always=(2,))
    assert err is not None and err.written and "block 3/5" in str(err), err
    assert fake.frames_seen == [0, 1, 2, 2] and 'EOT' not in fake.log
    fake, err = run_flasher(img, eot_reply=None)
    assert err is not None and err.written and "end of transfer" in str(err)
    print("flasher OK")


def test_vds_flash():
    """VDS_FLASH through the ff-vds worker, as Klipper would run it."""
    d = tempfile.mkdtemp()
    master, slave, path = pty_pair()
    fake = FakeVDS(master)
    fake.start()
    printer = Stub.Printer()
    obj = vds.VDS(Stub.Config(printer, {'serial': path,
                                        'poll_interval': 0.2}))
    g = printer.gcode
    cmd = g.cmds['VDS_FLASH']
    try:
        data = make_image()
        hexfile = write_hex(d, "VDS_V1.0.5.hex", BASE, data)
        badfile = write_hex(d, "ifs.hex", 0x08010000, data)
        printer.handlers['klippy:ready']()
        assert wait_for(lambda: obj.status['version'] == 'V1.0.3'), obj.status

        # Check only: nothing sent
        cmd(Stub.GCmd(g, {'FILE': hexfile}))
        assert "nothing was sent" in g.out[-1] and "CONFIRM=1" in g.out[-1]
        assert "firmware V1.0.5" in g.out[-1] and "V1.0.3" in g.out[-1]
        assert 'M17' not in fake.log
        for params, text in (({'FILE': badfile, 'CONFIRM': '1'},
                              "not at the VDS"),
                             ({'FILE': os.path.join(d, 'none.hex')},
                              "not found"),
                             ({}, "FILE= is needed")):
            try:
                cmd(Stub.GCmd(g, params))
                raise AssertionError("accepted %s" % (params,))
            except Exception as e:
                assert text in str(e), (text, e)

        # Refused while a chamber dries
        fake.drying = True
        assert wait_for(lambda: obj.status['chamber_a']['state'] == 'drying')
        try:
            cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
            raise AssertionError("flashed while drying")
        except Exception as e:
            assert "not idle" in str(e), e
        fake.drying = False
        assert wait_for(lambda: obj.status['chamber_a']['state'] == 'idle')

        # Refused while printing
        class PrintStats:
            state = 'printing'

            def get_status(self, eventtime):
                return {'state': self.state}
        printer.objects['print_stats'] = ps = PrintStats()
        try:
            cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
            raise AssertionError("flashed while printing")
        except Exception as e:
            assert "printing" in str(e), e
        ps.state = 'standby'

        # The update
        cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
        assert obj.flashing and obj.status['flash']['state'] == 'running'
        try:
            g.cmds['VDS_DRY'](Stub.GCmd(g, {'CHAMBER': 'A', 'TEMP': '50',
                                            'MINUTES': '60'}))
            raise AssertionError("VDS_DRY ran during the update")
        except Exception as e:
            assert "update is running" in str(e), e
        assert wait_for(lambda: obj.status['flash']['state'] != 'running',
                        20.), obj.status['flash']
        fl = obj.status['flash']
        assert fl['state'] == 'done', fl
        assert fl['message'] == "done, the VDS runs V1.0.5", fl
        assert fake.flashed == data and not obj.flashing
        # A progress line as 25, 50 and 75 % are passed
        assert len([o for o in g.out if o.endswith(" blocks)")]) == 3, g.out
        assert g.out[-1] == "VDS_FLASH: done, the VDS runs V1.0.5"
        # Polling resumed, presets read again
        assert wait_for(lambda: obj.status['config'] is not None)
        assert obj.status['version'] == 'V1.0.5'

        # Bootloader left waiting (a failed update): M14 says Boot, so
        # VDS_FLASH skips M17
        fake.boot = True
        fake.synced = False
        assert wait_for(lambda: obj.status['bootloader']), obj.status
        n = len(fake.log)
        cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
        assert "no M17" in g.out[-1]
        assert wait_for(lambda: obj.status['flash']['state'] != 'running',
                        20.), obj.status['flash']
        assert obj.status['flash']['state'] == 'done', obj.status['flash']
        assert 'M17' not in fake.log[n:]

        # Bootloader that refuses: failed, nothing written, polling resumes
        fake.boot = True
        fake.synced = False
        fake.sync_reply = flash.REFUSED
        assert wait_for(lambda: obj.status['bootloader'])
        cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
        assert wait_for(lambda: obj.status['flash']['state'] != 'running',
                        20.)
        fl = obj.status['flash']
        assert fl["state"] == "failed" and "nothing was written" in \
            fl['message'], fl
        assert g.out[-1].startswith("VDS_FLASH failed:")
        fake.boot = False
        fake.sync_reply = flash.ACK
        assert wait_for(lambda: not obj.status['bootloader'])

        # Not answering at all: needs FORCE=1
        os.close(master)
        assert wait_for(lambda: not obj.status['connected'], 10.)
        try:
            cmd(Stub.GCmd(g, {'FILE': hexfile, 'CONFIRM': '1'}))
            raise AssertionError("flashed a silent VDS without FORCE=1")
        except Exception as e:
            assert "FORCE=1" in str(e), e
        g.cmds['VDS_STATUS'](Stub.GCmd(g, {}))
        g.cmds['VDS_REPORT'](Stub.GCmd(g, {}))
        assert "flash: failed" in g.out[-1]
    finally:
        printer.handlers['klippy:disconnect']()
        os.close(slave)
        shutil.rmtree(d)
    print("VDS_FLASH OK")


def test_real_image(path):
    img = flash.load_image(path)
    print("real image: %s" % (img.summary(),))
    fake, err = run_flasher(img)
    assert err is None, err
    assert fake.flashed == img.data
    print("real image fake update OK (%d blocks)" % (len(img.frames),))


if __name__ == '__main__':
    test_hex_checks()
    test_flasher()
    test_vds_flash()
    if os.environ.get('VDS_HEX'):
        test_real_image(os.environ['VDS_HEX'])
