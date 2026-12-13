"""Turns the catalog into the list of captures to take for one batch.

It never runs the application or touches a machine; whoever captures reads the plan.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.quality.visual_check.catalog import Catalog


@dataclass(frozen=True)
class PlannedCapture:
    id: str
    profile: str
    scenario: str
    frame: int
    mode: str
    settings: Mapping[str, str]


@dataclass(frozen=True)
class Plan:
    batch: str
    captures: tuple[PlannedCapture, ...]


def parse_settings(text: str, prefix: str) -> dict[str, str]:
    """Read `KEY=VALUE` lines, skipping blanks and comments, and add the prefix to keys that lack it."""
    settings: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if not key:
            continue
        settings[key if key.startswith(prefix) else prefix + key] = value
    return settings


def read_settings_file(path: Path, prefix: str) -> dict[str, str]:
    try:
        return parse_settings(path.read_text(encoding="utf-8"), prefix)
    except OSError as error:
        raise ConfigError(
            f"cannot read the all-on settings file {path} ({error.strerror}); fix the path"
        ) from error


def plan(catalog: Catalog, batch: str, all_on: Mapping[str, str] | None) -> Plan:
    """List every capture. Settings of a scene win over the all-on settings it also asks for.

    Raises:
        ConfigError: A scene asks for all-on settings and none were given.
    """
    captures = []
    for scene in catalog.scenes:
        if scene.all_on and all_on is None:
            raise ConfigError(
                f"scene '{scene.id}' asks for all_on but no file is set; set 'all_on_file' in the catalog or pass --all-on-file"
            )
        settings = {**(all_on if scene.all_on and all_on else {}), **scene.settings}
        captures.append(
            PlannedCapture(scene.id, scene.profile, scene.scenario, scene.frame, scene.mode, settings)
        )
    return Plan(batch, tuple(captures))
