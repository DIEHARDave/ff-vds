#!/bin/sh
# Run by Zmod after Moonraker's update manager pulls a new version. Zmod
# matches the update entry to this folder by name: [update_manager ff-vds].
# install.sh is idempotent: it keeps the Klipper module links and links the
# HelixScreen part (VDS Dryer) again, which also adds it on printers that
# installed ff-vds before it existed. (Kiln OS doesn't run it: the plugin
# links the screen part itself at each Klipper start.)
[ -d /usr/data/zmod ] || exit 0
cd "$(dirname "$0")" && ./install.sh
