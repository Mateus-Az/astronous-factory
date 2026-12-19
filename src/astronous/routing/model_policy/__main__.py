"""Lets `python -m astronous.routing.model_policy` run the command line."""

import sys

from astronous.common.console import prepare_console
from astronous.routing.model_policy.cli import main

prepare_console()
sys.exit(main())
