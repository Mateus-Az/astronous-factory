"""Entry point of `python -m astronous.execution.workspaces`."""

import sys

from astronous.execution.workspaces.cli import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
