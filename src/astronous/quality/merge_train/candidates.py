"""Reads the list of delivered branches. Whoever tracks the requests writes it; nothing here changes it."""

from collections import Counter
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.quality.merge_train.model import Candidate


def read_candidates(path: Path) -> tuple[Candidate, ...]:
    """Read a JSON or YAML list of candidates.

    Raises:
        ConfigError: The file is absent or malformed. It is never read as empty: branches that left the list
            are withdrawn from their batch.
    """
    entries = read_yaml(path)
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ConfigError(f"{path} must hold a list of candidates; write [] when nothing was delivered")
    candidates = tuple(Candidate.from_dict(entry) for entry in entries)
    repeated = [name for name, count in Counter(item.id for item in candidates).items() if count > 1]
    if repeated:
        raise ConfigError(f"{path} lists {', '.join(repeated)} more than once; keep the last delivery only")
    return candidates
