"""Convert approved photographs into the sizes and formats the page uses.

Writes `src/media/<name>-<width>.{avif,webp}`. It does not decide which photographs are approved: name them on the command line.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

WIDTHS = (800, 1600, 2560, 3840)
QUALITY = {"avif": 52, "webp": 74}
MEDIA = Path(__file__).resolve().parent.parent / "src" / "media"


def export(original: Path) -> None:
    """Write every size of one photograph, never larger than the original."""
    with Image.open(original) as opened:
        photograph = opened.convert("RGB")
    for width in (width for width in WIDTHS if width <= photograph.width):
        height = round(photograph.height * width / photograph.width)
        resized = photograph.resize((width, height), Image.Resampling.LANCZOS)
        for extension, quality in QUALITY.items():
            resized.save(MEDIA / f"{original.stem}-{width}.{extension}", quality=quality)


def main(arguments: list[str]) -> int:
    if len(arguments) < 2:
        print("usage: optimize_images.py <folder> <name> [<name> ...]", file=sys.stderr)
        return 64
    folder, *names = arguments
    for name in names:
        export(Path(folder) / f"{name}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
