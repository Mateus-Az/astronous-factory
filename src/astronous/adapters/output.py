"""Reads the lines a running process adds to a file, so that watching costs what changed and not the whole file."""

from pathlib import Path

_READ_BYTES = 1 << 20


class OutputReader:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._offset = 0

    def new_lines(self) -> list[str]:
        """Return the complete lines written since the last call."""
        lines: list[str] = []
        with self._path.open("rb") as stream:
            while True:
                stream.seek(self._offset)
                chunk = stream.read(_READ_BYTES)
                complete = chunk[: chunk.rfind(b"\n") + 1]
                if not complete and len(chunk) < _READ_BYTES:
                    return lines
                # LIMIT: a line above 1 MB is skipped; raise _READ_BYTES if a provider sends larger events.
                self._offset += len(complete or chunk)
                lines += complete.decode("utf-8", "replace").split("\n")[:-1]

    def last_lines(self) -> list[str]:
        """Return what is left once the writer ended, with a last line that has no line break."""
        lines = self.new_lines()
        with self._path.open("rb") as stream:
            stream.seek(self._offset)
            rest = stream.read(_READ_BYTES)
        self._offset += len(rest)
        return [*lines, rest.decode("utf-8", "replace")] if rest else lines
