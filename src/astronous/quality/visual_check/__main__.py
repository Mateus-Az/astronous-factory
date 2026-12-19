"""Runs the command line with `python -m astronous.quality.visual_check`."""

from astronous.common.console import prepare_console
from astronous.quality.visual_check.cli import main

prepare_console()
raise SystemExit(main())
