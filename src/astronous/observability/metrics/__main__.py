"""`python -m astronous.observability.metrics`."""

import sys

from astronous.common.console import prepare_console
from astronous.observability.metrics.cli import main

prepare_console()
sys.exit(main())
