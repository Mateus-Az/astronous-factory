"""Entry point for `python3 -m astronous.planning.decomposer`."""

import sys

from astronous.common.console import prepare_console
from astronous.planning.decomposer.cli import main

prepare_console()
sys.exit(main())
