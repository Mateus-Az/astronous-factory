"""Runs the guard command line: `python -m astronous.safety.guard`."""

import sys

from astronous.safety.guard.cli import main

sys.exit(main())
