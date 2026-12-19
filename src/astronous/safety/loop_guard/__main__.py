"""Lets `python -m astronous.safety.loop_guard` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.safety.loop_guard.cli import main

prepare_console()
sys.exit(main())
