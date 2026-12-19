"""Licenses and checksums: assets against a manifest, and forbidden licenses named in notice files.

Why: a forbidden license or an altered file found after release costs far more than one found at the commit.
"""

from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.trees import long_form
from astronous.quality.precheck.config import Licenses
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import select
from astronous.quality.precheck.model import Check, Item, rejecting
from astronous.quality.precheck.text import file_sha256, is_linked

_SHAPES = {
    "files": (dict, "a mapping of path to license and checksum"),
    "allowed_licenses": (list, "a list"),
    "forbidden_hashes": (list, "a list"),
}


def asset_problem(path: str, digest: str, manifest: dict[str, Any], licenses: Licenses) -> str | None:
    """Return why an asset is refused, or `None` when the manifest accepts it."""
    if digest in {str(value).lower() for value in manifest.get("forbidden_hashes") or []}:
        return "its checksum is on the forbidden list"
    entry = (manifest.get("files") or {}).get(path)
    if not isinstance(entry, dict):
        return f"it has no entry in {licenses.manifest}; add its license and checksum"
    if str(entry.get("sha256", "")).lower() != digest:
        return f"its checksum differs from the one in {licenses.manifest}; update the manifest or restore the file"
    license_name = str(entry.get("license", ""))
    if license_name not in (manifest.get("allowed_licenses") or []):
        return f'its license "{license_name}" is not on the allowed list'
    if licenses.forbidden.search(license_name):
        return f'its license "{license_name}" is forbidden even if listed as allowed'
    return None


def manifest_problem(manifest: object) -> str | None:
    """Return what is wrong with the shape of a manifest, or `None` when every rule can read it."""
    if not isinstance(manifest, dict):
        return "the manifest must be a mapping with allowed_licenses and files"
    for key, (shape, name) in _SHAPES.items():
        if not isinstance(manifest.get(key), shape | None):
            return f"`{key}` must be {name}"
    return None


def _load_manifest(context: Context) -> tuple[dict[str, Any] | None, list[Item]]:
    """Return the manifest, or None when assets cannot be judged, with the problem if that is one."""
    root, path = context.changes.root, context.config.licenses.manifest
    if path is None:
        return None, []
    if is_linked(root, path):
        return None, [Item(path, "the manifest is a link; commit the file itself")]
    if not (root / path).is_file():
        is_deleted = context.changes.status.get(path) == "D"
        return None, [Item(path, "the manifest was deleted; restore it")] if is_deleted else []
    try:
        manifest = read_yaml(root / path, {})
    except ConfigError as error:
        return None, [Item(path, f"the manifest cannot be read: {error}")]
    problem = manifest_problem(manifest)
    return (None, [Item(path, problem)]) if problem else (manifest, [])


def _asset_items(context: Context) -> list[Item]:
    licenses, root = context.config.licenses, context.changes.root
    manifest, problems = _load_manifest(context)
    if manifest is None:
        return problems
    for path in select(context.changes.status, licenses.asset_globs):
        if is_linked(root, path):
            problems.append(Item(path, "asset refused: it is a link; commit the file itself"))
        elif digest := file_sha256(long_form(root) / path):
            reason = asset_problem(path, digest, manifest, licenses)
            problems += [Item(path, f"asset refused: {reason}")] if reason else []
    return problems


def _notice_items(context: Context) -> list[Item]:
    licenses = context.config.licenses
    items = []
    for path in licenses.notice_files:
        for number, text in context.changes.added_lines(path):
            if licenses.forbidden.search(text) and not licenses.exempt.search(text):
                detail = f"forbidden license named without a permissive alternative: {text.strip()[:80]}"
                items.append(Item(path, detail, number))
    return items


def check(context: Context) -> list[Check]:
    return [rejecting("license_integrity", _asset_items(context) + _notice_items(context))]
