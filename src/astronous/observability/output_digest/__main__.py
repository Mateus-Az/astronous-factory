"""Entry point for `python -m astronous.observability.output_digest`."""

import sys

from astronous.common.console import prepare_console
from astronous.observability.output_digest.cli import main

prepare_console()
sys.exit(main())
