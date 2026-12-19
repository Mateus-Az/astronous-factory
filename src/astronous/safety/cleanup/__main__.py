"""Lets `python -m astronous.safety.cleanup` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.safety.cleanup.cli import main

prepare_console()
sys.exit(main())
