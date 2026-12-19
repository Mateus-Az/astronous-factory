"""Reads and validates the scene catalog: what to capture, and what must be visible in each capture.

It only parses configuration. Capturing, measuring and deciding live in other modules.
"""

import math
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from string import Formatter
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError
from astronous.common.names import problem_of
from astronous.quality.visual_check.measures import Box, Sanity

DEFAULT_CATALOG = Path(__file__).with_name("default_catalog.yaml")
DEFAULT_FRAMES = "{id}/frames/frame-{frame}.{ext}"
DEFAULT_LOG = "{id}/log.txt"
MODES = ("block", "report")
KINDS = ("region", "must_differ", "must_match")
_FRAME_FIELDS = frozenset({"id", "frame", "ext"})
_LOG_FIELDS = frozenset({"id", "frame"})

_DEFAULT_MIN_PERCENT = {"region": 5.0, "must_differ": 0.2, "must_match": 0.0}
_PRESENCE_KEYS = {
    "name", "kind", "box", "target", "min_percent", "lsb_threshold", "min_luma", "min_saturation",
    "min_contrast", "max_mean_difference", "mode",
}  # fmt: skip
_STABILITY_KEYS = {"count", "threshold", "baseline"}
_SCENE_KEYS = {
    "id", "profile", "scenario", "frame", "mode", "settings", "all_on", "frames", "log", "stability", "presences",
}  # fmt: skip
_CATALOG_KEYS = {
    "captures", "noise", "frame", "frames", "log", "validation_pattern", "exit_pattern", "all_on_file",
    "settings_prefix", "sanity", "scenes",
}  # fmt: skip


@dataclass(frozen=True)
class Presence:
    """Something that must be true of a scene's frame.

    `region`: the box holds lit, contrasted content. `must_differ`: the frame differs from `target` (another
    scene) or from the reference frame. `must_match`: it stays within noise of that comparison frame.
    """

    name: str
    kind: str
    box: Box | None
    target: str | None
    min_percent: float
    lsb_threshold: int
    min_luma: float
    min_saturation: float
    min_contrast: float
    max_mean_difference: float
    mode: str | None


@dataclass(frozen=True)
class Stability:
    """A run of consecutive frames that must not change between neighbours above its stored baseline.

    `count` frames start at the judged frame; `baseline` is the highest share of changed points, in percent, that
    an accepted run showed for this scene.
    """

    count: int
    threshold: int
    baseline: float


@dataclass(frozen=True)
class Scene:
    id: str
    profile: str
    scenario: str
    frame: int
    mode: str
    settings: Mapping[str, str]
    all_on: bool
    frames: str
    log: str
    stability: Stability | None
    presences: tuple[Presence, ...]


@dataclass(frozen=True)
class Catalog:
    captures: str
    """Folder of a project where its evidence gate leaves one folder per scene."""
    noise: float
    validation_pattern: re.Pattern[str]
    exit_pattern: re.Pattern[str]
    all_on_file: str | None
    settings_prefix: str
    sanity: Sanity
    scenes: tuple[Scene, ...]


def load_catalog(path: Path | None = None) -> Catalog:
    """Read a catalog file, or the packaged default when no path is given.

    Raises:
        ConfigError: The file is missing, malformed, has an unknown key or contradicts itself.
    """
    if path is None:
        return parse_catalog({})
    custom = files.read_yaml(path)
    if not isinstance(custom, dict):
        raise ConfigError(
            f"{path} must hold a mapping of catalog keys; see the packaged default_catalog.yaml"
        )
    return parse_catalog(custom)


def parse_catalog(raw: Mapping[str, Any]) -> Catalog:
    """Validate a catalog. Keys left out come from the packaged default; a given `scenes` replaces its scenes."""
    _only_known(raw, _CATALOG_KEYS, "catalog")
    merged = {**files.read_yaml(DEFAULT_CATALOG), **raw}
    frame = _integer(merged, "frame", 240, "catalog")
    frames = _path_pattern(merged, "frames", DEFAULT_FRAMES, _FRAME_FIELDS, "catalog")
    log = _path_pattern(merged, "log", DEFAULT_LOG, _LOG_FIELDS, "catalog")
    scenes = tuple(
        _scene(item, frame, frames, log, index)
        for index, item in enumerate(_list(merged, "scenes", "catalog"))
    )
    _check_scenes(scenes)
    return Catalog(
        captures=_folder_inside(merged, "captures"),
        noise=_number(merged, "noise", 0.5, "catalog"),
        validation_pattern=_pattern(merged, "validation_pattern", "errors"),
        exit_pattern=_pattern(merged, "exit_pattern", "code"),
        all_on_file=_optional_text(merged, "all_on_file", "catalog"),
        settings_prefix=str(merged.get("settings_prefix") or ""),
        sanity=_sanity(_mapping(merged, "sanity", "catalog")),
        scenes=scenes,
    )


def _check_scenes(scenes: tuple[Scene, ...]) -> None:
    if not scenes:
        raise ConfigError("the catalog has no scenes; add at least one under 'scenes'")
    counts = Counter(scene.id for scene in scenes)
    for scene_id, count in counts.items():
        if count > 1:
            raise ConfigError(
                f"scene id '{scene_id}' appears twice; ids name capture folders and must be unique"
            )
        if reason := problem_of(scene_id, counts):
            raise ConfigError(f"scene id '{scene_id}' cannot name a folder: it {reason}")
    for scene in scenes:
        if scene.stability is not None and "frame" not in pattern_fields(scene.frames):
            raise ConfigError(
                f"scene '{scene.id}' has a stability check but its frames pattern has no '{{frame}}' placeholder, "
                "so a run of frames cannot be found"
            )
        for presence in scene.presences:
            if presence.target is not None and presence.target not in counts:
                raise ConfigError(
                    f"presence '{presence.name}' of scene '{scene.id}' targets unknown scene '{presence.target}'"
                )


def _scene(raw: Any, default_frame: int, default_frames: str, default_log: str, index: int) -> Scene:
    where = f"scenes[{index}]"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a mapping with at least 'id'")
    _only_known(raw, _SCENE_KEYS, where)
    scene_id = _text(raw, "id", where)
    require_folder_name(scene_id, f"{where} id")
    where = f"scene '{scene_id}'"
    return Scene(
        id=scene_id,
        profile=str(raw.get("profile") or "default"),
        scenario=str(raw.get("scenario") or scene_id),
        frame=_integer(raw, "frame", default_frame, where),
        mode=_mode(raw.get("mode"), "block", where),
        settings={str(key): str(value) for key, value in _mapping(raw, "settings", where).items()},
        all_on=bool(raw.get("all_on", False)),
        frames=_path_pattern(raw, "frames", default_frames, _FRAME_FIELDS, where),
        log=_path_pattern(raw, "log", default_log, _LOG_FIELDS, where),
        stability=_stability(raw.get("stability"), where),
        presences=tuple(_presence(item, where) for item in _list(raw, "presences", where)),
    )


def _stability(raw: Any, where: str) -> Stability | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{where} needs a mapping for 'stability', got {raw!r}")
    _only_known(raw, _STABILITY_KEYS, f"stability of {where}")
    count = _integer(raw, "count", 3, f"stability of {where}")
    if count < 2:
        raise ConfigError(
            f"stability of {where} needs 'count' of 2 or more: a neighbour comparison needs two frames"
        )
    return Stability(
        count=count,
        threshold=_integer(raw, "threshold", 8, f"stability of {where}"),
        baseline=_number(raw, "baseline", 0.0, f"stability of {where}"),
    )


def _presence(raw: Any, scene_where: str) -> Presence:
    if not isinstance(raw, dict):
        raise ConfigError(f"a presence of {scene_where} must be a mapping with 'name' and 'kind'")
    _only_known(raw, _PRESENCE_KEYS, scene_where)
    name = _text(raw, "name", scene_where)
    where = f"presence '{name}' of {scene_where}"
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ConfigError(f"{where} has kind {kind!r}; use one of {', '.join(KINDS)}")
    mode = raw.get("mode")
    return Presence(
        name=name,
        kind=kind,
        box=_box(raw.get("box"), where),
        target=_optional_text(raw, "target", where),
        min_percent=_number(raw, "min_percent", _DEFAULT_MIN_PERCENT[kind], where),
        lsb_threshold=_integer(raw, "lsb_threshold", 8, where),
        min_luma=_number(raw, "min_luma", 0.1, where),
        min_saturation=_number(raw, "min_saturation", 0.0, where),
        min_contrast=_number(raw, "min_contrast", 0.0, where),
        max_mean_difference=_number(raw, "max_mean_difference", 0.0, where),
        mode=None if mode is None else _mode(mode, "block", where),
    )


def _box(raw: Any, where: str) -> Box | None:
    if raw is None:
        return None
    valid = (
        isinstance(raw, list) and len(raw) == 4 and all(_is_number(item) and 0 <= item <= 1 for item in raw)
    )
    if not valid or raw[0] >= raw[2] or raw[1] >= raw[3]:
        raise ConfigError(
            f"{where} has a bad box; use [left, top, right, bottom] from 0 to 1 with left < right and top < bottom"
        )
    return (float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3]))


def _sanity(raw: Mapping[str, Any]) -> Sanity:
    defaults = Sanity()
    _only_known(raw, set(vars(defaults)), "sanity")
    return Sanity(**{key: _number(raw, key, value, "sanity") for key, value in vars(defaults).items()})


def _pattern(raw: Mapping[str, Any], key: str, group: str) -> re.Pattern[str]:
    try:
        pattern = re.compile(raw[key], re.MULTILINE)
    except (KeyError, TypeError, re.error) as error:
        raise ConfigError(f"catalog key '{key}' must be a valid regular expression ({error!r})") from error
    if group not in pattern.groupindex:
        raise ConfigError(
            f"catalog key '{key}' must capture a group named '{group}', for example (?P<{group}>\\d+)"
        )
    return pattern


def _mode(value: Any, default: str, where: str) -> str:
    mode = default if value is None else value
    if mode not in MODES:
        raise ConfigError(f"{where} has mode {mode!r}; use 'block' or 'report'")
    return mode


def require_folder_name(name: str, what: str) -> None:
    """Refuse a name that is not one plain folder name, so it cannot point outside the folder that holds it.

    Raises:
        ConfigError: The name is empty, `.`, `..`, or holds a slash or a null character.
    """
    if not name or name in {".", ".."} or Path(name).name != name or "\0" in name:
        raise ConfigError(f"{what} {name!r} must be one plain folder name, without slashes")


def _list(raw: Mapping[str, Any], key: str, where: str) -> list[Any]:
    value = raw.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where} needs a list for '{key}', got {value!r}")
    return value


def _mapping(raw: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} needs a mapping for '{key}', got {value!r}")
    return value


def _optional_text(raw: Mapping[str, Any], key: str, where: str) -> str | None:
    value = raw.get(key)
    if value is not None and not isinstance(value, str):
        raise ConfigError(f"{where} needs a text for '{key}', got {value!r}")
    return value or None


def _folder_inside(raw: Mapping[str, Any], key: str) -> str:
    path = PurePosixPath(_optional_text(raw, key, "catalog") or "")
    if not path.parts or path.is_absolute() or ".." in path.parts:
        raise ConfigError(f"catalog needs a folder inside the project for '{key}', got {raw.get(key)!r}")
    return str(path)


def pattern_fields(pattern: str) -> frozenset[str]:
    """The `{name}` placeholders a path pattern uses; the catalog validates a pattern before it is formatted."""
    return frozenset(name for _, name, _, _ in Formatter().parse(pattern) if name is not None)


def _path_pattern(raw: Mapping[str, Any], key: str, default: str, allowed: frozenset[str], where: str) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} needs a non-empty text for '{key}', got {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise ConfigError(f"{where} key '{key}' must be a pattern inside the captures folder, got {value!r}")
    try:
        unknown = pattern_fields(value) - allowed
    except ValueError as error:
        raise ConfigError(f"{where} key '{key}' is not a valid path pattern ({error})") from error
    if unknown:
        raise ConfigError(
            f"{where} key '{key}' uses unknown placeholder(s) {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )
    return value


def _only_known(raw: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ConfigError(
            f"{where} has unknown key(s) {', '.join(map(str, unknown))}; allowed: {', '.join(sorted(allowed))}"
        )


def _text(raw: Mapping[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} needs a non-empty text '{key}'")
    return value


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _number(raw: Mapping[str, Any], key: str, default: float, where: str) -> float:
    value = raw.get(key, default)
    if not _is_number(value) or value < 0:
        raise ConfigError(f"{where} needs a number of 0 or more for '{key}', got {value!r}")
    return float(value)


def _integer(raw: Mapping[str, Any], key: str, default: int, where: str) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"{where} needs a whole number of 0 or more for '{key}', got {value!r}")
    return value
