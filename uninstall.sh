#!/bin/sh
[ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh

set -eu

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
MODULE=ff_vds.py

for EXTRAS_DIR in \
    /usr/prog/klipper/klippy/extras \
    /usr/data/zmod/klipper/klippy/extras \
    ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
do
    target="$EXTRAS_DIR/$MODULE"
    if [ -L "$target" ]; then
        current=$(readlink "$target")
        resolved=$(readlink -f "$target" || true)
        if [ "$current" = "$PLUGIN_DIR/$MODULE" ] || [ "$resolved" = "$PLUGIN_DIR/$MODULE" ]; then
            rm "$target"
        fi
    fi
done

echo "ff-vds Klipper module links removed"

# The VDS Dryer screen plugin link of v0.2.3 and older (HelixScreen now
# shows the VDS itself)
for d in /opt/config /usr/data/config; do
    t="$d/helixscreen/plugins/ff-vds"
    if [ -L "$t" ]; then
        case "$(readlink "$t")" in */helixscreen/ff-vds) rm "$t" ;; esac
    fi
done
