# SPDX-License-Identifier: AGPL-3.0-or-later
import multiprocessing
import sys

# first of all: in a worker process the app started (to build a colour print on several
# cores), this runs the job it was given and stops, instead of opening another window
multiprocessing.freeze_support()

from plateshift.__main__ import main  # noqa: E402

sys.exit(main())
