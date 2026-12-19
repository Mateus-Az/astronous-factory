"""Names people and programs chose, as names of files. On Windows two names that differ only in case are one file, and some
names are no file at all. On other systems a checked name is already a file name, and nothing here changes it."""

import re
import sys
from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath

_ON_WINDOWS = sys.platform == "win32"
_DEVICE = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9]) *(\..*)?", re.IGNORECASE)
_REFUSED = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def file_name(name: str) -> str:
    """Return a file name that no other name gets on this system. `name_of` reads it back."""
    return encoded(name) if _ON_WINDOWS else name


def name_of(file: str) -> str:
    """Return the name that `file_name` turned into this file name."""
    return decoded(file) if _ON_WINDOWS else file


def problem_of(name: str, others: Iterable[str] = ()) -> str:
    """Say why this name cannot be a file beside the others on this system; empty when it can."""
    return windows_problem(name, others) if _ON_WINDOWS else ""


def plain_names(names: Sequence[str]) -> list[str]:
    """Return a file name for each name of a list, as close to it as this system allows and all of them different."""
    return windows_names(names) if _ON_WINDOWS else list(names)


def windows_problem(name: str, others: Iterable[str]) -> str:
    if _DEVICE.fullmatch(name):
        return "is the name of a device on Windows"
    if name.endswith((".", " ")):
        return "ends in a dot or a space, which Windows drops"
    if _REFUSED.search(name):
        return 'has one of < > : " / \\ | ? *, which Windows does not allow'
    twin = next((other for other in others if other != name and other.casefold() == name.casefold()), None)
    return f"differs only in case from {twin}, and Windows keeps one file for both" if twin else ""


def windows_names(names: Sequence[str]) -> list[str]:
    taken: set[str] = set()
    found = []
    for name in names:
        plain = _REFUSED.sub("_", name).rstrip(". ") or "_"
        plain = f"_{plain}" if _DEVICE.fullmatch(plain) else plain
        path, number, chosen = PurePosixPath(plain), 2, plain
        while chosen.casefold() in taken:
            chosen, number = f"{path.stem}-{number}{path.suffix}", number + 1
        taken.add(chosen.casefold())
        found.append(chosen)
    return found


def encoded(name: str) -> str:
    """Write a capital letter as `%` and the small one, and what Windows refuses as `%` and its number."""
    text = "".join(_encoded_character(character) for character in name)
    if text.endswith((".", " ")):
        text = text[:-1] + _number(text[-1])
    return _number(text[0]) + text[1:] if _DEVICE.fullmatch(text) else text


def decoded(file: str) -> str:
    return re.sub(r"%([2-7][0-9a-f]|[a-z])", _decoded_character, file)


def _encoded_character(character: str) -> str:
    if "A" <= character <= "Z":
        return f"%{character.lower()}"
    return _number(character) if character == "%" or _REFUSED.match(character) else character


def _decoded_character(found: re.Match[str]) -> str:
    code = found[1]
    return code.upper() if len(code) == 1 else chr(int(code, 16))


def _number(character: str) -> str:
    return f"%{ord(character):02x}"
