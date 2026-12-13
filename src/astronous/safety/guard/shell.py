"""Splits one shell line into simple commands, statically.

It understands quotes, escapes, separators, redirects, here-documents, `$VAR`, `~` and nested substitutions. It never runs
anything and never expands what only the shell could know: such text becomes `UNKNOWN`. It does not model functions, aliases
or loops.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

UNKNOWN = "\0"
"""Marks text that depends on something only the shell knows at run time."""

_NAME = re.compile(r"[A-Za-z_]\w*")
_HEREDOC_DELIMITER = re.compile(r"-?\s*([\"']?)([\w.-]+)\1")
_SPECIAL_PARAMETERS = "$?!@*#-0123456789"
_SEPARATORS = ";&|\n()"
_AFTER_TILDE = "/ \t\n;&|)"
_ALWAYS_UNKNOWN = ("_", "OLDPWD")


@dataclass(frozen=True)
class SimpleCommand:
    words: tuple[str, ...]
    redirects: tuple[tuple[str, str], ...]
    """Pairs of (operator, target); the operator is `>`, `<` or `<<<`."""


@dataclass(frozen=True)
class Parsed:
    commands: tuple[SimpleCommand, ...]
    substitutions: tuple[str, ...]
    """Source text found inside `$(...)`, backticks and `<(...)`; each is itself a command line."""


def parse(text: str, environment: Mapping[str, str]) -> Parsed:
    """Split `text` into simple commands, expanding `$VAR` and `~` from `environment` only."""
    scanner = _Scanner(text, environment)
    scanner.scan()
    return Parsed(tuple(scanner.commands), tuple(scanner.substitutions))


class _Scanner:
    def __init__(self, text: str, environment: Mapping[str, str]) -> None:
        self.text = text
        self.environment = environment
        self.pos = 0
        self.commands: list[SimpleCommand] = []
        self.substitutions: list[str] = []
        self._parts: list[str] = []
        self._in_word = False
        self._pending_redirect: str | None = None
        self._heredocs: list[str] = []
        self._words: list[str] = []
        self._redirects: list[tuple[str, str]] = []
        self._expanding = {
            "'": self._single_quoted,
            '"': self._double_quoted,
            "\\": self._escape,
            "$": self._dollar,
            "`": self._backtick,
        }

    def scan(self) -> None:
        while self.pos < len(self.text):
            self._step()
        self._end_command()

    def _step(self) -> None:
        char = self.text[self.pos]
        handler = self._expanding.get(char)
        if handler:
            handler()
        elif char == "~" and self._tilde_starts_word():
            self._add(self.environment.get("HOME", UNKNOWN))
            self.pos += 1
        elif char == "#" and not self._in_word:
            end = self.text.find("\n", self.pos)
            self.pos = len(self.text) if end < 0 else end
        elif char in " \t":
            self._end_word()
            self.pos += 1
        elif char in _SEPARATORS:
            self._separator(char)
        elif char in "<>":
            self._redirect(char)
        else:
            self._add(char)
            self.pos += 1

    def _add(self, piece: str) -> None:
        self._parts.append(piece)
        self._in_word = True

    def _end_word(self) -> None:
        if self._in_word:
            word = "".join(self._parts)
            if self._pending_redirect:
                self._redirects.append((self._pending_redirect, word))
                self._pending_redirect = None
            else:
                self._words.append(word)
        self._parts, self._in_word = [], False

    def _end_command(self) -> None:
        self._end_word()
        if self._words or self._redirects:
            self.commands.append(SimpleCommand(tuple(self._words), tuple(self._redirects)))
        self._words, self._redirects, self._pending_redirect = [], [], None

    def _separator(self, char: str) -> None:
        self._end_command()
        if char == "\n" and self._heredocs:
            self._skip_heredoc_bodies()
        self.pos += 1

    def _tilde_starts_word(self) -> bool:
        following = self.text[self.pos + 1 : self.pos + 2]
        return not self._in_word and (following == "" or following in _AFTER_TILDE)

    def _single_quoted(self) -> None:
        end = self.text.find("'", self.pos + 1)
        end = len(self.text) if end < 0 else end
        self._add(self.text[self.pos + 1 : end])
        self.pos = end + 1

    def _double_quoted(self) -> None:
        self._in_word = True
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return
            if char == "\\" and self.text[self.pos + 1 : self.pos + 2] in ('"', "\\", "$", "`", "\n"):
                self._parts.append(self.text[self.pos + 1 : self.pos + 2].strip("\n"))
                self.pos += 2
            elif char == "$":
                self._dollar()
            elif char == "`":
                self._backtick()
            else:
                self._parts.append(char)
                self.pos += 1

    def _escape(self) -> None:
        following = self.text[self.pos + 1 : self.pos + 2]
        self._add(following if following != "\n" else "")
        self.pos += 2

    def _dollar(self) -> None:
        text, start = self.text, self.pos
        following = text[start + 1 : start + 2]
        if following == "(":
            end = self._matching_paren(start + 1)
            self._substitute(start + 2, end, end + 1)
            return
        if following == "{":
            close = text.find("}", start)
            name, end = (text[start + 2 : close], close + 1) if close > 0 else ("", len(text))
        else:
            match = _NAME.match(text, start + 1)
            name = match.group() if match else ""
            end = start + 1 + len(name)
        if name:
            self._add(UNKNOWN if name in _ALWAYS_UNKNOWN else self.environment.get(name, UNKNOWN))
            self.pos = end
            return
        special = bool(following) and following in _SPECIAL_PARAMETERS
        self._add(UNKNOWN if special else "$")
        self.pos = start + (2 if special else 1)

    def _backtick(self) -> None:
        end = self.text.find("`", self.pos + 1)
        end = len(self.text) if end < 0 else end
        self._substitute(self.pos + 1, end, end + 1)

    def _matching_paren(self, open_at: int) -> int:
        depth = 0
        for index in range(open_at, len(self.text)):
            depth += (self.text[index] == "(") - (self.text[index] == ")")
            if depth == 0:
                return index
        return len(self.text)

    def _substitute(self, start: int, end: int, resume: int) -> None:
        self.substitutions.append(self.text[start:end])
        self._add(UNKNOWN)
        self.pos = resume

    def _redirect(self, char: str) -> None:
        text, following = self.text, self.text[self.pos + 1 : self.pos + 2]
        if following == "(":
            end = self._matching_paren(self.pos + 1)
            self._substitute(self.pos + 2, end, end + 1)
            return
        if self._in_word and "".join(self._parts).isdigit():
            self._parts, self._in_word = [], False
        else:
            self._end_word()
        if text.startswith("<<<", self.pos):
            self._pending_redirect, self.pos = "<<<", self.pos + 3
        elif text.startswith("<<", self.pos):
            self._heredoc_start()
        elif char == ">" and following == "&":
            self.pos = self._skip_descriptor(self.pos + 2)
        else:
            self._pending_redirect, self.pos = char, self.pos + 1
            if char == ">" and text[self.pos : self.pos + 1] in (">", "|"):
                self.pos += 1

    def _skip_descriptor(self, start: int) -> int:
        while start < len(self.text) and self.text[start] in "0123456789-":
            start += 1
        return start

    def _heredoc_start(self) -> None:
        match = _HEREDOC_DELIMITER.match(self.text, self.pos + 2)
        self._heredocs.append(match.group(2) if match else "")
        self.pos = match.end() if match else self.pos + 2

    def _skip_heredoc_bodies(self) -> None:
        text, cursor = self.text, self.pos + 1
        for delimiter in self._heredocs:
            while cursor < len(text):
                end = text.find("\n", cursor)
                end = len(text) if end < 0 else end
                line = text[cursor:end].strip()
                cursor = end + 1
                if line == delimiter:
                    break
        self._heredocs = []
        self.pos = cursor - 1
