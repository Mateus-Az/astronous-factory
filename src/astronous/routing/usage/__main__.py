"""Run the usage command line with `python -m astronous.routing.usage`."""

import sys

from astronous.common.console import prepare_console
from astronous.routing.usage.cli import main

prepare_console()
sys.exit(main())
