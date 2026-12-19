"""`python -m astronous.safety.secrets_gate`."""

import sys

from astronous.common.console import prepare_console
from astronous.safety.secrets_gate.cli import main

prepare_console()
sys.exit(main())
