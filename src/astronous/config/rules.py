"""Hands `rules.<module>` to the module that owns it, so a wrong setting stops the factory at the start, not at 3 a.m."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.config.problems import unknown
from astronous.config.reader import Reader
from astronous.engine.state.settings import Settings
from astronous.engine.state.settings import parse_settings as parse_state
from astronous.knowledge.lessons.settings import build_settings as parse_lessons
from astronous.knowledge.rulebook.settings import build_settings as parse_rulebook
from astronous.planning.context_pack.settings import build_settings as parse_context_pack
from astronous.planning.decomposer.settings import build_settings as parse_decomposer
from astronous.quality.collision.settings import build_settings as parse_collision
from astronous.quality.precheck.config import build_config as parse_precheck
from astronous.quality.visual_check.catalog import parse_catalog as parse_visual_check
from astronous.routing.model_policy.policy import BUNDLED_POLICY, Policy, parse_policy
from astronous.safety.cleanup.config import build_config as build_cleanup
from astronous.safety.guard.policy import build_policy as parse_guard


def parse_model_policy(overrides: Mapping[str, Any]) -> Policy:
    return parse_policy({**read_yaml(BUNDLED_POLICY), **overrides})


def parse_cleanup(overrides: Mapping[str, Any]) -> object:
    """Check the settings; the coordinator reads them again with its own home, which no check depends on."""
    return build_cleanup(overrides, Path())


PARSERS: Mapping[str, Callable[[Mapping[str, Any]], object]] = {
    "cleanup": parse_cleanup,
    "collision": parse_collision,
    "context_pack": parse_context_pack,
    "decomposer": parse_decomposer,
    "guard": parse_guard,
    "lessons": parse_lessons,
    "model_policy": parse_model_policy,
    "precheck": parse_precheck,
    "rulebook": parse_rulebook,
    "state": parse_state,
    "visual_check": parse_visual_check,
}
CHECKED_BY_THEIR_MODULE = (
    "loop_guard",
    "merge_train",
    "messaging",
    "metrics",
    "mutation",
    "output_digest",
    "roles",
    "secrets_gate",
    "usage",
)
"""Accepted as written: these modules check their settings only when they start, or need a path known only then."""


def parse_rules(section: Reader) -> dict[str, dict[str, Any]]:
    """Return the settings of each module as written, after its own parser accepted them."""
    rules = {}
    for module, entry in section.children():
        rules[module] = entry.plain()
        if module in PARSERS:
            _try(entry, PARSERS[module], rules[module])
        elif module not in CHECKED_BY_THEIR_MODULE:
            entry.refuse("", unknown("module", module, (*PARSERS, *CHECKED_BY_THEIR_MODULE)))
    return rules


def allowed_moves(rules: Mapping[str, Mapping[str, Any]]) -> Settings | None:
    """Return the moves the request state allows, or None when its settings are wrong."""
    try:
        return parse_state(rules.get("state", {}))
    except ConfigError:
        return None


def _try(entry: Reader, parse: Callable[[Mapping[str, Any]], object], overrides: Mapping[str, Any]) -> None:
    try:
        parse(overrides)
    except ConfigError as error:
        entry.refuse("", str(error))
