"""Licenses and checksums: assets against a manifest, and forbidden licenses named in notice files.

Why: a forbidden license or an altered file found after release costs far more than one found at the commit.
"""

from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.quality.precheck.config import Licenses
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.globs import select
from astronous.quality.precheck.model import Check, Item, rejecting
from astronous.quality.precheck.text import file_sha256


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


def _load_manifest(root: Path, licenses: Licenses) -> tuple[dict[str, Any], list[Item]]:
    if licenses.manifest is None or not (root / licenses.manifest).is_file():
        return {}, []
    try:
        manifest = read_yaml(root / licenses.manifest, {})
    except ConfigError as error:
        return {}, [Item(licenses.manifest, f"the manifest cannot be read: {error}")]
    if not isinstance(manifest, dict):
        return {}, [Item(licenses.manifest, "the manifest must be a mapping with allowed_licenses and files")]
    return manifest, []


def _asset_items(context: Context) -> list[Item]:
    licenses = context.config.licenses
    manifest, problems = _load_manifest(context.changes.root, licenses)
    if not manifest:
        return problems
    for path in select(context.changes.status, licenses.asset_globs):
        digest = file_sha256(context.changes.root / path)
        reason = asset_problem(path, digest, manifest, licenses) if digest else None
        if reason:
            problems.append(Item(path, f"asset refused: {reason}"))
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
