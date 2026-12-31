# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PlateShift window. It lives in the plateshift.ui package, a module for each
part; every name is here too, as it was when this was one file."""

from __future__ import annotations

from .ui import app as _app
from .ui import calibrate as _calibrate
from .ui.app import App, main  # noqa: F401  (named here for readers and type checkers)
from .ui import colours as _colours
from .ui import common as _common
from .ui import options as _options
from .ui import pictures as _pictures
from .ui import printer as _printer
from .ui import texts as _texts

# a module's own particulars stay its own; everything else, __version__ included, is shared
_OWN = {"__name__", "__doc__", "__file__", "__spec__", "__loader__", "__package__", "__cached__",
        "__builtins__", "__annotations__", "__path__"}
for _module in (_common, _colours, _options, _printer, _calibrate, _pictures, _texts, _app):
    globals().update({k: v for k, v in vars(_module).items() if k not in _OWN})
del _module

if __name__ == "__main__":
    import sys
    sys.exit(main())
