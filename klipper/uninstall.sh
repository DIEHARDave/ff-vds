#!/bin/bash
# Removes what klipper/install.sh added. The clone itself stays; delete it
# afterwards if you like. Run as the user Klipper runs as.

set -e

PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIR="${KLIPPER_DIR:-${HOME}/klipper}"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }

[ "$(id -u)" -ne 0 ] || { echo "run as the user Klipper runs as, not root" >&2; exit 1; }

msg "Removing the Klipper module and config include"
rm -f "${KLIPPER_DIR}/klippy/extras/ff_vds.py"
if [ -f "$PRINTER_CFG" ] && grep -qx '\[include ff-vds\.cfg\]' "$PRINTER_CFG"; then
    cp "$PRINTER_CFG" "${PRINTER_CFG}.ff-vds-uninstall.bak"
    grep -vx '\[include ff-vds\.cfg\]' "${PRINTER_CFG}.ff-vds-uninstall.bak" > "$PRINTER_CFG"
fi
# A symlink into the clone; your own [ff_vds] settings elsewhere stay.
[ -L "${CONFIG_DIR}/ff-vds.cfg" ] && rm -f "${CONFIG_DIR}/ff-vds.cfg"

msg "Removing the Moonraker update manager entry"
if [ -f "$MOONRAKER_CONF" ] && grep -qx '\[include ff-vds\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.ff-vds-uninstall.bak"
    grep -vx '\[include ff-vds\.conf\]' "${MOONRAKER_CONF}.ff-vds-uninstall.bak" > "$MOONRAKER_CONF"
fi
rm -f "${CONFIG_DIR}/ff-vds.conf"

msg "Removing the HelixScreen part"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
sh "${REPO_DIR}/helixscreen/link.sh" --remove "$CONFIG_DIR" || true

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
sudo systemctl restart klipper
msg "Done. Remove the [ff_vds] section you added to printer.cfg (else Klipper"
echo "    stops with 'Section ff_vds is not a valid config section')."
