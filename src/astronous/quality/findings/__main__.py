"""Run the findings command line: `python -m astronous.quality.findings`."""

import sys

from astronous.quality.findings.cli import main

sys.exit(main())
