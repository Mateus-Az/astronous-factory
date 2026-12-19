"""What every command line of the factory needs on Windows before it reads, prints or starts anything. Nothing elsewhere."""

import io
import os
import sys

IS_WINDOWS = sys.platform == "win32"


def prepare_console() -> None:
    """Use UTF-8, because the code page lacks letters a title or a path may have, and never start a program from here.

    Windows looks for a program in the current folder before `PATH`, and that folder may be a checkout with another `git`.
    """
    if not IS_WINDOWS:
        return
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # noqa: SIM112 - the name Windows documents
    if isinstance(sys.stdin, io.TextIOWrapper):
        # Some programs of Windows write a mark before the text.
        sys.stdin.reconfigure(encoding="utf-8-sig")
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
