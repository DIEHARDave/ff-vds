# Klipper extras entry point for ff-vds on Zmod ([ff_vds]).
#
# install.sh links this file into Klipper's klippy/extras directory. The
# code lives in the plugin's repository (the ffvds package under python/),
# found through this file's real path. Kiln OS loads extras/ff_vds.py
# instead.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os
import sys

_PACKAGE_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)),
                            "python")
if _PACKAGE_DIR not in sys.path:
    sys.path.insert(0, _PACKAGE_DIR)


def load_config(config):
    # Klipper keeps imported modules across RESTART. Drop the package so a
    # plugin update takes effect without a reboot where Klipper restarts.
    for name in list(sys.modules):
        if name == "ffvds" or name.startswith("ffvds."):
            del sys.modules[name]
    from ffvds import vds
    return vds.load_config(config, "zmod")
