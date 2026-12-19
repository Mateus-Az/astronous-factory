"""Allows `python3 -m astronous.planning.context_pack`."""

from astronous.common.console import prepare_console
from astronous.planning.context_pack.cli import main

prepare_console()
raise SystemExit(main())
