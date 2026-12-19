"""Run the roles command line: `python -m astronous.quality.roles`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.roles.command import main

prepare_console()
sys.exit(main())
