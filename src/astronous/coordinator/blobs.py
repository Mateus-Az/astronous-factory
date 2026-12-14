"""Files of evidence, stored under the hash of their content. Two jobs with the same image share one file."""

import hashlib
import os
import re
import tempfile
from collections.abc import Collection
from pathlib import Path
from typing import BinaryIO

from astronous.coordinator.errors import RefusalError, StorageError, invalid, not_found

MAX_BYTES = 64 * 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}")
_CHUNK = 1024 * 1024


class BlobStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def has(self, sha256: str) -> bool:
        return self._path(sha256).exists()

    def save(self, sha256: str, stream: BinaryIO, size: int) -> bool:
        """Store `size` bytes of a stream; True when the content is new. Always reads the stream to the end.

        Raises:
            RefusalError: The content has another hash or is too large.
            StorageError: The disk cannot take it.
        """
        path = self._path(sha256)
        if size > MAX_BYTES:
            raise RefusalError(413, "too_large", f"evidence may have up to {MAX_BYTES} bytes")
        descriptor, temporary = tempfile.mkstemp(dir=self._folder, prefix=".upload-")
        try:
            with os.fdopen(descriptor, "wb") as target:
                found = _copy(stream, target, size)
            if found != sha256:
                raise invalid(f"the content has the hash {found}", "Send the file again")
            is_new = not path.exists()
            Path(temporary).replace(path)
            return is_new
        except OSError as error:
            raise StorageError(f"evidence cannot be stored: {error}") from error
        finally:
            Path(temporary).unlink(missing_ok=True)

    def find(self, sha256: str) -> Path:
        """Return the file of a hash.

        Raises:
            RefusalError: It was never stored, or it was removed with its work.
        """
        path = self._path(sha256)
        if not path.exists():
            raise not_found(f"evidence {sha256}")
        return path

    def remove(self, hashes: Collection[str]) -> None:
        for sha256 in hashes:
            self._path(sha256).unlink(missing_ok=True)

    def _path(self, sha256: str) -> Path:
        if not _HASH.fullmatch(sha256):
            raise invalid(f"{sha256!r:.80} is not a SHA-256 in hexadecimal")
        return self._folder / sha256


def _copy(stream: BinaryIO, target: BinaryIO, size: int) -> str:
    digest = hashlib.sha256()
    while size > 0 and (chunk := stream.read(min(size, _CHUNK))):
        digest.update(chunk)
        target.write(chunk)
        size -= len(chunk)
    target.flush()
    os.fsync(target.fileno())
    return digest.hexdigest()
