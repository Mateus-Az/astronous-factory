"""Runs the machine router with `python3 -m astronous.routing.machines`."""

import sys

from astronous.common.console import prepare_console
from astronous.routing.machines.command import main

prepare_console()
sys.exit(main())
