#!/usr/bin/env python3
"""Groups commit subjects (`type(scope): summary`, one per line) into sections of release notes."""

import re
import sys
from pathlib import Path

SECTIONS = {"feat": "New", "fix": "Fixed", "perf": "Faster"}


def main() -> None:
    groups: dict[str, list[str]] = {title: [] for title in SECTIONS.values()}
    for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
        found = re.match(r"(\w+)(?:\([^)]*\))?!?: (.+)", line)
        if found and found[1] in SECTIONS:
            groups[SECTIONS[found[1]]].append(found[2])
    for title, lines in groups.items():
        if lines:
            print(f"## {title}\n", *(f"- {line}" for line in lines), "", sep="\n")


if __name__ == "__main__":
    main()
