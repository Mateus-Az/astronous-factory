"""Writes a proposal as YAML with a comment on every line: why it is there and how sure the reading was."""

from collections.abc import Iterable

import yaml

from astronous.interface.onboarding.proposal import Node, Proposal

SECTIONS = ("gates", "projects")


def flow(value: object) -> str:
    text = yaml.dump(
        value, default_flow_style=True, width=1 << 30, allow_unicode=True, sort_keys=False
    ).rstrip()
    return text.removesuffix("\n...").strip()


def render_nodes(nodes: Iterable[Node], indent: int) -> list[str]:
    lines: list[str] = []
    pad = " " * indent
    for node in nodes:
        if node.children:
            lines.append(f"{pad}{node.key}:{_comment(node)}")
            lines.extend(render_nodes(node.children, indent + 2))
        else:
            lines.append(f"{pad}{node.key}: {flow(node.value)}{_comment(node)}")
    return lines


def _comment(node: Node) -> str:
    if not node.reason:
        return ""
    confidence = f" (confidence {node.confidence:.2f})" if node.confidence is not None else ""
    return f"  # {node.reason}{confidence}"


def render_section(proposal: Proposal, name: str) -> list[str]:
    return render_nodes(proposal.sections[name], 2)


def render_fragment(proposal: Proposal) -> str:
    """The whole proposal as it would be added to a configuration file."""
    lines = [f"# {note}" for note in proposal.notes]
    for name in SECTIONS:
        if proposal.sections.get(name):
            lines.append(f"{name}:")
            lines.extend(render_section(proposal, name))
    return "\n".join(lines) + "\n"
