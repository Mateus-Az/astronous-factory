"""Starts a program with limits on each process. It runs as a script, before any isolation, and imports no project code.

launcher.py '{"nofile": 4096, "fsize": 1048576, "core": 0}' program [argument ...]
"""

import json
import os
import sys

if sys.platform != "win32":
    import resource


def main(arguments: list[str]) -> None:
    if sys.platform != "win32":
        for name, value in json.loads(arguments[0]).items():
            kind = getattr(resource, f"RLIMIT_{name.upper()}")
            hard = resource.getrlimit(kind)[1]
            limit = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(kind, (limit, limit))
    try:
        os.execvp(arguments[1], arguments[1:])
    except OSError as error:
        sys.exit(f"sandbox: cannot start {arguments[1]}: {error.strerror}")


if __name__ == "__main__":
    main(sys.argv[1:])
