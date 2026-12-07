#!/bin/sh
# ff-vds on Kiln OS: undo install.sh. Kiln runs it (root's copy) at
# DISABLE_PLUGIN / REMOVE_PLUGIN, then deletes root's copy and the boot
# script. Adapter nodes go back to root-only at their next replug or reboot.
/bin/sh ./ff-vds-hook.sh stop
echo "ff-vds: USB watcher stopped"
/bin/sh ./helixscreen.sh --remove || true
exit 0
