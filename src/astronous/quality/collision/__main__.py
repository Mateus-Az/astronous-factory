"""Entry point of `python -m astronous.quality.collision`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.collision.cli import main

prepare_console()
sys.exit(main())
