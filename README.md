# ff-vds

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).

Klipper support for the **Flashforge VDS** filament dryer, as a plugin for
[Zmod](https://github.com/ghzserg/zmod) and
[Kiln OS](https://github.com/djvalic/kiln-os). It shows both chambers
(temperature, humidity, remaining time, state and faults) in Mainsail, Fluidd,
HelixScreen and macros. It can also start and stop drying from G-code.

> **Testers wanted.** The protocol was worked out from the Creator 5 stock
> firmware. Nobody has run this on a real VDS yet. If you have a Creator 5
> (Pro) with a VDS, please try it and send a report (see
> [Testing](#testing)). Once the Creator 5 works, the next step is the AD5X
> through a USB-serial adapter.

## Supported setups

| Printer | Connection | Status |
|---|---|---|
| Creator 5 / 5 Pro with Zmod and **HelixScreen** (or headless) | VDS cable in the printer's VDS socket (`/dev/ttyS3`, found automatically) | Ready to test |
| Creator 5 / 5 Pro with Zmod and the **stock screen** | same | Not supported: the stock screen opens the VDS port itself. ff-vds will not open the port while it runs |
| AD5X with Zmod | USB-serial adapter, kernel driver (`/dev/ttyUSB0`) | Needs the VDS socket pinout and signal level first. Do not wire it yet |
| AD5X with Kiln OS | USB-serial adapter driven over usbfs (`usb:1a86:7523`) | Same: wait for the pinout |
| AD5X, VDS in the **IFS socket** | IFS unplugged, VDS cable in its socket (`/dev/ttyS4`) | Possible if the socket wiring matches the C5's VDS socket. Measure first, see [below](#vds-in-the-ad5x-ifs-socket) |

Kiln OS on the AD5X has no USB serial drivers, so ff-vds talks to CH340/CH341,
CP210x and CDC-ACM adapters itself. PL2303 and FTDI adapters only work where
the kernel has their drivers (Zmod).

## Install on Zmod

Add to `mod_data/user.moonraker.conf`:

```ini
[update_manager ff-vds]
type: git_repo
channel: dev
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

Then in the console: `ENABLE_PLUGIN NAME=ff-vds ROOT=1`. `ROOT=1` lets the
plugin's root part start a small USB watcher that gives Klipper access to
the USB-serial adapter. Plug the adapter in and run `VDS_PORTS`. Put the port
it shows in your own config (`local.cfg`) and RESTART:

```ini
[ff_vds]
serial: usb:1a86:7523     # or the usb:1-1.2 name VDS_PORTS lists
```

Updates come through Software Updates in Mainsail/Fluidd (`ff-vds`).
To remove it: `DISABLE_PLUGIN NAME=ff-vds`.

## Commands

| Command | Does |
|---|---|
| `VDS_STATUS` | Shows both chambers, faults and the firmware version |
| `VDS_REPORT` | Prints everything ff-vds knows, including the raw status line. Paste it into a test report |
| `VDS_PORTS` | Lists USB serial ports an adapter could be on |
| `VDS_DRY CHAMBER=A\|B\|BOTH TEMP=55 MINUTES=480` | Starts drying |
| `VDS_STOP CHAMBER=A\|B\|BOTH` | Stops drying |
| `VDS_AUTO_DEHUMIDIFY CHAMBER=A\|B\|BOTH ENABLE=0\|1` | Turns auto-dehumidification on or off |
| `VDS_VERSION` | Reads the VDS firmware version |
| `VDS_CONFIG` | Reads the settings stored in the VDS (fields A..J) |
| `VDS_SET_CONFIG E=55 F=480` | Changes stored settings. Run `VDS_CONFIG` first |
| `VDS_FACTORY_RESET CONFIRM=1` | Factory reset of the VDS |
| `VDS_DRY_STORED CHAMBER=...` | Experimental: believed to start drying with the VDS's stored settings |
| `VDS_SEND CMD="M15"` | Experimental raw command. `M17` (firmware update mode) is always blocked. `M20` needs `CONFIRM=1` |

## Options

Set them in `mod_data/user.cfg` (Zmod) or `local.cfg` (Kiln OS):

```ini
[ff_vds]
serial: auto              # auto = Creator 5 VDS socket; else /dev/ttyUSB0,
                          # /dev/serial/by-id/..., usb:<vid>:<pid> or usb:<port>
#baud: 115200
#poll_interval: 2         # seconds between status polls
#max_temp: 85
#max_minutes: 2880
#log_traffic: True        # log commands and status changes to klippy.log
#allow_stock_screen: False
#take_over_ifs_port: False # Zmod: stop zmod_ifs so a VDS can use /dev/ttyS4
```

## Status

`printer.ff_vds` in macros and Moonraker:

```text
connected, bootloader, comm_fault, version, error, model, port, raw_status
config {A..J}
chamber_a / chamber_b:
  state ('idle' | 'drying' | 'dehumidifying'), drying, dehumidifying,
  temperature, humidity, remaining_minutes, faults, fault_codes,
  unknown_v0, unknown_v5, unknown_v6, raw
```

`temperature_sensor VDS_A` / `VDS_B` give the chamber temperatures as normal
sensors. Humidity is only in `printer.ff_vds`.

## Testing

On a Creator 5 with HelixScreen and a VDS plugged in:

1. Install and reboot. Run `VDS_STATUS`. Does it say `connected`, and do the
   temperature and humidity match the VDS screen?
2. Run `VDS_VERSION` and `VDS_CONFIG`. Do the presets match the VDS menu?
3. Start a short dry: `VDS_DRY CHAMBER=A TEMP=45 MINUTES=10`. Does chamber A
   start, and does `remaining_minutes` count down? Then `VDS_STOP CHAMBER=A`.
4. Run `VDS_REPORT` once while idle and once while drying. Write down what
   the VDS screen shows at the same time.
5. Open an issue with the reports and the `ff_vds:` lines from `klippy.log`
   (`grep ff_vds /usr/data/logs/printer.log | tail -50`).

Still unknown, and worth a note if you spot it: what status values v0, v5 and
v6 mean (compare `raw` with the VDS screen), and what `M12`, `M15` and
`M18 C1` do (`VDS_SEND CMD="M12 C0"` and so on, one at a time, with the
dryer in view).

### VDS in the AD5X IFS socket

The AD5X's IFS socket is a serial port (`/dev/ttyS4`) at the same 115200 baud
as the Creator 5's VDS socket. If the two sockets are wired the same, a VDS
plugged into the IFS socket (IFS unplugged) may work without any adapter.

> **Do not try this until the sockets are measured.** The IFS socket probably
> carries motor power (24 V) for the IFS. If that pin lands on a VDS data pin,
> it can destroy the dryer's controller. Post readings of the Creator 5 VDS
> socket and the AD5X IFS socket with the "Socket measurements" issue form.
> Only if every pin matches is this as safe as a Creator 5.

When the readings match:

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

## How it works

The VDS speaks a plain-text, G-code-style protocol at 115200 baud: `M14`
polls status, `M10` starts drying, `M11` stops it, and so on. This is the
same design as the AD5X IFS. Details, including what is still a guess, are in
[PROTOCOL.md](PROTOCOL.md).

## Development

```sh
python3 test_ff_vds.py    # Linux/WSL; runs against a fake VDS on a pty
```

No dependencies beyond the Python standard library (Zmod: 3.8, Kiln OS:
3.14). `python/ffvds/transport/` is vendored from
[lanetag-nfc](https://github.com/DIEHARDave/lanetag-nfc); keep the two in
sync. Kiln OS layout: `plugin.json`, `plugin.cfg`, `moonraker.conf`,
`extras/ff_vds.py`, `root/`. Zmod layout: `ff-vds.cfg`, `ff_vds.py`,
`install.sh`, `uninstall.sh`. Both load the same `python/ffvds` package.

## License

GPLv3, see [LICENSE](LICENSE).
