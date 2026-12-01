#!/bin/sh
#####################################################################
# ff-vds root hook: USB access for ff-vds on Kiln OS (AD5X)
#
# Klipper runs as user klipper, and Kiln's /dev/bus/usb nodes are
# root-only. Kiln's stock 5.10 kernel also has no USB serial drivers, so
# ff-vds drives the VDS's USB-serial adapter through those nodes itself
# (usbfs).
#
# Kiln OS plugin API 1.6 runs it as root from root's copy of the plugin's
# root/ folder (/data/ad5x/plugins-root/ff-vds):
#   ff-vds-hook.sh start   boot script S51ff_vds (and install.sh)
#   ff-vds-hook.sh stop
#   ff-vds-hook.sh watch   the watcher
# The watcher gives group klipper read/write on the nodes of USB-serial
# chips (WCH CH340/CH341, Silicon Labs CP210x, CDC-ACM devices) whenever
# USB devices come or go. Nothing else is touched. Adapted from
# lanetag-nfc's ff-nfc-hook.sh; both can run side by side.
#####################################################################

VDS_HOOK=/data/ad5x/plugins-root/ff-vds/ff-vds-hook.sh
VDS_WATCH_PID=/run/ff-vds-usb.pid

# WCH (CH340/CH341), Silicon Labs (CP210x)
VDS_VIDS="1a86 4348 10c4"

# vds_adapter DIR: true when the USB device at sysfs DIR may be an adapter
vds_adapter() {
	vds_vid=$(cat "$1/idVendor" 2>/dev/null)
	for v in $VDS_VIDS; do
		[ "$vds_vid" = "$v" ] && return 0
	done
	# CDC data interface (CDC-ACM adapters, CH9102)
	for c in "$1"/*:*/bInterfaceClass; do
		[ "$(cat "$c" 2>/dev/null)" = 0a ] && return 0
	done
	return 1
}

vds_grant() {
	for d in /sys/bus/usb/devices/*; do
		[ -f "$d/busnum" ] && [ -f "$d/devnum" ] || continue
		vds_adapter "$d" || continue
		node=$(printf '/dev/bus/usb/%03d/%03d' "$(cat $d/busnum)" "$(cat $d/devnum)")
		[ -c "$node" ] || continue
		chgrp klipper "$node" && chmod 660 "$node"
	done
}

vds_watch() {
	last=
	while :; do
		now=$(ls /sys/bus/usb/devices 2>/dev/null | tr '\n' ' ')
		if [ "$now" != "$last" ]; then
			# mdev creates the node a moment after sysfs shows the device
			sleep 1
			vds_grant
			last=$now
		fi
		sleep 2
	done
}

vds_running() {
	[ -f $VDS_WATCH_PID ] && kill -0 "$(cat $VDS_WATCH_PID)" 2>/dev/null
}

case "$1" in
watch)
	vds_watch
	;;
start)
	vds_running ||
		start-stop-daemon -S -b -m -p $VDS_WATCH_PID -x /bin/sh -- $VDS_HOOK watch
	;;
stop)
	start-stop-daemon -K -q -p $VDS_WATCH_PID 2>/dev/null
	rm -f $VDS_WATCH_PID
	;;
*)
	echo "usage: $0 start|stop|watch"
	exit 1
	;;
esac
exit 0
