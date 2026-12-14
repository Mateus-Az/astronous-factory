"""Lets `python3 -m astronous.cli` do the same as the installed command."""

import sys

from astronous.cli.main import main

sys.exit(main())
