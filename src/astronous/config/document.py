"""Reads YAML into values that remember their line. Knows nothing about what the keys mean."""

from dataclasses import dataclass
from typing import Any

import yaml

from astronous.config.problems import Problems

_DATE = "tag:yaml.org,2002:timestamp"


@dataclass(frozen=True)
class Node:
    """A scalar, a list of nodes, or a mapping of names to nodes."""

    value: Any
    line: int

    def plain(self) -> Any:
        """Return the value without lines."""
        if isinstance(self.value, dict):
            return {key: node.plain() for key, node in self.value.items()}
        if isinstance(self.value, list):
            return [node.plain() for node in self.value]
        return self.value


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node | None:
        # An alias may point at its own ancestor, and a few nested ones expand to billions of values.
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark  # type: ignore[no-untyped-call]
            problem = "an alias (*name) is not accepted; use `defaults` or `extends`"
            raise yaml.composer.ComposerError(None, None, problem, mark)
        return super().compose_node(parent, index)


def read_document(source: str, problems: Problems) -> Node:
    """Parse the text. Every defect goes to `problems`; what could be read is returned."""
    try:
        loader = _Loader(source)
        root = loader.get_single_node()
        return Node({}, 1) if root is None else _convert(loader, root, "", problems)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        problems.add(mark.line + 1 if mark else 1, "", f"not valid YAML: {error.problem or error.context}")
    except (yaml.YAMLError, ValueError) as error:
        problems.add(1, "", f"not valid YAML: {error}")
    return Node({}, 1)


def _convert(loader: _Loader, node: yaml.Node, path: str, problems: Problems) -> Node:
    line = node.start_mark.line + 1
    if isinstance(node, yaml.MappingNode):
        return Node(_convert_mapping(loader, node, path, problems), line)
    if isinstance(node, yaml.SequenceNode):
        items = enumerate(node.value)
        return Node([_convert(loader, item, f"{path}[{index}]", problems) for index, item in items], line)
    # A date would not survive the trip to a worker as JSON, so it stays the text that was written.
    return Node(node.value if node.tag == _DATE else loader.construct_object(node), line)


def _convert_mapping(
    loader: _Loader, node: yaml.MappingNode, path: str, problems: Problems
) -> dict[str, Node]:
    converted: dict[str, Node] = {}
    for key_node, value_node in node.value:
        line = key_node.start_mark.line + 1
        if not isinstance(key_node, yaml.ScalarNode):
            problems.add(line, path, "a key must be a plain name")
            continue
        key = str(key_node.value)
        inner = f"{path}.{key}" if path else key
        if key in converted:
            problems.add(line, inner, f"repeated key; the first one is on line {converted[key].line}")
            continue
        converted[key] = Node(_convert(loader, value_node, inner, problems).value, line)
    return converted
