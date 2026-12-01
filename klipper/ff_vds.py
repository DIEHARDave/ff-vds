# Klipper extras entry point for ff-vds ([ff_vds]) on any Klipper printer
# with Moonraker (Voron, Sovol, RatRig, a Pi next to the printer, ...): the
# "klipper" platform.
#
# klipper/install.sh links this file into Klipper's klippy/extras
# directory. The code lives in the repository (the ffvds package under
# python/), found through this file's real path. Zmod loads the top-level
# ff_vds.py, Kiln OS extras/ff_vds.py.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os
import sys

_PACKAGE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "python")
if _PACKAGE_DIR not in sys.path:
    sys.path.insert(0, _PACKAGE_DIR)


def load_config(config):
    # Klipper keeps imported modules across RESTART. Drop the package each
    # time so a plugin update takes effect on the next RESTART. (Changes to
    # this file itself need a Klipper service restart.)
    for name in list(sys.modules):
        if name == "ffvds" or name.startswith("ffvds."):
            del sys.modules[name]
    from ffvds import vds
    return vds.load_config(config, "klipper")
