"""Completes each entry with `defaults.<section>` and with the project it extends. Lines stay with each value.

Mappings merge; lists and scalars replace.
"""

from collections.abc import Mapping

from astronous.config.document import Node
from astronous.config.problems import Problems, unknown

SECTIONS_WITH_DEFAULTS = {
    "adapter": "adapters",
    "provider": "providers",
    "account": "accounts",
    "machine": "machines",
    "gate": "gates",
    "project": "projects",
}
"""Name under `defaults` to the section it completes."""


def merge(base: Node, override: Node) -> Node:
    """Lay one node over another."""
    if not (isinstance(base.value, dict) and isinstance(override.value, dict)):
        return override
    merged = dict(base.value)
    for key, node in override.value.items():
        merged[key] = merge(merged[key], node) if key in merged else node
    return Node(merged, override.line)


def resolve(root: Node, problems: Problems) -> dict[str, Node]:
    """Return the sections of the file with every inherited value in place, and without `defaults`."""
    if not isinstance(root.value, dict):
        problems.add(root.line, "", "the file must be a mapping that starts with `version: 1`")
        return {}
    sections = dict(root.value)
    defaults = _defaults(sections.pop("defaults", Node({}, 1)), problems)
    if isinstance(sections.get("projects", Node(None, 1)).value, dict):
        sections["projects"] = _extend_projects(sections["projects"], problems)
    for name, base in defaults.items():
        section = SECTIONS_WITH_DEFAULTS[name]
        found = sections.get(section)
        if found is not None and isinstance(found.value, dict):
            completed = {key: merge(base, entry) for key, entry in found.value.items()}
            sections[section] = Node(completed, found.line)
    return sections


def _defaults(node: Node, problems: Problems) -> Mapping[str, Node]:
    if not isinstance(node.value, dict):
        problems.add(node.line, "defaults", "must be a mapping of sections")
        return {}
    for name, entry in node.value.items():
        if name not in SECTIONS_WITH_DEFAULTS:
            problems.add(entry.line, f"defaults.{name}", unknown("section", name, SECTIONS_WITH_DEFAULTS))
        elif not isinstance(entry.value, dict):
            problems.add(entry.line, f"defaults.{name}", "must be a mapping")
    return {
        name: entry
        for name, entry in node.value.items()
        if name in SECTIONS_WITH_DEFAULTS and isinstance(entry.value, dict)
    }


def _extend_projects(projects: Node, problems: Problems) -> Node:
    done = {name: _extend(name, projects.value, (), problems) for name in projects.value}
    return Node(done, projects.line)


def _extend(name: str, projects: Mapping[str, Node], children: tuple[str, ...], problems: Problems) -> Node:
    entry = projects[name]
    if not isinstance(entry.value, dict) or "extends" not in entry.value:
        return entry
    own = Node({key: node for key, node in entry.value.items() if key != "extends"}, entry.line)
    reference = entry.value["extends"]
    parent, path = reference.value, f"projects.{name}.extends"
    if parent not in projects:
        problems.add(reference.line, path, unknown("project", str(parent), projects))
        return own
    if parent in (name, *children):
        problems.add(reference.line, path, f"{' -> '.join((*children, name, parent))} is a circle")
        return own
    return merge(_extend(parent, projects, (*children, name), problems), own)
