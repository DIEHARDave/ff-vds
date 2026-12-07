#!/bin/sh
# Zmod's environment provides KLIPPER_DIR for the Klipper build that is running.
[ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh

set -eu

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
MODULE=ff_vds.py
SOURCE="$PLUGIN_DIR/$MODULE"

# Zmod can have both the native Klipper and Zmod's Klipper 13 installed, so
# link into every extras directory rather than guessing which one is running.
linked=0
for EXTRAS_DIR in \
    /usr/prog/klipper/klippy/extras \
    /usr/data/zmod/klipper/klippy/extras \
    ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
do
    [ -d "$EXTRAS_DIR" ] || continue
    TARGET="$EXTRAS_DIR/$MODULE"

    # A dangling link (e.g. to a path that only exists inside Moonraker's
    # chroot) cannot be a working module, so it is safe to replace.
    if [ -L "$TARGET" ] && [ ! -e "$TARGET" ]; then
        rm "$TARGET"
    fi

    if [ -L "$TARGET" ]; then
        current=$(readlink "$TARGET")
        if [ "$(readlink -f "$TARGET")" != "$SOURCE" ]; then
            echo "Refusing to replace another symlink: $TARGET -> $current" >&2
            exit 1
        fi
    elif [ -e "$TARGET" ]; then
        echo "Refusing to replace an existing Klipper module: $TARGET" >&2
        exit 1
    else
        ln -s "$SOURCE" "$TARGET"
    fi
    linked=$((linked + 1))
    echo "ff-vds linked in $EXTRAS_DIR"
done

if [ "$linked" -eq 0 ]; then
    echo "Could not find a supported Zmod Klipper extras directory" >&2
    exit 1
fi

# The HelixScreen part (VDS Dryer), where HelixScreen is installed
for d in /opt/config /usr/data/config; do
    if [ -d "$d/mod_data" ]; then
        sh "$PLUGIN_DIR/helixscreen/link.sh" "$d" \
            || echo "ff-vds: the HelixScreen part was not linked (the printer part is installed)" >&2
        break
    fi
done

echo "ff-vds installed. Reboot the printer to load it."
