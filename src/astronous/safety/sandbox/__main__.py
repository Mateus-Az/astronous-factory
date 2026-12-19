"""Lets `python -m astronous.safety.sandbox` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.safety.sandbox.cli import main

prepare_console()
sys.exit(main())
