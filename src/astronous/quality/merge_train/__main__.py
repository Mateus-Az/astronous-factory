"""Runs the command line: `python -m astronous.quality.merge_train`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.merge_train.cli import main

prepare_console()
sys.exit(main())
