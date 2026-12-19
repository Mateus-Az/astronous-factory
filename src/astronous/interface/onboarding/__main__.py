"""Lets `python -m astronous.interface.onboarding` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.interface.onboarding.cli import main

prepare_console()
sys.exit(main())
