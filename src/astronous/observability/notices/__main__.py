"""Entry point for `python -m astronous.observability.notices`."""

import sys

from astronous.common.console import prepare_console
from astronous.observability.notices.cli import main

prepare_console()
sys.exit(main())
