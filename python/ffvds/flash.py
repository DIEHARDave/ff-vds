# ff-vds: firmware update for the Flashforge VDS over its serial bootloader
#
# The Creator 5's stock screen program updates the VDS like this (traced in
# its firmware, see PROTOCOL.md "Firmware update"):
#
#   1. "M17" on the normal 115200 8N1 link. The VDS may answer one line, then
#      restarts into its bootloader. Skipped when the VDS already reports
#      "Boot" in its status reply.
#   2. The port is reopened at 115200 8N1, raw. Anything the bootloader prints
#      in the first 3 s is read and dropped.
#   3. 'C' (0x43); the bootloader answers 0x06 (ready) or 0x07 (refuses, the
#      stock program stops there). Up to 4 tries, 5 s each.
#   4. The image in 1030-byte frames: 0x01, sequence number (from 0), byte
#      count of this 1 KB block (little endian), 1024 data bytes padded with
#      0xFF, CRC-16/XMODEM of those 1024 bytes (little endian). Each frame is
#      answered with 0x06; anything else, or nothing within 5 s, sends the
#      same frame once more.
#   5. 0x04 (end of transfer), answered with 0x06. The bootloader starts the
#      new firmware itself.
#
# Frames carry no address: the bootloader writes them one after the other
# from the start of its application area, 0x08005000 on the VDS. So the
# image must start there, which load_image() checks along with everything
# else it can check before anything is sent.
#
# This is the frame format of Flashforge's IAP bootloader, the one the AD5X
# IFS and toolhead board use (Kiln OS tools/flash_iap.py). The VDS's own
# bootloader differs in its serial settings (8N1 rather than 8E1), the
# command that enters it (M17 rather than F37) and the application address.
#
# Copyright (C) 2026 DIEHARDave
# This file may be distributed under the terms of the GNU GPLv3 license.
import os
import re
import struct
import time

APP_BASE = 0x08005000       # first byte of the VDS application
APP_LIMIT = 0x08010000      # past this is not a VDS image (they are ~28 KB)
RAM_BASE, RAM_LIMIT = 0x20000000, 0x20010000
BLOCK = 1024
SOH, EOT, ACK, REFUSED, NAK = 0x01, 0x04, 0x06, 0x07, 0x15
SYNC = b'C'
# Every VDS application answers M16 with a line starting like this
MARKER = b'M16 ok.'
MAX_FILE_BYTES = 1 << 20

# Timing of the stock program
M17_REPLY_TIMEOUT = 2.
DRAIN_SECONDS = 3.
DRAIN_QUIET = 0.02
SYNC_TRIES = 4
SYNC_TIMEOUT = 5.
FRAME_TIMEOUT = 5.
FRAME_TRIES = 2


class FlashError(Exception):
    """A failed update. written is True once a frame went out: from then on
    the VDS's application may be partly erased, and only a complete update
    brings it back (VDS_FLASH again, which finds the bootloader waiting)."""

    def __init__(self, msg, written=False):
        Exception.__init__(self, msg)
        self.written = written


def crc16(data):
    """CRC-16/XMODEM: polynomial 0x1021, initial value 0, no reflection."""
    crc = 0
    for b in bytearray(data):
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xffff
    return crc


def parse_hex(text):
    """Intel hex text -> {address: bytes} of its data records, in file
    order. Raises FlashError on anything malformed."""
    records = []
    upper = 0
    ended = False
    for num, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if ended:
            raise FlashError("line %d: data after the end record" % num)
        if not line.startswith(':') or len(line) < 11 or len(line) % 2 == 0:
            raise FlashError("line %d: not an Intel hex record" % num)
        try:
            raw = bytearray.fromhex(line[1:])
        except ValueError:
            raise FlashError("line %d: not hexadecimal" % num)
        count, addr, rtype = raw[0], (raw[1] << 8) | raw[2], raw[3]
        if len(raw) != count + 5:
            raise FlashError("line %d: length does not match its byte count"
                             % num)
        if sum(raw) & 0xff:
            raise FlashError("line %d: bad checksum" % num)
        payload = bytes(raw[4:4 + count])
        if rtype == 0:
            records.append((upper + addr, payload))
        elif rtype == 1:
            ended = True
        elif rtype == 2 and count == 2:
            upper = struct.unpack('>H', payload)[0] << 4
        elif rtype == 4 and count == 2:
            upper = struct.unpack('>H', payload)[0] << 16
        elif rtype in (3, 5) and count == 4:
            pass        # start address: the bootloader takes the vector table
        else:
            raise FlashError("line %d: unexpected record type %d" % (num,
                                                                    rtype))
    if not ended:
        raise FlashError("no end record: the file is cut short")
    if not records:
        raise FlashError("no data records")
    return records


def image_from_records(records):
    """(base, bytes) from data records. Gaps inside the image are filled with
    0xFF, which is what erased flash holds."""
    lo = min(a for a, d in records)
    hi = max(a + len(d) for a, d in records)
    if hi - lo > APP_LIMIT - APP_BASE:
        raise FlashError("data spans %d bytes (0x%08x-0x%08x), too much for a "
                         "VDS image" % (hi - lo, lo, hi - 1))
    image = bytearray(b'\xff' * (hi - lo))
    seen = bytearray(hi - lo)
    for addr, data in records:
        off = addr - lo
        if any(seen[off:off + len(data)]):
            raise FlashError("data at 0x%08x is given twice" % (addr,))
        image[off:off + len(data)] = data
        seen[off:off + len(data)] = b'\x01' * len(data)
    return lo, bytes(image)


def version_from_name(name):
    """'V1.0.5' from VDS_V1.0.5.hex or VDS_V1.0.1_0.hex, else None."""
    m = re.search(r'VDS_(V\d+(?:\.\d+)+)', os.path.basename(name))
    return m.group(1) if m else None


class Image(object):
    def __init__(self, path, base, data):
        self.path = path
        self.name = os.path.basename(path)
        self.base = base
        self.data = data
        self.version = version_from_name(path)
        self.frames = build_frames(data)

    def summary(self):
        return ("%s: %s%d bytes in %d blocks, 0x%08x-0x%08x" % (
            self.name, "firmware %s, " % self.version if self.version else "",
            len(self.data), len(self.frames), self.base,
            self.base + len(self.data) - 1))


def check_image(base, data):
    """Problems that make an image unsafe to send to a VDS (empty if none)."""
    problems = []
    if base != APP_BASE:
        problems.append(
            "starts at 0x%08x, not at the VDS application address 0x%08x "
            "(an IFS or printer board image?)" % (base, APP_BASE))
    if base + len(data) > APP_LIMIT:
        problems.append("ends at 0x%08x, past 0x%08x"
                        % (base + len(data) - 1, APP_LIMIT - 1))
    if len(data) < 8:
        problems.append("too short for a vector table")
        return problems
    sp, reset = struct.unpack('<II', data[:8])
    if not RAM_BASE < sp <= RAM_LIMIT:
        problems.append("initial stack pointer 0x%08x is outside the "
                        "VDS's RAM" % (sp,))
    if not (reset & 1) or not base <= (reset & ~1) < base + len(data):
        problems.append("reset vector 0x%08x does not point into the image"
                        % (reset,))
    if MARKER not in data:
        problems.append("no '%s' reply text: not VDS firmware"
                        % (MARKER.decode(),))
    return problems


def load_image(path):
    """Read and check a VDS_V*.hex file. Raises FlashError."""
    try:
        size = os.path.getsize(path)
        if size > MAX_FILE_BYTES:
            raise FlashError("%s is %d bytes, too big for a VDS image"
                             % (path, size))
        with open(path, 'r') as f:
            text = f.read()
    except (IOError, OSError) as e:
        raise FlashError("can't read %s: %s" % (path, e))
    except UnicodeDecodeError:
        raise FlashError("%s is not a text (Intel hex) file" % (path,))
    base, data = image_from_records(parse_hex(text))
    problems = check_image(base, data)
    if problems:
        raise FlashError("%s: %s" % (os.path.basename(path),
                                     "; ".join(problems)))
    return Image(path, base, data)


def build_frames(data):
    frames = []
    for seq, off in enumerate(range(0, len(data), BLOCK)):
        chunk = data[off:off + BLOCK]
        block = chunk + b'\xff' * (BLOCK - len(chunk))
        frames.append(struct.pack('<BBH', SOH, seq & 0xff, len(chunk))
                      + block + struct.pack('<H', crc16(block)))
    if len(frames) > 256:
        raise FlashError("%d blocks: the sequence number has one byte"
                         % (len(frames),))
    return frames


class Flasher(object):
    """Runs the update on an open 115200 8N1 port (a transport port: write,
    read, flush_input). log(text) gets one line per step; progress(done,
    total) after each frame."""

    def __init__(self, port, log=None, progress=None):
        self.port = port
        self.log = log or (lambda text: None)
        self.progress = progress or (lambda done, total: None)
        self.written = False
        self.m17_sent = False

    def _read_byte(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            data = self.port.read(1, remaining)
            if data:
                return bytearray(data)[0]

    def enter_bootloader(self):
        """Send M17. Returns the reply line ('' when none came: the VDS may
        restart without answering)."""
        self.port.flush_input()
        self.m17_sent = True
        self.port.write(b"M17\n", 1.)
        deadline = time.monotonic() + M17_REPLY_TIMEOUT
        buf = bytearray()
        while b'\n' not in buf:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            buf += self.port.read(64, remaining)
        line = bytes(buf).split(b'\n', 1)[0].decode('ascii', 'replace')
        line = line.strip()
        self.log("M17 -> %s" % (line or "no reply"))
        return line

    def drain(self, seconds=None):
        """Wait up to DRAIN_SECONDS for the bootloader's first output, then
        read until it is quiet. Returns what came."""
        seconds = DRAIN_SECONDS if seconds is None else seconds
        got = bytearray(self.port.read(256, seconds))
        while got:
            more = self.port.read(256, DRAIN_QUIET)
            if not more:
                break
            got += more
            if len(got) > 4096:
                break
        if got:
            self.log("bootloader said: %r" % (bytes(got[:80]),))
        return bytes(got)

    def sync(self):
        """'C' until the bootloader answers 0x06. Other bytes are skipped.
        Nothing is written to the VDS's flash before this succeeds."""
        for attempt in range(1, SYNC_TRIES + 1):
            self.port.flush_input()
            self.port.write(SYNC, 1.)
            deadline = time.monotonic() + SYNC_TIMEOUT
            others = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                b = self._read_byte(remaining)
                if b is None:
                    break
                if b == ACK:
                    self.log("bootloader ready (try %d)" % (attempt,))
                    return
                if b == REFUSED:
                    raise FlashError(
                        "the bootloader refused the update (0x07, "
                        "'Update :HD'); nothing was written")
                others.append(b)
            self.log("no answer to 'C' (try %d/%d)%s" % (
                attempt, SYNC_TRIES,
                ", got %r" % (bytes(others[:40]),) if others else ""))
        raise FlashError("the bootloader did not answer; nothing was written")

    def send(self, frames):
        total = len(frames)
        for i, frame in enumerate(frames):
            reply = None
            for attempt in range(FRAME_TRIES):
                self.written = True
                self.port.write(frame, 2.)
                reply = self._read_byte(FRAME_TIMEOUT)
                if reply == ACK:
                    break
                self.log("block %d/%d: %s, sending it again" % (
                    i + 1, total, "no answer" if reply is None
                    else "answer 0x%02x" % (reply,)))
            else:
                raise FlashError("block %d/%d was not accepted (%s)" % (
                    i + 1, total, "no answer" if reply is None
                    else "answer 0x%02x" % (reply,)), written=True)
            self.progress(i + 1, total)

    def finish(self):
        self.port.write(bytes([EOT]), 1.)
        reply = self._read_byte(FRAME_TIMEOUT)
        if reply != ACK:
            raise FlashError("end of transfer not confirmed (%s)" % (
                "no answer" if reply is None else "answer 0x%02x" % (reply,)),
                written=True)
        self.log("end of transfer confirmed")

    def run(self, image, send_m17=True):
        """The whole update. Raises FlashError; .written says whether the
        VDS's application may be damaged."""
        try:
            if send_m17:
                self.enter_bootloader()
            self.drain()
            self.sync()
            self.send(image.frames)
            self.finish()
        except FlashError:
            raise
        except Exception as e:      # serial errors, unplugged adapter
            raise FlashError("serial error: %s" % (e,), written=self.written)
