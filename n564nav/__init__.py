# SPDX-License-Identifier: GPL-3.0-or-later
__version__ = "0.3.1"

import warnings as _w

# Debian's pygame is built without NEON detection; the warning is harmless.
_w.filterwarnings("ignore", message="Your system is neon capable")
