"""`python -m astronous.knowledge.messaging`."""

import sys

from astronous.common.console import prepare_console
from astronous.knowledge.messaging.cli import main

prepare_console()
sys.exit(main())
