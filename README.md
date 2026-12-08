# ff-vds

> [!CAUTION]
> ## ⚠️ EXPERIMENTAL: one tester so far
>
> - The protocol was **reverse engineered** from the Creator 5 stock
>   firmware. One tester has run ff-vds with a real VDS (AD5X, IFS socket):
>   status, start, pause, stop and auto dehumidify worked.
> - Commands could do the wrong thing, or nothing. **Stay with the dryer**
>   while testing, and stop it from its own screen if anything looks wrong.
> - **Wiring:** the VDS link is RS-485 (data A, data B, GND). Which wire is A
>   isn't confirmed. Never connect the IFS socket's +24 V pin to an adapter.
> - Not affiliated with or supported by Flashforge. Use at your own risk.

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).

Klipper support for the **Flashforge VDS** filament dryer, as a plugin for
[Zmod](https://github.com/ghzserg/zmod) and
[Kiln OS](https://github.com/djvalic/kiln-os), and for any other Klipper
printer with Moonraker. It shows both chambers
(temperature, humidity, remaining time, state and faults) in Mainsail, Fluidd,
HelixScreen and macros. It can also start and stop drying from G-code.

> **Testers wanted.** The protocol was worked out from the Creator 5 stock
> firmware. One tester runs it on an AD5X with the VDS in the IFS socket. If
> you have a Creator 5 (Pro) with a VDS, please try it and send a report (see
> [Testing](#testing)).

## Supported setups

| Printer | Connection | Status |
|---|---|---|
| Creator 5 / 5 Pro with Zmod and **HelixScreen** (or headless) | VDS cable in the printer's VDS socket (`/dev/ttyS3`, found automatically) | Ready to test |
| Creator 5 / 5 Pro with Zmod and the **stock screen** | same | Not supported: the stock screen opens the VDS port itself. ff-vds will not open the port while it runs |
| AD5X, VDS in the **IFS socket** | IFS unplugged, VDS cable in its socket (`/dev/ttyS4`) | **Works** (one tester, Zmod), see [below](#vds-in-the-ad5x-ifs-socket) |
| AD5X with Zmod, **IFS and VDS together** | USB to RS-485 adapter (`/dev/ttyUSB0`) | Wiring known, adapter route not yet tested, see [below](#ad5x-ifs-and-vds-together) |
| AD5X with Kiln OS, IFS and VDS together | USB to RS-485 adapter (`/dev/serial/by-id/...` or `/dev/ttyUSB0`) | Same |

| Any Klipper printer (Voron, Sovol, Pi, ...) | USB to RS-485 adapter (`/dev/ttyUSB*`) | Installer ready ([below](#install-on-other-klipper-printers)); adapter route not yet tested |

Kiln OS's own kernel has the USB serial drivers (CH340/CH341, CP210x, FTDI,
PL2303, CDC-ACM), and Klipper may open `/dev/ttyUSB*` and `/dev/ttyACM*`
there, so the plugin needs no root part. Kiln falls back to the stock
AD5X kernel only when its own kernel failed to start; that kernel has no
USB serial drivers, so a USB adapter waits until Kiln's own kernel is back
(`VDS_PORTS` says so).

## Install on Zmod

Add to `mod_data/user.moonraker.conf`:

```ini
[update_manager ff-vds]
type: git_repo
channel: stable
path: /root/printer_data/config/mod_data/plugins/ff-vds
origin: https://github.com/DIEHARDave/ff-vds.git
is_system_service: False
primary_branch: main
```

Then run `ENABLE_PLUGIN name=ff-vds` in the console and reboot the printer.
A Klipper RESTART does not load new plugin code.

To remove it: `DISABLE_PLUGIN name=ff-vds`, then reboot.

On an AD5X, set the adapter in `mod_data/user.cfg` (see [Options](#options)).

## Install on Kiln OS

Needs Kiln OS 1.0 or later (plugin API 1.6). Over SSH:

```sh
cd /data/ad5x/plugins
git clone https://github.com/DIEHARDave/ff-vds.git
```

Then in the console: `ENABLE_PLUGIN NAME=ff-vds`. Kiln enables it and
restarts Klipper, which also links the VDS Dryer screen plugin where
HelixScreen is installed. Plug the adapter in and run `VDS_PORTS PROBE=1`.
Save the port it finds with `VDS_SET_PORT`, or put it in your own config
(`local.cfg`), and RESTART:

```ini
[ff_vds]
serial: /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0   # the name VDS_PORTS lists
```

Updates come through Software Updates in Mainsail/Fluidd (`ff-vds`).
To remove it: `DISABLE_PLUGIN NAME=ff-vds`. The screen plugin's link
(`config/helixscreen/plugins/ff-vds`) stays; delete it after
`REMOVE_PLUGIN`.

v0.2.1 and older had a root part (`ENABLE_PLUGIN NAME=ff-vds ROOT=1`). If
you enabled it that way, `DISABLE_PLUGIN NAME=ff-vds`, then
`ENABLE_PLUGIN NAME=ff-vds` removes root's copy (Kiln runs its
`uninstall.sh`). Leaving it does no harm.

## Install on other Klipper printers

For any printer running mainline Klipper (Python 3) and Moonraker: a Voron,
a Sovol, a Pi next to a Flashforge, ... (KIAUH-style install: `~/klipper`,
`~/printer_data`). The VDS connects through a USB adapter. As the user
Klipper runs as, over SSH:

```sh
cd ~
git clone https://github.com/DIEHARDave/ff-vds.git
~/ff-vds/klipper/install.sh
```

The installer links the Klipper module, adds `[include ff-vds.cfg]` to
`printer.cfg` (above the `SAVE_CONFIG` block; a backup is kept as
`printer.cfg.ff-vds.bak`), adds Klipper's user to the `dialout` group if
needed, adds the update entry to Software Updates, and restarts Moonraker
and Klipper. Other paths: `PRINTER_DATA=...` and `KLIPPER_DIR=...` before the
command.

Then plug in the adapter, run `VDS_PORTS`, and add the port to
`printer.cfg` below the include:

```ini
[ff_vds]
serial: /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0
```

To remove it: `~/ff-vds/klipper/uninstall.sh`, then delete your `[ff_vds]`
section.

> **Adapter type:** the VDS link is reported to be RS-485 (the tester's
> description of the AD5X IFS port it works on). If so, use a **USB-RS485**
> adapter (A, B, GND) rather than a TTL one. This is not confirmed yet; see
> [PROTOCOL.md](PROTOCOL.md), open question 4, and measure before wiring.

## Commands

| Command | Does |
|---|---|
| `VDS_STATUS` | Shows both chambers, faults and the firmware version |
| `VDS_REPORT` | Prints everything ff-vds knows, including the raw status line. Paste it into a test report |
| `VDS_PORTS [PROBE=1]` | Lists USB serial ports an adapter could be on. `PROBE=1` also asks each free port for a VDS (one `M16`, about 2 s per port) and names the one that answers. Ports another program has open, such as Klipper's MCUs, are skipped |
| `VDS_SET_PORT PORT=/dev/ttyUSB0` | Saves the port for `serial: auto` in `ff-vds-port.txt` next to `printer.cfg`; used after a Klipper `RESTART`. `PORT=NONE` removes it. Refused while `[ff_vds]` sets `serial:` itself, which always wins |
| `VDS_DRY CHAMBER=A\|B\|BOTH TEMP=55 MINUTES=480` | Starts drying. `TEMP` 45–85 °C, `MINUTES` 60–2880 |
| `VDS_STOP CHAMBER=A\|B\|BOTH` | Stops drying |
| `VDS_PAUSE CHAMBER=A\|B\|BOTH` | Pauses drying: the heater and the timer stop. There is no resume: `VDS_DRY` starts the timer over, `VDS_STOP` ends it |
| `VDS_AUTO_DEHUMIDIFY CHAMBER=A\|B\|BOTH ENABLE=0\|1` | Turns humidity mode on or off. `ENABLE=0` also stops a running chamber |
| `VDS_VERSION` | Reads the VDS firmware version |
| `VDS_CONFIG` | Reads the settings stored in the VDS (fields A..J) |
| `VDS_SET_CONFIG E=55 F=480` | Changes stored settings. Run `VDS_CONFIG` first |
| `VDS_CLEAR_COUNTERS` | Resets both chambers' total drying time |
| `VDS_FACTORY_RESET CONFIRM=1` | Factory reset of the VDS |
| `VDS_SEND CMD="M16"` | Experimental raw command. `M17` (bootloader) is always blocked: a VDS left in its bootloader only recovers through a printer-driven firmware update. `M20` needs `CONFIRM=1` |

## Options

Set them in `mod_data/user.cfg` (Zmod) or `local.cfg` (Kiln OS):

```ini
[ff_vds]
serial: auto              # auto = Creator 5 VDS socket; elsewhere the port
                          # VDS_SET_PORT saved. Or /dev/ttyUSB0,
                          # /dev/serial/by-id/..., usb:<vid>:<pid> or usb:<port>
#baud: 115200
#poll_interval: 2         # seconds between status polls
#max_temp: 85             # 45..85
#max_minutes: 2880        # 60..2880
#timeout: 2               # seconds, at least 2
#log_traffic: True        # log commands and status changes to klippy.log
#allow_stock_screen: False
#take_over_ifs_port: False # Zmod: stop zmod_ifs so a VDS can use /dev/ttyS4
```

## Status (for macros)

You don't need this section to install or use ff-vds. It's for writing your
own macros or dashboards.

**In the temperature graph.** The two chamber temperatures show up in
Mainsail and Fluidd as normal temperature sensors, `VDS_A` and `VDS_B`. There
is nothing to set up. Humidity isn't a temperature, so it isn't in the graph.

**In macros.** ff-vds keeps everything the dryer reports in Klipper under
`printer.ff_vds`. For example:

```ini
[gcode_macro VDS_HUMIDITY]
gcode:
    {% set a = printer.ff_vds.chamber_a %}
    {% if a %}
        RESPOND MSG="Chamber A: {a.humidity}% RH, {a.temperature}C, drying: {a.drying}"
    {% endif %}
```

`chamber_a` is empty until the first reading after a start, hence the `if`.

What's in `printer.ff_vds`:

| Name | Meaning |
|---|---|
| `connected` | True while the VDS answers |
| `version` | VDS firmware, for example `V1.0.3` |
| `error` | Why it isn't connected, or empty |
| `bootloader` | True if the VDS waits for a firmware update |
| `comm_fault` | True if the VDS reports error E001 |
| `port`, `model` | The serial port used and the printer model ff-vds detected |
| `port_saved` | True when the port came from `VDS_SET_PORT` |
| `restart_needed` | True after `VDS_SET_PORT` saved a new port; a Klipper `RESTART` uses it |
| `probe` | The last `VDS_PORTS PROBE=1`: `state` (`idle`, `running`, `done`), `id`, `found` (`port`, `version`), `lines` |
| `max_temp`, `max_minutes` | The limits `VDS_DRY` accepts here (from `[ff_vds]`) |
| `config` | The settings stored on the VDS, as `VDS_CONFIG` shows them (keys `A`..`J`) |
| `raw_status` | The last status line from the VDS, unparsed |
| `chamber_a`, `chamber_b` | One chamber each, below |

Each chamber:

| Name | Meaning |
|---|---|
| `state` | `idle`, `drying`, `paused` or `dehumidifying` |
| `drying`, `paused`, `dehumidifying` | True or False, the same as `state` |
| `temperature` | °C |
| `humidity` | % relative humidity |
| `remaining_minutes` | Time left while drying. While paused the VDS keeps counting it down (its own screen holds it); ignore it then |
| `humidity_mode` | True when auto dehumidify is on |
| `total_drying_minutes` | Drying time counted by the VDS; `VDS_CLEAR_COUNTERS` resets it |
| `faults`, `fault_codes` | Lists, empty when all is well, for example `thermistor` / `E003` |
| `control_state`, `raw` | Raw values for debugging |

## HelixScreen: VDS Dryer

Where HelixScreen is installed, the installers (Zmod `install.sh`,
`klipper/install.sh`, and on Kiln OS the plugin itself at each Klipper
start) also link the
**VDS Dryer** screen plugin from `helixscreen/ff-vds` into
`config/helixscreen/plugins`. It updates with ff-vds. Turn it on in
HelixScreen: Settings > Plugins > VDS Dryer (it asks for the G-code
permission), then add the VDS Dryer tile to the home screen.

![VDS Dryer tile on the HelixScreen home screen, both chambers drying](docs/images/helixscreen-home.png)

![VDS Dryer page: a card per chamber with readings, time left and the drying buttons](docs/images/helixscreen-page.png)

*An AD5X with Zmod, both chambers drying (screenshots from a tester).*

- The tile shows both chambers: temperature, humidity, and time left while
  drying. Tap it for the page.
- The page has a card per chamber: state, readings, time left, total drying
  time and faults, and buttons for the VDS's own PLA / PETG / ABS presets,
  Custom (temperature and time on the keypad), Pause, Stop and auto
  dehumidify on or off.
- A toast says when a chamber finishes drying or stops with a fault.
- **Find the VDS on a USB port** (on the page while the VDS isn't connected,
  and in the plugin's settings) runs `VDS_PORTS PROBE=1`. When a VDS
  answers, it asks to use that port, saves it with `VDS_SET_PORT` and offers
  a Klipper restart (not during a print).

HelixScreen 1.2 and later read `ff_vds` themselves and show the VDS in
their own Dryer widget and filament screens. On those builds this plugin
steps aside so the VDS isn't shown twice: its tile and page point to
HelixScreen's Dryer widget, and only **Find the VDS on a USB port** stays.

Every button runs a `VDS_*` command from [Commands](#commands). Installed
HelixScreen after ff-vds? Run the installer again (Kiln: `RESTART`).

## Testing

On a Creator 5 with HelixScreen and a VDS plugged in:

1. Install and reboot. Run `VDS_STATUS`. Does it say `connected`, and do the
   temperature and humidity match the VDS screen?
2. Run `VDS_VERSION` and `VDS_CONFIG`. Do the presets match the VDS menu?
3. Start a short dry: `VDS_DRY CHAMBER=A TEMP=45 MINUTES=60`. Does chamber A
   start, and does `remaining_minutes` count down? Then `VDS_STOP CHAMBER=A`.
4. Run `VDS_REPORT` once while idle and once while drying. Write down what
   the VDS screen shows at the same time.
5. Open an issue with the reports and the `ff_vds:` lines from `klippy.log`
   (`grep ff_vds /usr/data/logs/printer.log | tail -50`).

Worth a note if you spot it: whether `VDS_CLEAR_COUNTERS` does what
[PROTOCOL.md](PROTOCOL.md) says, and whether `humidity_mode` and
`total_drying_minutes` match the VDS screen. The VDS sends no error replies:
a command with a missing or out-of-range argument just gets no reply.

### VDS in the AD5X IFS socket

The AD5X's IFS socket is a serial port (`/dev/ttyS4`) at the same 115200 baud
as the Creator 5's VDS socket, so a VDS plugged into it (IFS unplugged) needs
no adapter.

**Field reports (December 2026):** a tester runs a VDS in an AD5X's IFS
socket on Zmod with ff-vds: status, `VDS_DRY`, `VDS_PAUSE`, `VDS_STOP` and
`VDS_AUTO_DEHUMIDIFY` all work (VDS firmware V1.0.3). The link is RS-485;
the VDS uses three pins of the socket (data A, data B, GND) and takes no
power from it. The catch: the IFS has to stay unplugged. To run both, see
[AD5X: IFS and VDS together](#ad5x-ifs-and-vds-together).

To try it:

1. Turn the printer off, unplug the IFS cable, plug in the VDS cable.
2. Free `/dev/ttyS4` for ff-vds:
   - **Zmod with the stock screen:** not possible (the stock screen drives the
     IFS port). Use HelixScreen or headless mode.
   - **Zmod (HelixScreen / headless):** Zmod's `zmod_ifs` polls the port even
     with no IFS. `take_over_ifs_port: True` stops it at startup (IFS
     functions stay off until you remove the option and reboot).
   - **Kiln OS:** add `[ifs]` with `enable: False` to `local.cfg`. An IFS
     running Klipper firmware (`[mcu ifs]`) can't be used this way; switch it
     back to Flashforge firmware first.
3. Configure and reboot (Zmod) or RESTART (Kiln OS):

```ini
[ff_vds]
serial: /dev/ttyS4
take_over_ifs_port: True    # Zmod only
```

ff-vds refuses `/dev/ttyS4` while an IFS driver still uses it, and
`VDS_STATUS` says what to change.

To go back: remove these lines (and `enable: False` on Kiln OS), turn the
printer off, plug the IFS back in.

### AD5X: IFS and VDS together

The AD5X has one IFS socket. To keep the IFS in it and still run the VDS,
connect the VDS through a **USB to RS-485 adapter** in one of the printer's
USB ports. The adapter we use is on the
[gear page](https://projects.die-hard.net/gear) (Amazon affiliate link).

What the adapter must be:

- **USB to RS-485** (not RS-232, not a TTL/UART adapter).
- A **CH340/CH341 or CP2102** chip. These work everywhere, also on the stock
  AD5X kernel (no drivers), where ff-vds talks to them itself. FTDI and PL2303
  adapters need the kernel's drivers (Zmod, Kiln OS's own kernel).
- **Automatic direction control**. Nearly every small USB RS-485 dongle has
  it; ff-vds can't switch direction itself.
- Terminals for **A, B and GND**.

Wiring, printer off:

1. Connect the VDS cable's two data wires to A and B and its ground wire to
   the signal GND. On the gear-page adapter that is terminals 1 (A), 2 (B)
   and 3 (GND); leave 4 (power GND) and 5 (5V) empty. Leave the socket's
   +24 V pin unconnected too (the VDS doesn't use it, and 24 V destroys the
   adapter).

   To keep the VDS cable whole, make a short lead: a 4-pin Micro-Fit 3.0
   housing that plugs into the VDS cable, with three wires to the adapter.
   The Micro-Fit kit on the [gear page](https://projects.die-hard.net/gear)
   has both halves (43020 and 43025) and the pins; crimping them takes a
   Micro-Fit crimp tool. Crimp only three positions: the ones that meet the
   VDS cable's GND and two data wires. Leave the +24 V position empty. The
   positions mirror when two halves mate, so go by which wire each one
   meets, not by a drawing of the socket.
2. Plug the adapter into a USB port of the printer and the IFS back into its
   socket.
3. Coming from the IFS-socket setup? Delete the `serial: /dev/ttyS4` and
   `take_over_ifs_port` lines, keep `[ff_vds]`, and reboot. ff-vds then
   starts without a port (`serial: auto`) and the IFS driver gets its socket
   back.
4. Run `VDS_PORTS PROBE=1`. It names the port the VDS answers on. "No VDS
   answered" with the adapter listed: swap A and B (which wire is A isn't
   confirmed yet; a swap does no harm) and probe again.
5. Save that port and restart Klipper:

```text
VDS_SET_PORT PORT=/dev/ttyUSB0
RESTART
```

   With HelixScreen, "Find the VDS on a USB port" on the VDS Dryer page does
   steps 4 and 5 for you. Or set `serial: /dev/ttyUSB0` in `[ff_vds]`
   yourself (the `/dev/serial/by-id/...` name VDS_PORTS lists stays the same
   if you move the adapter to another USB port; Kiln OS on the stock kernel:
   the `usb:...` name) and reboot.

No `take_over_ifs_port` here: Zmod's IFS driver keeps the IFS socket.

**Adapter or LaneTag Hub?** For one IFS and one VDS, the adapter is the simple
answer: a few dollars, three wires, no firmware. [LaneTag
Hub](https://github.com/DIEHARDave/lanetag-hub) is for running **two to four
IFS units** as one 8–16 lane IFS. VDS support is planned in the hub, so a
VDS can share it later, but the hub is not hardware-tested yet. Use the
adapter unless you want more IFS units.

## How it works

The VDS speaks a plain-text, G-code-style protocol at 115200 baud: `M14`
polls status, `M10` starts drying, `M11` stops it, and so on. This is the
same design as the AD5X IFS. Details, including what is still a guess, are in
[PROTOCOL.md](PROTOCOL.md).

## Development

```sh
python3 test_ff_vds.py                # Linux/WSL; runs against a fake VDS on a pty
lua tests/helixscreen_harness.lua     # the VDS Dryer screen plugin, fake HelixScreen API
python3 helixscreen/make_ui.py        # rewrites the page XML after editing the script
```

No dependencies beyond the Python standard library (Zmod: 3.8, Kiln OS:
3.14). `python/ffvds/transport/` is vendored from
[lanetag-nfc](https://github.com/DIEHARDave/lanetag-klipper); keep the two in
sync. Kiln OS layout: `plugin.json`, `plugin.cfg`, `moonraker.conf`,
`extras/ff_vds.py`. Zmod layout: `ff-vds.cfg`, `ff_vds.py`,
`install.sh`, `uninstall.sh`. Other Klipper printers: `klipper/` (entry
point, installer, Moonraker entry). All three load the same `python/ffvds`
package.

## License

GPLv3, see [LICENSE](LICENSE).
