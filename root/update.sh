#!/bin/sh
# ff-vds on Kiln OS: Kiln runs this (root's copy) after an update that
# changed root/. Restart the watcher with the new hook.
/bin/sh ./ff-vds-hook.sh stop
exec /bin/sh ./install.sh
