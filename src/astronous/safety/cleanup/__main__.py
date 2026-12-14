"""Lets `python -m astronous.safety.cleanup` run the command line."""

import sys

from astronous.safety.cleanup.cli import main

sys.exit(main())
