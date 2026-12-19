"""Run the findings command line: `python -m astronous.quality.findings`."""

import sys

from astronous.common.console import prepare_console
from astronous.quality.findings.cli import main

prepare_console()
sys.exit(main())
