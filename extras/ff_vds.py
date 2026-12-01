# Klipper extras entry point for ff-vds on Kiln OS ([ff_vds]).
#
# Kiln OS loads a plugin's extras/*.py while the plugin is enabled and puts
# its python/ directory (the ffvds package) on sys.path. Zmod loads the
# ff_vds.py at the top of the repository instead.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import sys


def load_config(config):
    # Klipper keeps imported modules across RESTART. Drop the package each
    # time so a plugin update takes effect on the next RESTART.
    for name in list(sys.modules):
        if name == "ffvds" or name.startswith("ffvds."):
            del sys.modules[name]
    from ffvds import vds
    return vds.load_config(config, "kiln")
