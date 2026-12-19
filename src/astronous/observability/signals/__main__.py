"""Entry point for `python -m astronous.observability.signals`."""

import sys

from astronous.common.console import prepare_console
from astronous.observability.signals.cli import main

prepare_console()
sys.exit(main())
