"""Runs the command line: `python -m astronous.knowledge.rulebook`."""

import sys

from astronous.common.console import prepare_console
from astronous.knowledge.rulebook.cli import main

prepare_console()
sys.exit(main())
