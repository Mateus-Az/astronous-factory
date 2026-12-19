"""Lets `python -m astronous.delivery.host` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.delivery.host.cli import main

prepare_console()
sys.exit(main())
