#!/bin/bash
# ff-vds installer for any Klipper printer with Moonraker (Voron, Sovol,
# RatRig, a Pi next to the printer, ...). Zmod and Kiln OS have their own
# install paths; see README.md.
#
#   cd ~ && git clone https://github.com/DIEHARDave/ff-vds.git
#   ~/ff-vds/klipper/install.sh
#
# Run it as the user Klipper runs as (not root); sudo is used for the group
# change and the service restarts. Running it again is safe.
#
# Environment: PRINTER_DATA (default ~/printer_data), KLIPPER_DIR (default
# ~/klipper).

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIR="${KLIPPER_DIR:-${HOME}/klipper}"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
INCLUDE="[include ff-vds.cfg]"
SAVE_MARK="#*# <---------------------- SAVE_CONFIG ---------------------->"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNOTE:\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root (sudo is used where needed)"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR} (set KLIPPER_DIR)"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found (set PRINTER_DATA)"
[ -f "$MOONRAKER_CONF" ] || die "$MOONRAKER_CONF not found (set PRINTER_DATA)"
PY="${HOME}/klippy-env/bin/python"
[ -x "$PY" ] || PY=python3
"$PY" -c 'import sys; sys.exit(sys.version_info[0] < 3)' 2> /dev/null ||
    die "Klipper runs on Python 2 here; ff-vds needs a Python 3 Klipper"

msg "Linking the Klipper module"
ln -sfn "${REPO_DIR}/klipper/ff_vds.py" "${KLIPPER_DIR}/klippy/extras/ff_vds.py"
exclude="${KLIPPER_DIR}/.git/info/exclude"
if [ -d "$(dirname "$exclude")" ] && ! grep -qx "klippy/extras/ff_vds.py" "$exclude" 2> /dev/null; then
    # Keeps Moonraker from calling Klipper's checkout dirty.
    echo "klippy/extras/ff_vds.py" >> "$exclude"
fi

msg "Including ff-vds.cfg in printer.cfg"
ln -sfn "${REPO_DIR}/ff-vds.cfg" "${CONFIG_DIR}/ff-vds.cfg"
if ! grep -qF "$INCLUDE" "$PRINTER_CFG"; then
    cp "$PRINTER_CFG" "${PRINTER_CFG}.ff-vds.bak"
    # Above SAVE_CONFIG's block, which must stay last.
    awk -v inc="$INCLUDE" -v mark="$SAVE_MARK" '
        !done && index($0, mark) == 1 { print inc; print ""; done = 1 }
        { print }
        END { if (!done) { print ""; print inc } }' "${PRINTER_CFG}.ff-vds.bak" > "$PRINTER_CFG"
fi

msg "Giving Klipper access to USB serial adapters"
# With the kernel's drivers an adapter is /dev/ttyUSB* or /dev/ttyACM*,
# group dialout.
if getent group dialout > /dev/null && ! id -nG | tr ' ' '\n' | grep -qx dialout; then
    sudo usermod -aG dialout "$USER"
    NEW_GROUP=1
fi

msg "Adding the Moonraker update manager entry"
if [ ! -f "${CONFIG_DIR}/ff-vds.conf" ]; then
    sed "s#@REPO_DIR@#${REPO_DIR}#" "${REPO_DIR}/klipper/ff-vds.conf" > "${CONFIG_DIR}/ff-vds.conf"
fi
if ! grep -q '^\[include ff-vds\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.ff-vds.bak"
    printf '\n[include ff-vds.conf]\n' >> "$MOONRAKER_CONF"
fi

msg "Linking the HelixScreen part (only where HelixScreen is installed)"
sh "${REPO_DIR}/helixscreen/link.sh" "$CONFIG_DIR" \
    || echo "The HelixScreen part was not linked; the printer part is installed."

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "A print is $state; ff-vds starts at Klipper's next restart." ;;
    *) sudo systemctl restart klipper ;;
esac

msg "Done. Next:"
echo "    1. Plug in the adapter and run VDS_PORTS in the console."
echo "    2. Add to printer.cfg (below the include), then RESTART:"
echo "         [ff_vds]"
echo "         serial: /dev/serial/by-id/usb-..."
if [ -n "${NEW_GROUP:-}" ]; then
    warn "Klipper's user was added to group dialout; reboot once before it can open the adapter."
fi
