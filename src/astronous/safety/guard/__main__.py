"""Runs the guard command line: `python -m astronous.safety.guard`."""

import sys

from astronous.common.console import prepare_console
from astronous.safety.guard.cli import main

prepare_console()
sys.exit(main())
