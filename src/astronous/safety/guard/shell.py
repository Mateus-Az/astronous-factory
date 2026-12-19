"""Splits one shell line into simple commands, statically.

It understands quotes, escapes, separators, redirects, here-documents, groups, braces, `$VAR`, `~` and nested substitutions. It
never runs anything and never expands what only the shell could know: such text becomes `UNKNOWN`. It does not model
functions, aliases or loops.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace

UNKNOWN = "\0"
"""Marks text that depends on something only the shell knows at run time."""

CONTROL_WORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "coproc"})
"""Words that may stand before a command without being one."""

ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(\[[^]]*\])?(\+?)=")

_NAME = re.compile(r"[A-Za-z_]\w*")
_TILDE = re.compile(r"~([\w.+-]*)(?=[/\s;&|()<>]|$)")
_DESCRIPTOR = re.compile(r"(?:[0-9]+-?|-)(?=$|[\s;&|()<>])")
_REDIRECT_PREFIX = re.compile(r"[0-9]+|\{\w+\}")
_HEREDOC = re.compile(r"(-?)[ \t]*((?:\\.|'[^']*'|\"[^\"]*\"|[^\s;&|<>()'\"\\])+)")
_ANSI_TEXT = re.compile(r"(?:[^'\\]|\\.)*", re.DOTALL)
_BACKTICK_TEXT = re.compile(r"(?:[^`\\]|\\.)*", re.DOTALL)
_ANSI_ESCAPE = re.compile(
    r"\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|(.))", re.DOTALL
)
_ANSI_LETTERS = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
}
_SPECIAL_PARAMETERS = "$?!@*#-0123456789"
_VALUE_OR_DEFAULT = (":-", "-", ":?", "?", ":=", "=")
_ALWAYS_UNKNOWN = ("_", "OLDPWD")

_BRACES = {"{": "\x01", ",": "\x02", "}": "\x03"}
_UNMARK_BRACES = str.maketrans({mark: char for char, mark in _BRACES.items()})
_INNERMOST_BRACES = re.compile("\x01([^\x01\x03]*)\x03")
_CHAR_RANGE = re.compile(r"([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?")
_INT_RANGE = re.compile(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?")
_MAX_BRACE_WORDS = 64

_MAX_PREFIX = 200
"""Longest variable name or descriptor looked for at the start of a word, so that a long word is not read again and again."""

_MAX_NESTING = 40
"""Substitutions inside substitutions are matched by a real scan this deep; deeper ones by counting parentheses."""

_MAX_EXPANDED = 100_000
"""Characters that variables may add to one line, so that variables made of variables cannot exhaust the memory."""


@dataclass(frozen=True)
class SimpleCommand:
    words: tuple[str, ...]
    redirects: tuple[tuple[str, str], ...]
    """Pairs of (operator, target); the operator is `>`, `<`, `<<` or `<<<`. The last two carry the text itself."""

    substitutions: tuple[str, ...] = ()
    """Source text found inside `$(...)`, backticks, `<(...)` and `( ... )`; each is itself a command line."""

    piped: bool = False
    """The command reads the output of the one before it."""

    @property
    def input_text(self) -> str | None:
        """The text given to the command on the line itself, by a here-document or a here-string."""
        given = [target for operator, target in self.redirects if operator in ("<<", "<<<")]
        return given[-1] if given else None


@dataclass(frozen=True)
class _HereDocument:
    command: int
    delimiter: str
    strips_tabs: bool
    is_literal: bool


def simple_commands(text: str, environment: Mapping[str, str]) -> Iterator[SimpleCommand]:
    """Split `text` into simple commands, expanding `$VAR` and `~` from `environment` only.

    The text is read as it is consumed: a change the caller makes to `environment` after one command is seen by the next.
    """
    return _Scanner(text, environment).scan()


class _Scanner:
    def __init__(
        self,
        text: str,
        environment: Mapping[str, str],
        start: int = 0,
        nesting: int = 0,
        *,
        in_group: bool = False,
    ) -> None:
        self.text = text
        self.environment = environment
        self.pos = start
        self.substitutions: list[str] = []
        self._nesting = nesting
        self._in_group = in_group
        self._closed = False
        self._open_parens = 0
        self._open_cases = 0
        self._ready: list[SimpleCommand] = []
        self._parts: list[str] = []
        self._in_word = False
        self._in_assignment = False
        self._in_windows_path = False
        self._pending_redirect: str | None = None
        self._heredocs: list[_HereDocument] = []
        self._words: list[str] = []
        self._redirects: list[tuple[str, str]] = []
        self._piped = False
        self._expanded = 0
        self._expanding: dict[str, Callable[[], None]] = {
            "'": self._single_quoted,
            '"': self._double_quoted,
            "\\": self._escape,
            "$": self._dollar,
            "`": self._backtick,
        }

    def scan(self) -> Iterator[SimpleCommand]:
        while self.pos < len(self.text) and not self._closed:
            self._step()
            if self._ready and not self._heredocs:
                yield from self._take_ready()
        self._end_command()
        yield from self._take_ready()

    def _take_ready(self) -> list[SimpleCommand]:
        ready, self._ready = self._ready, []
        return ready

    def _step(self) -> None:
        char = self.text[self.pos]
        handler = self._expanding.get(char)
        if handler:
            handler()
        elif char == "~" and (not self._in_word or self._parts[-1:] == ["="] and self._in_assignment):
            self._tilde()
        elif char == "#" and not self._in_word:
            end = self.text.find("\n", self.pos)
            self.pos = len(self.text) if end < 0 else end
        elif char in " \t":
            self._end_word()
            self.pos += 1
        elif char == "&" and self.text.startswith("&>", self.pos):
            self._end_word()
            self.pos += 1
            self._redirect(">")
        elif char in ";&|\n()":
            self._separator(char)
        elif char in "<>":
            self._redirect(char)
        else:
            self._plain(char)

    def _plain(self, char: str) -> None:
        self._add(_BRACES.get(char, char))
        self.pos += 1
        if char == "=" and not self._in_assignment:
            self._in_assignment = self._word_so_far_matches(ASSIGNMENT)

    def _word_so_far_matches(self, pattern: re.Pattern[str]) -> bool:
        is_short = len(self._parts) <= _MAX_PREFIX
        return is_short and pattern.fullmatch("".join(self._parts).translate(_UNMARK_BRACES)) is not None

    def _add(self, piece: str) -> None:
        self._parts.append(piece)
        self._in_word = True

    def _end_word(self) -> None:
        if self._in_word:
            words = _expand_braces("".join(self._parts))
            if self._pending_redirect:
                self._redirects += [(self._pending_redirect, word) for word in words]
                self._pending_redirect = None
            else:
                self._words += words
        self._parts, self._in_word, self._in_assignment, self._in_windows_path = [], False, False, False

    def _end_command(self) -> None:
        self._end_word()
        owns_heredoc = any(document.command == len(self._ready) for document in self._heredocs)
        if self._words or self._redirects or self.substitutions or owns_heredoc:
            self._open_cases += (self._words[:1] == ["case"]) - (self._words[:1] == ["esac"])
            self._ready.append(
                SimpleCommand(
                    tuple(self._words), tuple(self._redirects), tuple(self.substitutions), piped=self._piped
                )
            )
            self._piped = False
        self._words, self._redirects, self._pending_redirect = [], [], None
        self.substitutions = []

    def _separator(self, char: str) -> None:
        if char == "(" and not self._in_word and self._at_command_start():
            end = self._group_end(self.pos + 1)
            self.substitutions.append(self.text[self.pos + 1 : end])
            self.pos = end + 1
            return
        self._end_command()
        if char == ")" and self._in_group and not self._open_cases and not self._open_parens:
            self._closed = True
            return
        if char == "\n" and self._heredocs:
            self._read_heredoc_bodies()
        if char in "()":
            self._open_parens = max(0, self._open_parens + (1 if char == "(" else -1))
        if self.text.startswith("||", self.pos):
            self.pos += 1
        elif char == "|":
            self._piped = True
        self.pos += 1

    def _at_command_start(self) -> bool:
        return not self._words or self._words[-1] in CONTROL_WORDS or self._words == ["time"]

    def _tilde(self) -> None:
        match = _TILDE.match(self.text, self.pos)
        if match is None:
            self._plain("~")
            return
        self.pos = match.end()
        home = self.environment.get("HOME") or self.environment.get("USERPROFILE", UNKNOWN)
        user = match.group(1)
        if not user:
            self._add(home)
        elif user == "+":
            self._add(self.environment.get("PWD", UNKNOWN))
        elif home == UNKNOWN or user[0] in "+-" or user.isdigit():
            self._add(UNKNOWN)
        else:
            self._add(posixpath.join(posixpath.dirname(home), user))

    def _single_quoted(self) -> None:
        end = self.text.find("'", self.pos + 1)
        end = len(self.text) if end < 0 else end
        self._add(self.text[self.pos + 1 : end])
        self.pos = end + 1

    def _double_quoted(self) -> None:
        self._in_word = True
        self.pos += 1
        self._read_quoted_until('"')

    def _read_quoted_until(self, terminator: str) -> None:
        """Read text where only `$`, backticks and some escapes are special. An empty terminator reads to the end."""
        while self.pos < len(self.text):
            char = self.text[self.pos]
            following = self.text[self.pos + 1 : self.pos + 2]
            if char == terminator:
                self.pos += 1
                return
            if char == "\\" and following == "\\" and not self._parts and self._is_unc_ahead(self.pos):
                self._parts.append("\\\\")
                self.pos += 2
            elif (
                char == "\\"
                and following == '"'
                and self.pos >= 2
                and self.text[self.pos - 1] == ":"
                and self.text[self.pos - 2].isalpha()
            ):
                self._parts.append("\\")
                self.pos += 1
            elif char == "\\" and following and following in '"\\$`\n':
                self._parts.append(following.strip("\n"))
                self.pos += 2
            elif char == "$":
                self._dollar(quoted=True)
            elif char == "`":
                self._backtick()
            else:
                self._parts.append(char)
                self.pos += 1

    def _escape(self) -> None:
        if self._starts_windows_path():
            self._in_windows_path = True
        if self._in_windows_path:
            self._add("\\")
            self.pos += 1
            return
        following = self.text[self.pos + 1 : self.pos + 2]
        if following != "\n":
            self._add(following)
        self.pos += 2

    def _starts_windows_path(self) -> bool:
        if not self._in_word and self._is_unc_ahead(self.pos):
            return True
        if len(self._parts) == 2 and self._parts[1] == ":" and self._parts[0].isalpha():
            return True
        prefix = "".join(self._parts)
        return len(prefix) == 2 and prefix[1] == ":" and prefix[0].isalpha()

    def _is_unc_ahead(self, pos: int) -> bool:
        return (
            self.text[pos : pos + 2] == "\\\\"
            and pos + 2 < len(self.text)
            and self.text[pos + 2] not in " \t\n\r\"'\\;&|()<>"
        )

    def _dollar(self, *, quoted: bool = False) -> None:
        start, following = self.pos, self.text[self.pos + 1 : self.pos + 2]
        name = _NAME.match(self.text, start + 1)
        if following == "(":
            end = self._group_end(start + 2)
            self._substitute(self.text[start + 2 : end], end + 1)
        elif following == "{":
            self._braced_parameter(quoted=quoted)
        elif following == "'" and not quoted:
            self._ansi_quoted()
        elif following == '"' and not quoted:
            self.pos += 1
        elif name:
            self.pos = name.end()
            self._add_value(self._value(name.group()), quoted=quoted)
        else:
            special = bool(following) and following in _SPECIAL_PARAMETERS
            self._add(UNKNOWN if special else "$")
            self.pos = start + (2 if special else 1)

    def _value(self, name: str) -> str:
        value = UNKNOWN if name in _ALWAYS_UNKNOWN else self.environment.get(name, UNKNOWN)
        self._expanded += len(value)
        return value if self._expanded <= _MAX_EXPANDED else UNKNOWN

    def _add_value(self, value: str, *, quoted: bool) -> None:
        """Add the value of a variable; without quotes the shell splits it into words at its blanks."""
        if quoted or self._in_assignment or self._pending_redirect:
            self._add(value)
            return
        for index, piece in enumerate(re.split(r"[ \t\n]+", value)):
            if index:
                self._end_word()
            if piece:
                self._add(piece)

    def _braced_parameter(self, *, quoted: bool) -> None:
        if self._nesting >= _MAX_NESTING:
            end = self.text.find("}", self.pos)
            self._add(UNKNOWN)
            self.pos = len(self.text) if end < 0 else end + 1
            return
        name = _NAME.match(self.text, self.pos + 2)
        inner = self._nested(name.end() if name else self.pos + 2)
        rest = self.text[inner.pos : inner.pos + 2]
        inner._read_braced_operand(quoted=quoted)
        self.pos = inner.pos
        self.substitutions += inner.substitutions
        value = self._value(name.group()) if name else UNKNOWN
        if rest.startswith("}") or (value != UNKNOWN and value and rest.startswith(_VALUE_OR_DEFAULT)):
            self._add_value(value, quoted=quoted)
        else:
            self._add(UNKNOWN)

    def _read_braced_operand(self, *, quoted: bool) -> None:
        while self.pos < len(self.text) and self.text[self.pos] != "}":
            char = self.text[self.pos]
            if char in self._expanding and not (quoted and char == "'"):
                self._expanding[char]()
            else:
                self.pos += 1
        self.pos += 1

    def _ansi_quoted(self) -> None:
        match = _ANSI_TEXT.match(self.text, self.pos + 2)
        end = match.end() if match else len(self.text)
        self._add(_ANSI_ESCAPE.sub(_ansi_character, self.text[self.pos + 2 : end]))
        self.pos = end + 1

    def _backtick(self) -> None:
        match = _BACKTICK_TEXT.match(self.text, self.pos + 1)
        end = match.end() if match else len(self.text)
        self._substitute(re.sub(r"\\([`\\$])", r"\1", self.text[self.pos + 1 : end]), end + 1)

    def _substitute(self, source: str, resume: int) -> None:
        self.substitutions.append(source)
        self._add(UNKNOWN)
        self.pos = resume

    def _nested(self, start: int, *, in_group: bool = False) -> _Scanner:
        return _Scanner(self.text, {}, start, self._nesting + 1, in_group=in_group)

    def _group_end(self, start: int) -> int:
        """Return where the `)` that closes the group opened before `start` is, or the end of the text."""
        if self._nesting >= _MAX_NESTING:
            return _count_to_closing_paren(self.text, start)
        inner = self._nested(start, in_group=True)
        for _ in inner.scan():
            pass
        return inner.pos

    def _redirect(self, char: str) -> None:
        text, following = self.text, self.text[self.pos + 1 : self.pos + 2]
        if following == "(":
            end = self._group_end(self.pos + 2)
            self._substitute(text[self.pos + 2 : end], end + 1)
            return
        if self._word_so_far_matches(_REDIRECT_PREFIX):
            self._parts, self._in_word = [], False
        else:
            self._end_word()
        if text.startswith("<<<", self.pos):
            self._pending_redirect, self.pos = "<<<", self.pos + 3
        elif text.startswith("<<", self.pos):
            self._heredoc_start()
        elif following == "&":
            descriptor = _DESCRIPTOR.match(text, self.pos + 2)
            self._pending_redirect = None if descriptor else char
            self.pos = descriptor.end() if descriptor else self.pos + 2
        else:
            self._pending_redirect, self.pos = char, self.pos + 1
            if char == ">" and text[self.pos : self.pos + 1] in (">", "|"):
                self.pos += 1

    def _heredoc_start(self) -> None:
        match = _HEREDOC.match(self.text, self.pos + 2)
        if match is None:
            self.pos += 2
            return
        dash, written = match.groups()
        delimiter = re.sub(r"\\(.)|['\"]", r"\1", written)
        self._heredocs.append(
            _HereDocument(
                len(self._ready), delimiter, strips_tabs=bool(dash), is_literal=delimiter != written
            )
        )
        self.pos = match.end()

    def _read_heredoc_bodies(self) -> None:
        self.pos += 1
        for document in self._heredocs:
            body, self.pos = _heredoc_body(self.text, self.pos, document)
            substitutions: list[str] = []
            if not document.is_literal:
                inner = _Scanner(body, self.environment, nesting=self._nesting + 1)
                inner._read_quoted_until("")
                body, substitutions = "".join(inner._parts), inner.substitutions
            owner = self._ready[document.command]
            self._ready[document.command] = replace(
                owner,
                redirects=(*owner.redirects, ("<<", body)),
                substitutions=(*owner.substitutions, *substitutions),
            )
        self._heredocs = []
        self.pos -= 1


def _heredoc_body(text: str, start: int, document: _HereDocument) -> tuple[str, int]:
    """Return the body and where the line after the delimiter starts."""
    cursor = start
    while cursor < len(text):
        end = text.find("\n", cursor)
        end = len(text) if end < 0 else end
        line = text[cursor:end]
        if (line.lstrip("\t") if document.strips_tabs else line) == document.delimiter:
            return text[start:cursor], end + 1
        cursor = end + 1
    return text[start:], len(text) + 1


def _count_to_closing_paren(text: str, start: int) -> int:
    depth = 1
    for index in range(start, len(text)):
        depth += (text[index] == "(") - (text[index] == ")")
        if depth == 0:
            return index
    return len(text)


def _ansi_character(match: re.Match[str]) -> str:
    *hexadecimal, octal, letter = match.groups()
    digits = next((group for group in hexadecimal if group), None)
    if letter is not None:
        return _ANSI_LETTERS.get(letter, letter)
    code = int(digits, 16) if digits else int(octal, 8)
    is_character = 0 < code < 0xD800 or 0xDFFF < code < 0x110000
    return chr(code) if is_character else UNKNOWN


def _brace_choices(inner: str) -> list[str] | None:
    if _BRACES[","] in inner:
        return inner.split(_BRACES[","])
    char_match = _CHAR_RANGE.fullmatch(inner)
    if char_match is not None:
        start, end = ord(char_match.group(1)), ord(char_match.group(2))
        step = max(1, abs(int(char_match.group(3)))) if char_match.group(3) else 1
        direction = 1 if start <= end else -1
        return [chr(code) for code in range(start, end + direction, direction * step)][:_MAX_BRACE_WORDS]
    int_match = _INT_RANGE.fullmatch(inner)
    if int_match is not None:
        start, end = int(int_match.group(1)), int(int_match.group(2))
        step = max(1, abs(int(int_match.group(3)))) if int_match.group(3) else 1
        direction = 1 if start <= end else -1
        padded = int_match.group(1).lstrip("-").startswith("0") or int_match.group(2).lstrip("-").startswith(
            "0"
        )
        width = max(len(int_match.group(1)), len(int_match.group(2))) if padded else 0
        seq = range(start, end + direction, direction * step)
        return [
            f"{n:0{width}d}" if width else str(n) for _, n in zip(range(_MAX_BRACE_WORDS), seq, strict=False)
        ]
    return None


def _expand_braces(word: str) -> list[str]:
    """Turn marked `{a,b}` and `{a..b}` into words; single groups expand linearly, products cap at `_MAX_BRACE_WORDS`."""
    pending = [word]
    words: list[str] = []
    while pending:
        current = pending.pop(0)
        match = _INNERMOST_BRACES.search(current)
        if match is None:
            words.append(current)
            continue
        choices = _brace_choices(match.group(1))
        if choices is None:
            pending.insert(0, f"{current[: match.start()]}{{{match.group(1)}}}{current[match.end() :]}")
            continue
        prefix, suffix = current[: match.start()], current[match.end() :]
        expanded = [prefix + choice + suffix for choice in choices]
        if _BRACES["{"] not in prefix and _BRACES["{"] not in suffix and not pending and not words:
            return [item.translate(_UNMARK_BRACES) for item in expanded]
        room = _MAX_BRACE_WORDS - len(words) - len(pending)
        if room <= 0:
            words.append(current)
            break
        pending[:0] = expanded[:room]
    return [item.translate(_UNMARK_BRACES) for item in words + pending]
