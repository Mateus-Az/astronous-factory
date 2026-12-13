"""Reads the capture folders of a batch into `SceneFacts`.

Layout, for each scene id: `<root>/<id>/log.txt` and `<root>/<id>/frames/frame-<number>.png` (or `.ppm`).
It reads and never writes; it does not judge what it finds.
"""

from pathlib import Path

from astronous.quality.visual_check.catalog import Catalog, Scene
from astronous.quality.visual_check.evaluate import SceneFacts
from astronous.quality.visual_check.images import Frame, ImageError, decode_image

_EXTENSIONS = ("png", "ppm")


def read_facts(catalog: Catalog, captures: Path, reference: Path | None = None) -> dict[str, SceneFacts]:
    """Collect the log, frame and reference frame of every scene in the catalog."""
    return {scene.id: _scene_facts(scene, captures, reference) for scene in catalog.scenes}


def find_frame(root: Path, scene: Scene) -> Path | None:
    for extension in _EXTENSIONS:
        candidate = root / scene.id / "frames" / f"frame-{scene.frame}.{extension}"
        if candidate.is_file():
            return candidate
    return None


def _scene_facts(scene: Scene, captures: Path, reference: Path | None) -> SceneFacts:
    log_path = captures / scene.id / "log.txt"
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else None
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


def _read_frame(path: Path) -> tuple[Frame | None, str | None]:
    try:
        return decode_image(path.read_bytes()), None
    except (ImageError, OSError) as error:
        return None, str(error)
