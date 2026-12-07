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

for d in /opt/config /usr/data/config; do
    if [ -d "$d/mod_data" ]; then
        sh "$PLUGIN_DIR/helixscreen/link.sh" --remove "$d" || true
        break
    fi
done
