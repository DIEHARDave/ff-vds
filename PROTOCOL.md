# Flashforge VDS serial protocol

Two independent sources, both static analysis. **Nothing here has been checked against a real VDS
yet.**

1. **Printer side:** reverse engineered from the Creator 5 stock screen binary
   `/usr/prog/PROGRAM/software/firmwareExe` (MIPS32 LE, md5 `decae3157709b8de8e4aac8cb63952eb`,
   stock firmware installed on 2026-12-01) with Ghidra 12.2 headless.
2. **VDS side:** the [Creator 5 VDS Drying Box](https://gitlab.com/parallel-7/flashforge-api-docs/-/wikis/Creator-5-VDS-Drying-Box)
   page of the Parallel-7 flashforge-api-docs wiki, written from a study of the VDS's own firmware
   (V1.0.1). Marked "wiki" below.

Where the two agree, the table gives no source. Items marked *unconfirmed* are guesses from the
code paths around them.

## Transport

| Item | Value | Source |
|---|---|---|
| Port on the C5 | `/dev/ttyS3` (the 4-pin VDS socket) | `FUN_00a82cf8` builds `DryingService("/dev/ttyS3", 115200, 100)`; wiki |
| Baud | 115200 | same call, `0x1c200`; wiki |
| Framing | 8N1, raw, `CLOCAL`, `CREAD`, no flow control | `FUN_00c1f374`: `cfmakeraw`, `c_cflag \|= CS8\|CREAD\|CLOCAL` |
| Line end | Commands end with LF. Replies end with CR LF | builders append `"\n"`; wiki |
| Reply timeout | 2000 ms. The wiki says to wait at least 2 s | every `DryingService` command uses `readLine(..., 2000)` |
| Retries | 2 attempts with 100 ms between them | `FUN_00c1389c` worker loop |
| Status poll | every 100 ms while subscribed | constructor arg `100` |
| Input flush | before every command | `FUN_00c1feec` |

The transport class also accepts `unix:<path>` and then talks over a Unix socket instead of the
tty, which suggests Flashforge tests against an emulator.

All traffic is ASCII text. A command is `M<n>` followed by letter/value pairs in any order; the
VDS ignores letters it does not know. A successful command gets exactly one reply line that starts
with `M<n> ok.`.

**No error replies (wiki).** A command with a missing required argument, or with a value outside
its valid range, gets no reply at all. A timeout is the only sign of a bad command.

**Chamber selector:** `C0` = chamber A, `C1` = chamber B, `C2` = both.

## Commands

The internal command enum of the stock screen is in brackets.

| Cmd | Syntax | Meaning | Reply |
|---|---|---|---|
| M10 [0] | `M10 C<ch> L<temp> S<min>` | Start drying. `temp` 45–85 °C, `min` 60–2880 (1–48 h). The stock UI sends the preset values for chamber A when `ch`=2 | `M10 ok.` |
| M11 [2] | `M11 C<ch>` | Stop drying. The stock UI asks "Confirm to stop drying of Chamber A?" first and sends it once per chamber for "both" | `M11 ok.` |
| M12 [1] | `M12 C<ch>` | Pause drying: heater off, the VDS screen's timer stops (M14 v4 keeps counting down), M14 v0 = 3 (seen on V1.0.3). The next M10 starts the timer over; M11 stops. The stock UI sends it from the `HandyDrying` page, once per chamber | `M12 ok.` |
| M13 [3] | `M13 C<ch> L<0\|1>` | Humidity mode off or on for one chamber. The setting persists. `L0` also stops a running chamber (wiki). Sent from `HumidityModeSettings` | `M13 ok.` |
| M14 | `M14` | Status poll, see below | `M14 ok. ...` |
| M15 [11] | `M15` | Clear both chambers' cumulative drying time (status field v6) (wiki) | `M15 ok.` |
| M15 [4] | `M15 C<a> S<b>` | *Unknown.* The stock screen has a builder for it but no UI caller. The wiki lists only the plain `M15` | `... ok.` |
| M16 [5] | `M16` | Firmware version | `M16 ok. V1.0.1`. The stock screen also accepts `V<version>_<suffix>` and shows the text up to `_` |
| M17 [6] | `M17` | Enter the bootloader for a firmware update. The VDS writes a flag and resets. The wiki says it **never replies**; the stock screen still waits 2 s for an `ok.` line. **Never send by hand:** the VDS then waits in its bootloader until a firmware update finishes (`VDS_FLASH`, below) | none (wiki) |
| M18 [10] | `M18 C<0\|1>` | Fan control (wiki). Sets or clears two hardware output bits together, with inverted polarity: `C0` sets them, `C1` clears them. No stock UI caller | `M18 ok.` |
| M19 | `M19` | Reserved. Empty handler (wiki) | none |
| M20 [9] | `M20` | Factory reset: restore defaults, stop any running chamber, persist | `M20 ok.` |
| M21 [7] | `M21 A<a> B<b> C<0\|1> D<0\|1> E<e> F<f> G<g> H<h> I<i> J<j>` | Write device config, see below. All ten letters are required | `M21 ok.` |
| M22 [8] | `M22` | Read device config | `M22 ok. a b c d e f g h i j` |

### M14 status reply

```
M14 ok. <comm_fault> A:<v0> <v1> <v2> ... <v10> B:<v0> <v1> ... <v10>
```

- Tokens are split on spaces.
- `comm_fault`: the stock screen treats non-zero as error E001 (code 0x219, fault on the link to
  the screen). The wiki says VDS firmware V1.0.1 always sends 0 here.
- Each chamber block starts with `A:` or `B:` with `v0` attached, followed by 10 plain integers.
  The stock screen drops a block with fewer than 11 values and keeps the previous state.
- If the reply contains `Boot`, the VDS is in its bootloader. The screen then counts 3 such
  replies and offers a firmware upgrade.

| Value | Meaning | ff-vds field | Stock screen |
|---|---|---|---|
| v0 | Run state of a second control list inside the VDS (wiki) | `control_state` | ignored (`readStatus` skips index 0) |
| v1 | State: 2 = timed drying, 1 = drying started by humidity mode, other = idle | `state` | `MainWindow:DryingCheck` pops "Chamber A drying completed" when the drying flag drops (3× debounce) |
| v2 | Relative humidity, % | `humidity` | shown next to `water.png` |
| v3 | Temperature, °C: the value the VDS shows on its own screen, not the raw sensor reading. Within 2 °C of the target it reports the target (see [VDS firmware versions](#vds-firmware-versions)) | `temperature` | shown next to `temp_32.png` |
| v4 | Remaining time, minutes | `remaining_minutes` | shown as `HH:MM` under "Remaining time" |
| v5 | Humidity mode enabled (wiki) | `humidity_mode` | stored, not shown |
| v6 | Cumulative drying time, minutes; cleared by `M15` (wiki) | `total_drying_minutes` | stored, not shown |
| v7 | Fault: humidity sensor reply failed its data check | `humidity_sensor` | E002 (A) / E006 (B) |
| v8 | Fault: thermistor open or shorted (its reading is outside the lookup table). Temperature reads 0 and the run ends: v1 drops to idle (the wiki says the chamber pauses) | `thermistor` | E003 / E007 |
| v9 | Fault: temperature. Set when the averaged temperature is above 99.99 °C, and also when a timer check finds the chamber more than 5 °C below its target (heating failure). Firmware 1.0.1 flags it and keeps drying; 1.0.5 ends the run like v8 and v10 | `over_temperature` | E004 / E008 |
| v10 | Fault: a fan runs but reports too few speed pulses for 3 check periods. The run ends (wiki: pauses) | `fan` | E005 / E009 |

UI error codes: E001 = 0x219, then A faults 0x21a–0x21d, B faults 0x21e–0x221.

The wiki says the humidity sensor sits on a two-wire bus that also holds a small memory chip.

### M21 / M22 config

Field order is the same in both commands. M22 output can be sent back as M21 input unchanged.

| Field | Type | Meaning |
|---|---|---|
| A | int | Humidity limit for chamber A, % RH. The VDS stores it ×100 and M22 divides by 100 (wiki) |
| B | int | Humidity limit for chamber B, same format |
| C | bool | Flag. *Unconfirmed:* the stock UI uses it as the drying completion sound |
| D | bool | Flag. *Unconfirmed:* the stock UI uses it as the drying completion notification, and copies it into the flag that gates its "drying completed" popup |
| E, F | int | Preset 1 (stock UI: PLA series): temperature °C, time minutes |
| G, H | int | Preset 2 (PETG series): temperature °C, time minutes |
| I, J | int | Preset 3 (ABS and others): temperature °C, time minutes |

The screen also keeps its own per-material preset table (`/usr/data/firmwareRes/config/filament_drying.conf`
once edited, compiled-in defaults otherwise) and warns "Temperature set too high; the material may
soften." Those limits are UI-side; the VDS limit is 85 °C.

### Defaults (wiki, restored by M20)

| Item | Default |
|---|---|
| Chamber A / B temperature | 50 °C |
| Chamber A / B time | 480 min (8 h) |
| Humidity limits A / B | 50.00 % / 30.00 % |
| Preset 1 | 50 °C, 8 h |
| Preset 2 | 60 °C, 8 h |
| Preset 3 | 80 °C, 8 h |

### Firmware update

After each printer update the stock firmware compares the M16 reply with the version in a
`VDS_V*.hex` file from the update package. A mismatch starts a flash through M17, with no dialog
on the screen (wiki). ff-vds blocks M17 in `VDS_SEND`; `VDS_FLASH` runs the update below.

How the stock screen flashes the VDS (traced in `firmwareExe` 2026-12-22; Creator 5 control
packages 1.2.9 and 1.3.0 ship `VDS_V1.0.1_0.hex`):

1. If the status reply contains `Boot`, the VDS already waits in its bootloader: skip to step 3.
2. `M17` on the normal link. The stock screen waits up to 2 s for a reply line and checks `ok.`.
3. It stops polling, closes the port and starts a thread with a built-in copy of Flashforge's
   `IAPCommand` on `/dev/ttyS3`, **115200 8N1**. The standalone `IAPCommand` that the same
   control package uses for the printer's boards (and the AD5X uses for its IFS and toolhead
   board) opens its port at 8E1 instead.
4. It reads whatever the bootloader prints for up to 3 s.
5. Sync: send `C` (0x43); the bootloader answers 0x06 (ready) or 0x07 (`Update :HD`: refused,
   the stock screen stops without writing). One byte read with a 5 s timeout; 2 tries, then 2
   more.
6. The image in 1030-byte frames: 0x01, sequence number (u8 from 0), byte count of the block
   (u16 LE; 1024 except the last), 1024 data bytes padded with 0xFF, CRC-16/XMODEM (poly 0x1021,
   init 0) of those 1024 bytes (u16 LE). After each frame: wait 300 ms, read one byte; 0x06 =
   next frame, anything else or nothing in 5 s = send the same frame once more, then give up.
7. End: 0x04, answered with 0x06. Nothing more is sent: like the AD5X IFS, the VDS starts the
   new firmware itself (Kiln OS's flasher sends `A` here only for the AD5X toolhead board). On
   failure the stock screen reopens the port and polls again.

Frames carry no address: blocks are cut from the hex file's first address on, and the bootloader
writes them from its application start. VDS images start at **0x08005000** (a 20 KB bootloader
below; 1.0.1 and 1.0.5 both have the stack at 0x200022c8 and the reset vector at 0x0800512d).
IFS and Creator 5 board images start at 0x08010000. 1.0.5 is 28,784 bytes (29 frames) and says
`M16 ok. V%d.%d.%d_2026.10.22_Alpha`; apart from that version text, 1.0.1 and 1.0.5 contain the
same strings.

`VDS_FLASH` follows these steps with two changes: it flushes input before `C` instead of after
it, and it skips other bytes while waiting for the sync answer. Before sending anything it
checks the file: valid Intel hex, one image from 0x08005000 below 0x08010000, a stack pointer
in RAM, a reset vector into the image, and the `M16 ok.` reply text.

### VDS firmware versions

Flashforge publishes no VDS release notes. What changed from 1.0.1 (the `VDS_V1.0.1_0.hex` in
Creator 5 control packages 1.2.9 and 1.3.0) to 1.0.5 (`VDS_V1.0.5.hex`, built 2026-10-22, from a
tester) comes from comparing the two images in Ghidra (Cortex-M Thumb at 0x08005000). There is
no 1.0.3 image, so some of this may already be in 1.0.3, the version seen on a real VDS.

Both images: 291 and 292 functions, 284 identical. Default settings, the 7-segment font, the
thermistor table and every text string are the same apart from the version.

| Change in 1.0.5 | Effect |
|---|---|
| Fault v9 now ends the drying run | 1.0.1 raised E004 / E008 and kept drying. The chamber event handler (event = fault index + 6) already ended the run for v8 (thermistor) and v10 (fan) |
| Settings memory: 5 ms after each byte written, was 2 ms | The settings (M21 fields, counters) sit in an I2C memory chip (address 0xA0). Such chips take up to 5 ms per write, so 1.0.1 could lose a save |
| Reported temperature capped near the top | v3 and the VDS screen: a real 85–89 °C shows as 85 °C, above 89 °C shows 4 °C less than real. For targets of 75–85 °C an overshoot up to 1.5 °C shows as the target, more shows 1.5 °C less |
| Version on the screen at power-up | The VDS shows "105" briefly, then lights every segment (the only start-up test in 1.0.1) |
| M16 reply | `M16 ok. V1.0.5_2026.10.22_Alpha`, printed from numbers (1.0.1: the fixed `M16 ok. V1.0.1`) |

The temperature smoothing itself is older: in 1.0.1 too, v3 reports the target while the real
temperature is within 2 °C of it, and a value pulled toward the target when it is 2–4 °C away.
Below or above that it reports the real temperature.

## Code map (firmwareExe virtual addresses)

| Function | Address |
|---|---|
| `DryingService` constructor | `00c117e4` |
| open transport | `00c11a3c` → `00c1f374` (tty or `unix:`), baud table `00c1ff4c` |
| start / stop worker thread | `00c11bf8` / `00c11cac`, worker loop `00c1389c` |
| command dispatch by enum | `00c142c0` |
| `readStatus` (M14) | `00c13084`, parser `00c1cc74` |
| M22 parse | `00c1d6ec` |
| M16 parse | `00c1cac0` |
| reply `ok.` check | `00c1ca34` |
| command builders M10…M22 | `00c1bc48`…`00c1c990` |
| public enqueue API | `00c11d38` (M10), `00c11ea8` (M12), `00c1200c` (M11), `00c122f0` (M13), `00c12478` (M15 C S), `00c125e4` (M16), `00c12748` (M15), `00c128a0` (M22), `00c12a04` (M21), `00c12b68` (M17), `00c12cc0` (M20), `00c12170` (M18) |
| status subscribe | `00c12e18`; snapshot copy (`DryingInfo`, 0x34 bytes) `00c1302c` |
| fault check / E-codes | `00bc1e6c`, code table at `01068220` |
| drying-complete popup logic | `00a69b84` |
| factory test (`BoardTest`) M16 / M20 | `00b8c1d4` / `00b8be34` |

## DryingInfo layout (0x34 bytes)

Per chamber, stride 0x18 (A at +0x00, B at +0x18):

| Offset | Field |
|---|---|
| +0x00 | temperature (v3) |
| +0x04 | humidity (v2) |
| +0x08 | remaining minutes (v4) |
| +0x0c | drying (v1 == 2) |
| +0x0d | humidity mode drying (v1 == 1) |
| +0x0e | humidity mode enabled (v5 != 0) |
| +0x0f…+0x12 | faults v7…v10 |
| +0x14 | cumulative drying time (v6) |

Then +0x30 = comm fault (status token 2 != 0), +0x31 = bootloader mode.

## Seen on a real VDS (2026-12-07)

VDS firmware `V1.0.3_2026.9.28_Alpha` in an AD5X IFS socket (`/dev/ttyS4`), ff-vds on Zmod.
`M16`, `M22`, `M10`, `M11`, `M12`, `M13` and the `M14` poll all answer as described above.

| Step | Chamber A in `M14` (v0..v10) | Notes |
|---|---|---|
| idle | `0 0 27 21 0 0 150 0 0 0 0` | v2 = humidity 27 %, v3 = 21 °C, v6 = 150 total minutes |
| drying (`M10`) | `2 2 22 44 60 0 150 0 0 0 0` | v0 = 2, v1 = 2, heating, v4 = 60 minutes left |
| after `M12 C0` (pause) | `3 2 18 45 58 0 150 0 0 0 0` | **v0 = 3**, v1 stays 2, v4 keeps counting |
| after `M11 C0` (stop) | `0 0 20 35 0 0 150 0 0 0 0` | all back to idle; v6 unchanged |

`M13 C1 L1` set chamber B's v5 to 1 and `L0` back to 0. With humidity mode on, chamber B
(29 %, limit A/B = 50/30 %) did not start: it was under its limit.

Second run, target 70 °C for 120 minutes (the chamber reached 70 °C in about 2 minutes):

| Step | Chamber A | Notes |
|---|---|---|
| drying | `2 2 13 70 118 0 150 0 0 0 0` | |
| `M12 C0`, at once | `3 2 12 70 118 0 150 0 0 0 0` | v0 = 3 |
| one minute later | `3 2 14 54 117 0 150 0 0 0 0` | cooling to 54 °C: the heater is off |

A third run, paused at 70 °C: `3 2 12 70 118`, one minute later `3 2 13 57 116`, two minutes
later `3 2 14 55 115`. **v4 keeps counting down while paused** (about a minute per minute),
although the time left on the VDS screen stays the same. ff-vds shows
no time left while paused.

The tester saw the heater and the timer stop on the VDS screen. A new `M10` restarted the
timer (no resume). `M11` stopped the chamber and the VDS played a tune.

Confirmed: v2 humidity, v3 temperature, v4 minutes left, v5 humidity mode, `M11` stops.
**v0 = 3 with v1 = 2 means paused** (it read 3 at 54 °C, far below the 70 °C target).
ff-vds reports that as `state: paused`.

## Open questions (need a capture from a real VDS)

1. Everything above, on real hardware: both sources are static analysis.
2. What `M15 C<a> S<b>` does, if the VDS accepts it at all.
3. What the M21 C and D flags do inside the VDS.
4. Settled (see above): a paused chamber reads v0 = 3, v1 = 2; M10 starts it over. Still open:
   v0 for a humidity-mode run, and whether any command resumes a pause.
5. The VDS socket pinout and logic level. Neither source covers it. This must be known before
   anyone wires a USB-serial adapter to a VDS on an AD5X.

   **Field report (December 2026):** a VDS plugged into an AD5X's IFS socket (`/dev/ttyS4`, IFS
   unplugged, Zmod) was not damaged. The tester describes the port as RS-485. The VDS did not
   answer Zmod's IFS polls (`F13\r\n`) and sent nothing on its own. So the IFS socket appears
   physically compatible with the VDS cable, and the VDS ignores IFS commands. Zmod's IFS driver
   uses that port with plain serial calls (no RS-485 ioctl), so any direction switching is
   handled below user space and ff-vds can use the port the same way. Not yet confirmed: ff-vds
   actually exchanging `M14` with a VDS on that port.

   What is known or likely so far:
   - The VDS has its own mains power supply, so it does not need power from the printer. The
     printer side of the socket may still carry a supply pin (24 V or 5 V), for example if the
     C5 reuses the IFS socket wiring.
   - With two separate supplies, the cable must join the grounds, so one pin is GND. The likely
     layout is GND, TX, RX and one other pin (an unused or live supply pin, or a detect pin).
   - The firmware does not need a detect pin. It treats the VDS as present while it answers
     status polls ("drying box no heartbeat" hides it in the UI).
   - The AD5X IFS link may be RS-485 rather than TTL: the IFS firmware drives an extra pin (PA11)
     high when it sets up the port, which looks like a transmit enable. The same could be true
     of the VDS. If so, a TTL adapter will not work and could be damaged.

   To settle it:
   - **Printer side**, nothing plugged in, printer on: find GND (continuity to the frame or the
     PSU negative terminal), then measure every other pin against it. A steady 24 V or 5 V means
     a supply pin.
   - **VDS side**, VDS on its own power and unplugged from the printer: a pin idling at a steady
     3.3 V or 5 V is the VDS's TX (TTL). Two pins near half-voltage that move against each other
     during traffic are RS-485 A/B.
   - An 8-pin transceiver chip (MAX485, SP3485 or similar) next to either socket means RS-485.

   Wiring an adapter (TTL only): adapter GND to GND, adapter TX to VDS RX, adapter RX to VDS TX.
   Leave the adapter's VCC pin and the VDS's 4th pin unconnected.
