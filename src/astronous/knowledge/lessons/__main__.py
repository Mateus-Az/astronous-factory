"""Runs the command line: `python -m astronous.knowledge.lessons`."""

import sys

from astronous.common.console import prepare_console
from astronous.knowledge.lessons.cli import main

prepare_console()
sys.exit(main())
