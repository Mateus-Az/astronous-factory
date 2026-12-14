"""Says whether a file that must stay private is open to other users. It changes nothing."""

import sys
from pathlib import Path

if sys.platform == "win32":

    def is_open_to_others(path: Path) -> bool:
        """Return False: on Windows the mode bits say nothing about who can read a file.

        LIMIT: a secret that other accounts can read is not noticed; read the access list of the file instead.

        Raises:
            OSError: The file cannot be looked at.
        """
        path.stat()
        return False

else:

    def is_open_to_others(path: Path) -> bool:
        """Return whether the mode bits let the group or everyone use the file.

        Raises:
            OSError: The file cannot be looked at.
        """
        return bool(path.stat().st_mode & 0o077)
