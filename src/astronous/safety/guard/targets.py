"""Finds the files that a command names to be written or removed. It reads the arguments only; it judges nothing."""

from __future__ import annotations

import posixpath
from collections.abc import Sequence

from astronous.safety.guard import windows
from astronous.safety.guard.options import Arguments, OptionSyntax, split_arguments

_REMOVERS = {
    "rm": OptionSyntax(),
    "rmdir": OptionSyntax(),
    "unlink": OptionSyntax(),
    "trash": OptionSyntax(),
    "trash-put": OptionSyntax(),
    "shred": OptionSyntax("ns"),
}
_COPIERS = {
    "cp": OptionSyntax("tS", valued_long=frozenset({"--target-directory", "--suffix"})),
    "mv": OptionSyntax("tS", valued_long=frozenset({"--target-directory", "--suffix"})),
    "ln": OptionSyntax("tS", valued_long=frozenset({"--target-directory", "--suffix"})),
    "install": OptionSyntax(
        "tSmog", valued_long=frozenset({"--target-directory", "--suffix", "--mode", "--owner", "--group"})
    ),
}
_IN_PLACE_EDITORS = {
    "sed": OptionSyntax("efl", attached="i", valued_long=frozenset({"--expression", "--file"})),
    "perl": OptionSyntax("eE", attached="iIMmlF0"),
}
_WRITERS = {
    "tee": OptionSyntax(),
    "touch": OptionSyntax("drt", valued_long=frozenset({"--date", "--reference"})),
    "truncate": OptionSyntax("sr", valued_long=frozenset({"--size", "--reference"})),
}
_DOWNLOADERS = {
    "curl": (
        OptionSyntax("AbcCdDeEFhHKmoPQrtTuUwxXyYz", valued_long=frozenset({"--output"})),
        ("-o", "--output"),
    ),
    "wget": (
        OptionSyntax("aABDeiIloOPQRtTUwX", valued_long=frozenset({"--output-document"})),
        ("-O", "--output-document"),
    ),
}
_FOLDER_ENDINGS = ("/", "/.", "/..")


def is_remover(name: str) -> bool:
    return name in _REMOVERS or name in ("remove-item", "ri", "rd", "del", "erase")


def removed_paths(name: str, args: Sequence[str]) -> list[str]:
    """Return what the command takes away from its place; `mv` removes its sources."""
    win_targets = windows.removed_paths(name, args)
    if win_targets is not None:
        return win_targets
    if name in _REMOVERS:
        return list(split_arguments(args, _REMOVERS[name]).operands)
    if name == "mv":
        return _sources_and_destinations(split_arguments(args, _COPIERS[name]))[0]
    return []


def written_paths(name: str, args: Sequence[str]) -> list[str]:
    """Return the files the command creates or changes.

    LIMIT: a copy onto a folder is recognized by its spelling (`.`, a final `/`, several sources, `-t`); a plain name is
    taken as the file itself, because whether it is a folder is not in the text.
    """
    win_targets = windows.written_paths(name, args)
    if win_targets:
        return win_targets
    if name == "dd":
        return [arg.removeprefix("of=") for arg in args if arg.startswith("of=")]
    if name in _WRITERS:
        return list(split_arguments(args, _WRITERS[name]).operands)
    if name in _COPIERS:
        arguments = split_arguments(args, _COPIERS[name])
        creates_folders = name == "install" and arguments.has("-d", "--directory")
        return list(arguments.operands) if creates_folders else _sources_and_destinations(arguments)[1]
    if name in _DOWNLOADERS:
        syntax, output_options = _DOWNLOADERS[name]
        return [path for path in split_arguments(args, syntax).values(*output_options) if path != "-"]
    if name in _IN_PLACE_EDITORS:
        return _edited_in_place(split_arguments(args, _IN_PLACE_EDITORS[name]))
    return []


def _sources_and_destinations(arguments: Arguments) -> tuple[list[str], list[str]]:
    folders = arguments.values("-t", "--target-directory")
    sources = list(arguments.operands)
    if not folders:
        if len(sources) < 2:
            return [], []
        destination = sources.pop()
        is_folder = len(sources) > 1 or destination in (".", "..") or destination.endswith(_FOLDER_ENDINGS)
        if not is_folder:
            return sources, [destination]
        folders = [destination]
    names = [posixpath.basename(source.rstrip("/")) for source in sources]
    return sources, [posixpath.join(folder, name) for folder in folders for name in names]


def _edited_in_place(arguments: Arguments) -> list[str]:
    if not arguments.has("-i", "--in-place"):
        return []
    files = [operand for operand in arguments.operands if operand]
    has_program_option = arguments.has("-e", "-E", "-f", "--expression", "--file")
    return files if has_program_option else files[1:]
