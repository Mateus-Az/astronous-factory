"""Allows `python -m astronous.quality.precheck`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.precheck.cli import main

prepare_console()
sys.exit(main())
