"""Runs a module of this installation: `python -P launcher.py <module> [args...]`.

For systems without a program like `env`, which puts a variable in front of a command.
"""

import runpy
import sys
from pathlib import Path


def main() -> None:
    module = sys.argv[1]
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    sys.argv = sys.argv[1:]
    runpy.run_module(module, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
