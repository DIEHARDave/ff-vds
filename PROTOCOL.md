# Flashforge VDS serial protocol

Reverse engineered from the Creator 5 stock screen binary
`/usr/prog/PROGRAM/software/firmwareExe` (MIPS32 LE, md5 `decae3157709b8de8e4aac8cb63952eb`,
stock firmware installed on 2026-12-01). Static analysis only, using Ghidra 12.2 headless. **Nothing
here has been checked against a real VDS yet.** Items marked *unconfirmed* are guesses from the
code paths around them.

## Transport

| Item | Value | Source |
|---|---|---|
| Port on the C5 | `/dev/ttyS3` (the 4-pin VDS socket) | `FUN_00a82cf8` builds `DryingService("/dev/ttyS3", 115200, 100)` |
| Baud | 115200 | same call, `0x1c200` |
| Framing | 8N1, raw, `CLOCAL`, `CREAD`, no flow control | `FUN_00c1f374`: `cfmakeraw`, `c_cflag \|= CS8\|CREAD\|CLOCAL` |
| Line end | `\n` on commands, replies read up to `\n` | builders append `"\n"`, reader waits for a line |
| Reply timeout | 2000 ms | every `DryingService` command uses `readLine(..., 2000)` |
| Retries | 2 attempts with 100 ms between them | `FUN_00c1389c` worker loop |
| Status poll | every 100 ms while subscribed | constructor arg `100` |
| Input flush | before every command | `FUN_00c1feec` |

The transport class also accepts `unix:<path>` and then talks over a Unix socket instead of the
tty, which suggests Flashforge tests against an emulator.

All traffic is ASCII text. Each command gets exactly one reply line. A command succeeded when its
reply contains `ok.`.

## Commands

The internal command enum is in brackets. "UI caller" is the stock screen code that sends it.

| Cmd | Syntax | Meaning | Reply |
|---|---|---|---|
| M10 [0] | `M10 C<ch> L<temp> S<min>` | Start drying. `ch` 0=A, 1=B, 2=both. `temp` °C, `min` minutes. UI sends the preset values for chamber A when `ch`=2 | `... ok.` |
| M11 [2] | `M11 C<ch>` | Stop drying in chamber `ch` (0/1). The UI asks "Confirm to stop drying of Chamber A?" first and sends it once per chamber for "both" | `... ok.` |
| M12 [1] | `M12 C<ch>` | *Unconfirmed:* start drying with the settings stored in the VDS. Sent from the `HandyDrying` page for A, B or both (once per chamber) | `... ok.` |
| M13 [3] | `M13 C<ch> L<0\|1>` | Turn auto-dehumidification on or off for one chamber. Sent from `HumidityModeSettings` | `... ok.` |
| M14 | `M14` | Status poll, see below | `M14 ok. ...` |
| M15 [11] | `M15` | *Unknown.* Builder exists, no UI caller found | `... ok.` |
| M15 [4] | `M15 C<a> S<b>` | *Unknown.* Builder exists, no UI caller found | `... ok.` |
| M16 [5] | `M16` | Firmware version | `M16 ok. V<version>_<suffix>` (the UI shows the text from `V` up to `_`) |
| M17 [6] | `M17` | Enter bootloader to prepare a firmware upgrade. **Do not send** unless you are flashing VDS firmware | `... ok.` |
| M18 [10] | `M18 C<0\|1>` | *Unknown* global on/off. No UI caller found | `... ok.` |
| M20 [9] | `M20` | Factory reset of the VDS | contains `ok` |
| M21 [7] | `M21 A<a> B<b> C<0\|1> D<0\|1> E<e> F<f> G<g> H<h> I<i> J<j>` | Write device config, see below | `... ok.` |
| M22 [8] | `M22` | Read device config | `M22 ok. a b c d e f g h i j` |

### M14 status reply

```
M14 ok. <comm_fault> A:<v0> <v1> <v2> ... <v10> B:<v0> <v1> ... <v10>
```

- Tokens are split on spaces.
- `comm_fault`: non-zero means the VDS reports a fault on its link to the screen (UI error E001,
  code 0x219).
- Each chamber block starts with `A:` or `B:` with `v0` attached, followed by 10 plain integers.
  A block with fewer than 11 values is dropped and the previous state is kept.
- If the reply contains `Boot`, the VDS is in its bootloader. The screen then counts 3 such
  replies and offers a firmware upgrade.

| Value | Meaning | Evidence |
|---|---|---|
| v0 | *Unknown*, not read by the screen | `readStatus` skips index 0 |
| v1 | State: 2 = drying, 1 = auto-dehumidifying, other = idle | stored as two flags; `MainWindow:DryingCheck` pops "Chamber A drying completed" when the drying flag drops (3× debounce) |
| v2 | Humidity, % | `SingleBoxSettingsFrag` shows it next to `water.png` |
| v3 | Temperature, °C | shown next to `temp_32.png` |
| v4 | Remaining time, minutes | shown as `HH:MM` under "Remaining time" |
| v5 | *Unknown* flag | stored, not read by any UI path found |
| v6 | *Unknown* integer | stored, not read by any UI path found |
| v7 | Fault: temperature/humidity sensor | E002 (A) / E006 (B) |
| v8 | Fault: temperature sensor | E003 / E007 |
| v9 | Fault: heating module | E004 / E008 |
| v10 | Fault: fan | E005 / E009 |

UI error codes: E001 = 0x219, then A faults 0x21a–0x21d, B faults 0x21e–0x221.

### M21 / M22 config

Field order is the same in both commands. The stock UI groups them as:

| Field | Type | Meaning |
|---|---|---|
| A | int | Auto-dehumidification humidity value. *Unconfirmed* whether this is the threshold or the target |
| B | int | The other of threshold / target humidity |
| C | bool | *Unconfirmed:* drying completion sound |
| D | bool | *Unconfirmed:* drying completion notification. The screen also copies it into the flag that gates its "drying completed" popup |
| E, F | int | Preset 1 (PLA series): temperature °C, time minutes |
| G, H | int | Preset 2 (PETG series): temperature °C, time minutes |
| I, J | int | Preset 3 (ABS and others): temperature °C, time minutes |

The screen also keeps its own per-material preset table (`/usr/data/firmwareRes/config/filament_drying.conf`
once edited, compiled-in defaults otherwise) and warns "Temperature set too high; the material may
soften." Those limits are UI-side; the VDS limit is 85 °C according to Flashforge.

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
| +0x0d | auto-dehumidifying (v1 == 1) |
| +0x0e | v5 != 0 |
| +0x0f…+0x12 | faults v7…v10 |
| +0x14 | v6 |

Then +0x30 = comm fault (status token 2 != 0), +0x31 = bootloader mode.

## Open questions (need a capture from a real VDS)

1. What M12, M15, M15 C S and M18 do.
2. What status v0, v5 and v6 are. Likely candidates: target temperature, heater or fan state, door or lid sensor.
3. Which of M21 A/B is the threshold and which is the target.
4. The VDS socket pinout and logic level. This must be known before anyone wires a USB-serial
   adapter to a VDS on an AD5X.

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
