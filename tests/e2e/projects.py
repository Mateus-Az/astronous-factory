"""Three small projects, written to disk at test time, and the configuration each one needs.

They are ordinary programs with their own tests; nothing in them knows that a factory exists.
"""

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

Json = dict[str, Any]
PYTHON = [sys.executable, "-B"]


@dataclass(frozen=True)
class Sample:
    name: str
    files: Mapping[str, str]
    gates: Json
    roles: Mapping[str, str]
    """Job of the flow to the gate that answers it."""


WEB_SITE = Sample(
    name="web-shop",
    files={
        "pages/home.html": "<h1>Web shop</h1>\n<p>Everything for the garden.</p>\n",
        "pages/about.html": "<h1>About us</h1>\n<p>Three people and a greenhouse.</p>\n",
        "build.py": """\
from pathlib import Path


def build(pages: Path, target: Path) -> list[str]:
    names = sorted(page.stem for page in pages.glob("*.html"))
    menu = " ".join(f'<a href="{name}.html">{name}</a>' for name in names)
    target.mkdir(exist_ok=True)
    for name in names:
        body = (pages / f"{name}.html").read_text()
        if "<h1>" not in body:
            raise SystemExit(f"pages/{name}.html has no heading")
        (target / f"{name}.html").write_text(f"<!doctype html><nav>{menu}</nav>{body}")
    return names


if __name__ == "__main__":
    print("built", *build(Path("pages"), Path("dist")))
""",
        "test_site.py": """\
import re
import unittest
from pathlib import Path

from build import build


class SiteTest(unittest.TestCase):
    def test_every_link_leads_to_a_page(self) -> None:
        names = build(Path("pages"), Path("dist"))
        for name in names:
            links = re.findall(r'href="([^"]+)"', Path("dist", f"{name}.html").read_text())
            for link in links:
                self.assertTrue(Path("dist", link).is_file(), link)
""",
        "capture.py": """\
import re
import sys
import textwrap
from pathlib import Path

from build import build

WIDTHS = {"desktop": 80, "phone": 24}
variant = sys.argv[1]
folder = Path("captures", variant)
folder.mkdir(parents=True, exist_ok=True)
for name in build(Path("pages"), Path("dist")):
    words = re.sub("<[^>]+>", " ", Path("dist", f"{name}.html").read_text())
    (folder / f"{name}.txt").write_text(textwrap.fill(words, WIDTHS[variant]))
""",
        ".gitignore": "dist/\ncaptures/\n__pycache__/\n",
    },
    gates={
        "site-fast": {"steps": {"build": [*PYTHON, "build.py"]}},
        "site-full": {"steps": {"unit": [*PYTHON, "-m", "unittest", "test_site"]}},
        "site-pages": {
            "steps": {"capture": [*PYTHON, "capture.py", "{variant}"]},
            "variants": ["desktop", "phone"],
            "files": "captures/{variant}/*.txt",
        },
    },
    roles={"gate": "site-fast", "tests": "site-full", "evidence": "site-pages"},
)

LIBRARY = Sample(
    name="date-library",
    files={
        "dates.py": """\
def is_leap_year(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
""",
        "test_dates.py": """\
import unittest

from dates import is_leap_year


class LeapYearTest(unittest.TestCase):
    def test_a_century_is_a_leap_year_only_every_fourth_time(self) -> None:
        self.assertEqual([is_leap_year(year) for year in (1900, 2000, 2023, 2024)], [False, True, False, True])
""",
        "benchmark.py": """\
import json
import sys
from pathlib import Path

from dates import is_leap_year

report = Path(sys.argv[1])
report.parent.mkdir(exist_ok=True)
report.write_text(json.dumps({"leap_years": sum(map(is_leap_year, range(1, 4001)))}))
""",
        ".gitignore": "out/\n__pycache__/\n",
    },
    gates={
        "library-check": {"steps": {"unit": [*PYTHON, "-m", "unittest", "discover"]}},
        "library-report": {
            "steps": {"benchmark": [*PYTHON, "benchmark.py", "out/report.json"]},
            "variants": ["report"],
            "files": "out/report.json",
        },
    },
    roles={"gate": "library-check", "tests": "library-check", "evidence": "library-report"},
)

GAME = Sample(
    name="puzzle-game",
    files={
        "board.py": """\
TITLE = "Slide"


def slide(row: list[int]) -> list[int]:
    tiles = [tile for tile in row if tile]
    merged: list[int] = []
    while tiles:
        tile = tiles.pop(0)
        if tiles and tiles[0] == tile:
            tile += tiles.pop(0)
        merged.append(tile)
    return merged + [0] * (len(row) - len(merged))
""",
        "test_board.py": """\
import unittest

from board import slide


class SlideTest(unittest.TestCase):
    def test_equal_tiles_merge_once(self) -> None:
        self.assertEqual(slide([2, 2, 4, 0]), [4, 4, 0, 0])
        self.assertEqual(slide([0, 2, 0, 2]), [4, 0, 0, 0])
""",
        "scene.py": """\
import sys
from pathlib import Path

from board import TITLE, slide

SCENES = {"start": [2, 0, 2, 4], "full": [2, 2, 2, 2]}
row = slide(SCENES[sys.argv[1]])
squares = "".join(
    f'<rect x="{50 * place}" width="48" height="48" fill="rgb({255 - 8 * tile},200,120)"/>'
    for place, tile in enumerate(row)
)
folder = Path("shots", sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
(folder / "board.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="48"><title>{TITLE}</title>{squares}</svg>'
)
""",
        ".gitignore": "shots/\n__pycache__/\n",
    },
    gates={
        "game-fast": {"steps": {"unit": [*PYTHON, "-m", "unittest", "discover"]}},
        "game-scenes": {
            "steps": {"capture": [*PYTHON, "scene.py", "{variant}"]},
            "variants": ["start", "full"],
            "files": "shots/{variant}/*.svg",
        },
    },
    roles={"gate": "game-fast", "tests": "game-fast", "evidence": "game-scenes"},
)
