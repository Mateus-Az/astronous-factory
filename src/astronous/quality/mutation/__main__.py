"""Entry point for `python -m astronous.quality.mutation`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.mutation.cli import main

prepare_console()
sys.exit(main())
