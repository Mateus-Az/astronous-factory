"""Reads a source file as lines of code and the function each line belongs to.

It is a reader tolerant of broken code, not a parser: branches are compared while agents are still typing.
"""

import re
from dataclasses import dataclass

from astronous.quality.collision.settings import Language, Settings, Words

_TEXT = '"s"'
_LEADING_BLANK = re.compile(r"[ \t]*")
_DIRECTIVE = re.compile(r"^[ \t]*#(?:.*\\\n)*.*", re.MULTILINE)
_SILENT_DIRECTIVE = re.compile(
    r"\s*#\s*(?:include|pragma|endif|else|undef|line|error|warning|region|endregion)\b"
)
_OPERATOR = re.compile(r"\boperator\s*(?:\(\)|[^\w\s(]+)")
_CALL = re.compile(r"(~?\w[\w:~]*)\s*\(")
_ASSIGNED_FUNCTION = re.compile(
    r"(\w+)\s*=\s*(?:async\s*)?(?:function\s*)?\([^()]*\)\s*(?::[^=()]+)?(?:=>)?\s*$"
)
_DEFINITION = re.compile(r"\s*(async\s+def|def|class)\s+(\w+)")


@dataclass(frozen=True)
class Source:
    """Line `n` of the file is at index `n - 1`."""

    code: tuple[str, ...]
    scopes: tuple[str, ...]

    def code_at(self, line: int) -> str:
        return self.code[line - 1] if 0 < line <= len(self.code) else ""

    def scope_at(self, line: int) -> str:
        return self.scopes[line - 1] if 0 < line <= len(self.scopes) else ""


def read_source(text: str, path: str, settings: Settings) -> Source:
    """Return the file without comments or literal text, and the enclosing function of every line.

    A file over the limits is generated or data: its lines are all opaque text, so only their position counts.
    """
    language = settings.language_of(path)
    lines = text.split("\n")
    if len(text) > settings.max_file_bytes or max(map(len, lines)) > settings.max_line_length:
        return Source(tuple(_TEXT if line.strip() else "" for line in lines), ("",) * len(lines))
    if language is None:
        return Source(tuple(line.strip() for line in lines), ("",) * len(lines))
    plain = _without_text(text, language)
    if language.blocks == "indent":
        return Source(tuple(line.strip() for line in plain.split("\n")), _indented_scopes(plain))
    code = tuple("" if _SILENT_DIRECTIVE.match(line) else line.strip() for line in plain.split("\n"))
    without_directives = _DIRECTIVE.sub(lambda match: "\n" * match[0].count("\n"), plain)
    return Source(code, _BraceScanner(without_directives, settings.words).scan())


def _without_text(text: str, language: Language) -> str:
    """Drop comments and reduce literals to `""` or `"s"`, keeping every line break so numbers stay valid."""
    pattern = re.compile(
        rf'(?P<block>/\*)|(?P<comment>{re.escape(language.line_comment)}.*)|(?P<raw>\bR"(?P<tag>\w*)\()'
        r"|\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`"
        # A quote after a digit, `<` or `&` is a digit separator or a lifetime, not the start of a literal.
        r"|(?<![0-9A-Fa-f<&])'(?:\\.|[^'\\\n])*'"
    )

    kept: list[str] = []
    position = copied = 0
    last_close = text.rfind("*/")
    unclosed: set[str] = (
        set()
    )  # Closers known to be absent after this point; searching again would be quadratic.
    while match := pattern.search(text, position):
        start, position = match.span()
        if match["block"]:
            if last_close < position:
                continue
            position = text.index("*/", position) + 2
        elif match["raw"]:
            closer = f'){match["tag"]}"'
            end = -1 if closer in unclosed else text.find(closer, position)
            if end < 0:
                unclosed.add(closer)
                continue
            position = end + len(closer)
        kept += [text[copied:start], _reduced(text[start:position], bool(match["block"] or match["comment"]))]
        copied = position
    return "".join([*kept, text[copied:]])


def _reduced(token: str, is_comment: bool) -> str:
    breaks = token.count("\n")
    if is_comment:
        return "\n" * breaks
    return '""' if len(token) == 2 else "\n".join([_TEXT] * (breaks + 1))


def _indented_scopes(plain: str) -> tuple[str, ...]:
    names: list[str] = []
    stack: list[tuple[int, str, bool]] = []
    for line in plain.split("\n"):
        content = line.lstrip()
        # A closing bracket or the rest of a literal may sit at any column without ending the function.
        if content and content[0] not in ')]}"':
            indent = len(line) - len(content)
            while stack and indent <= stack[-1][0]:
                stack.pop()
            if match := _DEFINITION.match(line):
                stack.append((indent, match[2], match[1] != "class"))
        inside = any(is_function for _, _, is_function in stack)
        names.append(".".join(name for _, name, _ in stack) if inside else "")
    return tuple(names)


@dataclass(frozen=True)
class _Block:
    name: str
    is_function: bool
    indent: int
    first_line: int


class _BraceScanner:
    """Walks the braces once and names the lines of every function as its block closes."""

    def __init__(self, code: str, words: Words) -> None:
        self._code = code
        self._words = words
        self._blocks: list[_Block] = []
        self._continued: _Block | None = None
        self._names = [""] * (code.count("\n") + 1)
        attributes = "|".join(map(re.escape, sorted(words.attribute))) or r"(?!)"
        self._attribute = re.compile(
            rf"\[\[.*?\]\]|@[\w.]+(?:\s*\([^()]*\))?|\b(?:{attributes})\s*\([^()]*\)"
        )
        containers = "|".join(map(re.escape, sorted(words.container))) or r"(?!)"
        self._container = re.compile(rf"\b(?:{containers})\s+(\w+)")

    def scan(self) -> tuple[str, ...]:
        line, header_start = 1, 0
        for token in re.finditer(r"[{};\n]", self._code):
            if token[0] == "\n":
                line += 1
                continue
            if token[0] == "{":
                self._open(header_start, token.start(), line)
            elif token[0] == "}" and self._blocks:
                self._close(token.start(), line)
            header_start = token.end()
        return tuple(self._names)

    def _open(self, header_start: int, brace: int, line: int) -> None:
        header = self._code[header_start:brace].lstrip()
        if self._continued and (not header or header[0] == ","):
            block = self._continued
        else:
            block = self._read_header(header, self._indent_at(brace - len(header)), line - header.count("\n"))
        self._continued = None
        self._blocks.append(block)

    def _read_header(self, header: str, indent: int, first_line: int) -> _Block:
        clean = _OPERATOR.sub("operator_", self._attribute.sub("", header))
        if not any(block.is_function for block in self._blocks) and (name := self._function_name(clean)):
            return _Block(name, True, indent, first_line)
        container = self._container.search(clean)
        return _Block(container[1] if container else "", False, indent, first_line)

    def _function_name(self, header: str) -> str:
        if header.count("(") != header.count(")"):
            return ""  # a block passed as an argument, not a definition
        if assigned := _ASSIGNED_FUNCTION.search(header):
            return assigned[1]
        for call in _CALL.finditer(header):
            if call[1] in self._words.declaration:
                continue
            is_definition = call[1] not in self._words.control and "=" not in header[: call.start()]
            return call[1] if is_definition else ""
        return ""

    def _close(self, brace: int, line: int) -> None:
        index = self._closed_block(brace)
        block = self._blocks[index]
        if block.is_function:
            name = "::".join([outer.name for outer in self._blocks[:index] if outer.name] + [block.name])
            self._names[block.first_line - 1 : line] = [name] * (line - block.first_line + 1)
            # `Type(int n) : total{n}, list{} {` closes braces before the body of the constructor opens.
            if re.match(r"\s*[,{]", self._code[brace + 1 : brace + 81]):
                self._continued = block
        del self._blocks[index:]

    def _closed_block(self, brace: int) -> int:
        """Find which block a brace closes.

        A brace that starts its line closes the block opened at that indentation, so an unbalanced pair of
        conditional branches does not shift every function below it.
        """
        before = self._code[self._code.rfind("\n", 0, brace) + 1 : brace]
        if not before.strip():
            for index in range(len(self._blocks) - 1, -1, -1):
                if self._blocks[index].indent == len(before):
                    return index
        return len(self._blocks) - 1

    def _indent_at(self, position: int) -> int:
        blank = _LEADING_BLANK.match(self._code, self._code.rfind("\n", 0, position) + 1)
        return len(blank[0]) if blank else 0
