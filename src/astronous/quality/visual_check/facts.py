"""Reads the capture folders of a batch into `SceneFacts`.

Layout, for each scene id: `<root>/<id>/log.txt` and `<root>/<id>/frames/frame-<number>.png` (or `.ppm`).
It reads and never writes; it does not judge what it finds.
"""

import os
from pathlib import Path

from astronous.quality.visual_check.catalog import Catalog, Scene
from astronous.quality.visual_check.evaluate import SceneFacts
from astronous.quality.visual_check.images import MAX_PIXEL_BYTES, Frame, ImageError, decode_image

_EXTENSIONS = ("png", "ppm")
# LIMIT: only the last bytes of a log are read, where the summary and the exit code are printed; make it a catalog key
# if a project prints its validation summary first.
LOG_TAIL_BYTES = 8 * 1024 * 1024


def read_facts(catalog: Catalog, captures: Path, reference: Path | None = None) -> dict[str, SceneFacts]:
    """Collect the log, frame and reference frame of every scene in the catalog."""
    return {scene.id: _scene_facts(scene, captures, reference) for scene in catalog.scenes}


def find_frame(root: Path, scene: Scene) -> Path | None:
    for extension in _EXTENSIONS:
        candidate = root / scene.id / "frames" / f"frame-{scene.frame}.{extension}"
        if _is_inside_file(root, candidate):
            return candidate
    return None


def _is_inside_file(root: Path, path: Path) -> bool:
    """A regular file that stays under `root` once every link is followed: a link must not lead a check elsewhere."""
    return path.is_file() and path.resolve().is_relative_to(root.resolve())


def _scene_facts(scene: Scene, captures: Path, reference: Path | None) -> SceneFacts:
    log_path = captures / scene.id / "log.txt"
    log = _read_log(log_path) if _is_inside_file(captures, log_path) else None
    image = find_frame(captures, scene)
    frame, frame_error = _read_frame(image) if image else (None, None)
    reference_image = find_frame(reference, scene) if reference else None
    earlier, earlier_error = _read_frame(reference_image) if reference_image else (None, None)
    return SceneFacts(
        log=log,
        image_path=str(image) if image else None,
        frame=frame,
        frame_error=frame_error,
        reference=earlier,
        reference_error=earlier_error,
    )


def _read_log(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - LOG_TAIL_BYTES))
            return stream.read().decode("utf-8", "replace")
    except OSError:
        return None


def _read_frame(path: Path) -> tuple[Frame | None, str | None]:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_PIXEL_BYTES + 1)
        if len(data) > MAX_PIXEL_BYTES:
            raise ImageError(f"file is larger than {MAX_PIXEL_BYTES} bytes")
        return decode_image(data), None
    except (ImageError, OSError) as error:
        return None, str(error)
