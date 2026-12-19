"""Entry point for `python -m astronous.quality.evaluation`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.evaluation.cli import main

prepare_console()
sys.exit(main())
