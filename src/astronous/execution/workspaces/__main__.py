"""Entry point of `python -m astronous.execution.workspaces`."""

import sys

from astronous.common.console import prepare_console
from astronous.execution.workspaces.cli import main

if __name__ == "__main__":
    prepare_console()
    sys.exit(main(sys.argv[1:]))
