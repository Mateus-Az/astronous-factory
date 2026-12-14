"""Pure line mutations: what each operator turns a line of code into.

Knows nothing about files, Git or processes. Strings and end-of-line comments are never mutated.
"""

import io
import re
import tokenize
from dataclasses import dataclass

MASK = "\x01"

# Python before 3.12 tokenizes an f-string as one STRING token; -1 never matches a token type.
_FSTRING_START = getattr(tokenize, "FSTRING_START", -1)
_FSTRING_END = getattr(tokenize, "FSTRING_END", -1)

_STRING = r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
_LITERAL = {
    "python": re.compile(rf"\"\"\".*?\"\"\"|\'\'\'.*?\'\'\'|{_STRING}|#.*$"),
    "c_like": re.compile(rf"{_STRING}|/\*.*?\*/|/\*.*$|//.*$"),
}
_C_LINE_PART = re.compile(rf"{_STRING}|//.*$")

Rule = tuple[str, re.Pattern[str], str]


def _rule(operator: str, pattern: str, replacement: str) -> Rule:
    return operator, re.compile(pattern), replacement


# Compound comparisons come first so `<=` is not read as `<`; bare `<` and `>` need spaces
# around them, which keeps `template<`, `->`, `<<` and `>>` out.
_COMMON_RULES = (
    _rule("loop_jump", r"\bbreak\b", "continue"),
    _rule("loop_jump", r"\bcontinue\b", "break"),
    _rule("comparison", r"(?<![<>])<=(?!>)", "<"),
    _rule("comparison", r"(?<![>=!<])>=", ">"),
    _rule("comparison", r"(?<![=!<>])==(?!=)", "!="),
    _rule("comparison", r"!=", "=="),
    _rule("comparison", r"(?<= )<(?= )", "<="),
    _rule("comparison", r"(?<= )>(?= )", ">="),
)
_LOGIC_RULES = {
    "python": (_rule("logic", r"\band\b", "or"), _rule("logic", r"\bor\b", "and")),
    "c_like": (_rule("logic", r"&&", "||"), _rule("logic", r"\|\|", "&&")),
}
_BOOLEAN_RULES = {
    "python": (_rule("boolean", r"\bTrue\b", "False"), _rule("boolean", r"\bFalse\b", "True")),
    "c_like": (_rule("boolean", r"\btrue\b", "false"), _rule("boolean", r"\bfalse\b", "true")),
}
_PYTHON_CONDITION = re.compile(r"(\s*(?:if|elif))\s+(.*?)\s*:\s*$")
_PYTHON_RETURN = re.compile(r"(\s+)return\b")
_C_CONDITION = re.compile(r"\s*(?:\}\s*)?(?:else\s+)?if\s*\(")


@dataclass(frozen=True)
class Mutation:
    """One deliberate break of one added line."""

    path: str
    line: int
    operator: str
    before: str
    after: str
    new_text: str


def mask_literals(line: str, syntax: str) -> str:
    """Return the line with string contents and a trailing comment replaced by `MASK`, same length."""

    def hide(match: re.Match[str]) -> str:
        text = match.group()
        if text[0] in "\"'":
            return text[0] + MASK * (len(text) - 2) + text[-1]
        return MASK * len(text)

    return _LITERAL[syntax].sub(hide, line)


def dead_lines(source: str, syntax: str) -> set[int]:
    """Return the 1-based lines inside a multi-line string, docstring or block comment."""
    if syntax == "python":
        return _python_string_lines(source)
    return _block_comment_lines(source)


def _python_string_lines(source: str) -> set[int]:
    dead: set[int] = set()
    opened: list[int] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == _FSTRING_START:
                opened.append(token.start[0])
            elif token.type == _FSTRING_END:
                dead.update(_span(opened.pop(), token.end[0]))
            elif token.type == tokenize.STRING:
                dead.update(_span(token.start[0], token.end[0]))
    except (tokenize.TokenError, SyntaxError):
        pass  # An unparsable file is judged line by line by the compile check later.
    return dead


def _span(first: int, last: int) -> range:
    return range(first, last + 1) if last > first else range(0)


def _block_comment_lines(source: str) -> set[int]:
    dead: set[int] = set()
    inside = False
    for number, line in enumerate(source.split("\n"), 1):
        if inside:
            dead.add(number)
        code = _C_LINE_PART.sub("", line)
        if code.rfind("/*") > code.rfind("*/"):
            inside = True
        elif "*/" in code:
            inside = False
    return dead


def mutate_line(line: str, syntax: str) -> list[tuple[str, str]]:
    """Return `(operator, new line)` pairs; each rule changes only its first match in code."""
    masked = mask_literals(line, syntax)
    swaps = _COMMON_RULES + _LOGIC_RULES[syntax]
    variants = _apply_rules(line, masked, swaps)
    structural = _python_structure if syntax == "python" else _c_structure
    variants += structural(line, masked)
    return variants + _apply_rules(line, masked, _BOOLEAN_RULES[syntax])


def _apply_rules(line: str, masked: str, rules: tuple[Rule, ...]) -> list[tuple[str, str]]:
    variants = []
    for operator, pattern, replacement in rules:
        match = pattern.search(masked)
        if match:
            variants.append((operator, line[: match.start()] + replacement + line[match.end() :]))
    return variants


def _python_structure(line: str, masked: str) -> list[tuple[str, str]]:
    variants = []
    condition = _PYTHON_CONDITION.match(masked.rstrip(MASK + " \t"))
    if condition:
        text = line[condition.start(2) : condition.end(2)]
        variants.append(("invert_condition", f"{condition[1]} not ({text}):"))
    returned = _PYTHON_RETURN.match(masked)
    if returned:
        variants.append(("drop_return", returned[1] + "pass"))
    return variants


def _c_structure(line: str, masked: str) -> list[tuple[str, str]]:
    condition = _C_CONDITION.match(masked)
    if not condition:
        return []
    closing = _matching_parenthesis(masked, condition.end() - 1)
    if closing < 0 or ";" in masked[condition.end() : closing]:
        return []  # An initializer (`if (init; cond)`) cannot be negated as a whole.
    negated = line[: condition.end()] + "!(" + line[condition.end() : closing] + ")" + line[closing:]
    return [("invert_condition", negated)]


def _matching_parenthesis(text: str, start: int) -> int:
    depth = 0
    for index in range(start, len(text)):
        depth += (text[index] == "(") - (text[index] == ")")
        if depth == 0:
            return index
    return -1


def replace_line(original: bytes, mutation: Mutation) -> bytes:
    """Return the file bytes with one line replaced, keeping that line's own ending (`\\n` or `\\r\\n`)."""
    lines = re.findall(rb"[^\n]*\n|[^\n]+", original)
    old = lines[mutation.line - 1]
    ending = old[len(old.rstrip(b"\r\n")) :]
    lines[mutation.line - 1] = mutation.new_text.encode("utf-8", "surrogateescape") + ending
    return b"".join(lines)
