"""Runs the command line: `python3 -m astronous.engine.state`."""

import sys

from astronous.common.console import prepare_console
from astronous.engine.state.cli import main

prepare_console()
sys.exit(main())
