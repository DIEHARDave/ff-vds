#!/bin/sh
# ff-vds on Kiln OS: root's part, plugin API 1.6. Kiln runs it as root from
# /data/ad5x/plugins-root/ff-vds (root's copy of root/) at
#   ENABLE_PLUGIN NAME=ff-vds ROOT=1
# and, as update.sh, after each update that changes root/. (Zmod uses the
# install.sh at the top of the repository instead.)
# Puts the boot script S51ff_vds in place and runs it: the USB watcher that
# lets Klipper open the VDS's USB-serial adapter.
set -e
ROOTDIR=/data/ad5x/plugins-root
mkdir -p $ROOTDIR/init.d
cp S51ff_vds $ROOTDIR/init.d/S51ff_vds.new
chmod 755 $ROOTDIR/init.d/S51ff_vds.new
mv $ROOTDIR/init.d/S51ff_vds.new $ROOTDIR/init.d/S51ff_vds
$ROOTDIR/init.d/S51ff_vds start
echo "ff-vds: USB watcher started; plug the adapter in (or replug it) and run VDS_PORTS"
# The VDS Dryer screen plugin, where HelixScreen is installed
/bin/sh ./helixscreen.sh \
    || echo "ff-vds: the HelixScreen part was not linked (the printer part is installed)" >&2
