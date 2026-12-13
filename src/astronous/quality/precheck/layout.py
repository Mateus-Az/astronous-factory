"""Shader layout contracts: a binding used twice and a push-constant block that is too large.

Why: both fail only when the shader is compiled or run on a machine, minutes after the change was made.
"""

import re
from dataclasses import dataclass

from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import select
from astronous.quality.precheck.model import Check, Item, rejecting
from astronous.quality.precheck.text import lines_at, strip_comments

_LAYOUT = re.compile(r"layout\s*\(([^)]*)\)")
_PUSH_BLOCK = re.compile(r"\s*uniform\s+\w+\s*\{(.*?)\}", re.DOTALL)
_MEMBER = re.compile(
    r"(?:(?:highp|mediump|lowp|flat|readonly|coherent)\s+)*(\w+)\s+\w+\s*(?:\[\s*(\d+)\s*\])?"
)
_SCALARS = frozenset({"float", "int", "uint", "bool"})
_SCALAR_BYTES = 4
_VECTOR = re.compile(r"[iub]?vec([234])")
_MATRIX = re.compile(r"mat([234])(?:x([234]))?")
_CONDITIONAL = re.compile(r"#\s*(if|else|elif|endif)")


@dataclass(frozen=True)
class Binding:
    descriptor_set: int
    binding: int
    line: int


def type_layout(name: str) -> tuple[int, int] | None:
    """Return (size, alignment) in bytes of a basic GLSL type under std430; `None` for a type this does not know."""
    if name in _SCALARS:
        return _SCALAR_BYTES, _SCALAR_BYTES
    if vector := _VECTOR.fullmatch(name):
        count = int(vector[1])
        return _SCALAR_BYTES * count, 8 if count == 2 else 16
    if matrix := _MATRIX.fullmatch(name):
        columns = int(matrix[1])
        rows = int(matrix[2] or matrix[1])
        stride = 8 if rows == 2 else 16
        return columns * stride, stride
    return None


def block_bytes(body: str) -> int | None:
    """Size of a block's members in order; `None` when a member type is not a basic one."""
    offset = 0
    for declaration in (part.strip() for part in body.split(";") if part.strip()):
        member = _MEMBER.fullmatch(declaration)
        known = type_layout(member[1]) if member else None
        if member is None or known is None:
            return None
        size, alignment = known
        count = int(member[2] or 1)
        total = size if count == 1 else -(-size // alignment) * alignment * count
        offset = -(-offset // alignment) * alignment + total
    return offset


def branch_per_line(text: str) -> list[tuple[tuple[int, int], ...]]:
    """For each line, which `#if` branches it sits in. Lines in different branches may exclude each other."""
    stack: list[list[int]] = []
    opened = 0
    result = []
    for line in text.split("\n"):
        keyword = _CONDITIONAL.match(line.strip())
        word = keyword[1] if keyword else ""
        if word == "if":
            opened += 1
            stack.append([opened, 0])
        elif word in ("else", "elif") and stack:
            stack[-1][1] += 1
        elif word == "endif" and stack:
            stack.pop()
        result.append(tuple((a, b) for a, b in stack))
    return result


def layout_problems(path: str, source: str, push_limit: int) -> list[Item]:
    """Find a repeated (set, binding) in one shader and a push-constant block over `push_limit` bytes."""
    text = strip_comments(source)
    branches = branch_per_line(text)
    seen: list[Binding] = []
    items: list[Item] = []
    matches = list(_LAYOUT.finditer(text))
    for match, line in zip(matches, lines_at(text, (item.start() for item in matches)), strict=True):
        arguments = match[1]
        if (binding := _binding(arguments, line)) is not None:
            items += _repeat(path, binding, seen, branches)
            seen.append(binding)
        if "push_constant" in arguments:
            items += _push_problem(path, text[match.end() :], line, push_limit)
    return items


def _binding(arguments: str, line: int) -> Binding | None:
    binding = re.search(r"\bbinding\s*=\s*(\d+)", arguments)
    if binding is None:
        return None
    set_index = re.search(r"\bset\s*=\s*(\d+)", arguments)
    return Binding(int(set_index[1]) if set_index else 0, int(binding[1]), line)


def _repeat(
    path: str, binding: Binding, seen: list[Binding], branches: list[tuple[tuple[int, int], ...]]
) -> list[Item]:
    for earlier in seen:
        same_slot = (earlier.descriptor_set, earlier.binding) == (binding.descriptor_set, binding.binding)
        if same_slot and _can_overlap(branches[earlier.line - 1], branches[binding.line - 1]):
            detail = f"set={binding.descriptor_set} binding={binding.binding} is already used on line {earlier.line}"
            return [Item(path, detail, binding.line)]
    return []


def _can_overlap(first: tuple[tuple[int, int], ...], second: tuple[tuple[int, int], ...]) -> bool:
    """Two places can both be compiled when one conditional stack begins with the other, as when one is nested in the other."""
    shorter = min(len(first), len(second))
    return first[:shorter] == second[:shorter]


def _push_problem(path: str, after_layout: str, line: int, limit: int) -> list[Item]:
    block = _PUSH_BLOCK.match(after_layout)
    size = block_bytes(block[1]) if block else None
    if size is None or size <= limit:
        return []
    return [Item(path, f"push_constant block is {size} bytes; the limit is {limit}", line)]


def check(context: Context) -> list[Check]:
    changes = context.changes
    shaders = select(changes.status, context.config.layout.shader_globs)
    limit = context.config.layout.push_constant_limit
    items = [item for path in shaders for item in layout_problems(path, changes.read(path), limit)]
    return [rejecting("layout_contract", items)]
