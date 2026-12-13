"""A fingerprint of the checked tree, so a verdict can be proved stale before anyone relies on it.

Why: a verdict for one branch does not hold after another branch is merged on top of it.
"""

import hashlib
from collections.abc import Iterable
from pathlib import Path

from astronous.quality.precheck.text import file_sha256, is_linked


def compute_stamp(root: Path, head: str, merge_base: str, paths: Iterable[str]) -> str:
    """Hash the commit, the merge base and the content of every changed or uncommitted file."""
    digest = hashlib.sha256(f"{head}\n{merge_base}\n".encode())
    for path in sorted(set(paths)):
        digest.update(f"{path}\0{_content_of(root, path)}\n".encode(errors="surrogateescape"))
    return digest.hexdigest()


def _content_of(root: Path, path: str) -> str:
    file = root / path
    if file.is_symlink():
        return f"link to {file.readlink()}"
    return "absent" if is_linked(root, path) else file_sha256(file) or "absent"
