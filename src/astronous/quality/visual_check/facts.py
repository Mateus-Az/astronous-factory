"""Reads the capture folders of a batch into `SceneFacts`.

Each scene names its `frames` and `log` as patterns under the captures folder, with `{id}`, `{frame}` and, for frames,
`{ext}`: the default is `<id>/frames/frame-<number>.png` (or `.ppm`) and `<id>/log.txt`. A scene with `stability` also
reads the frames that follow the judged one. It reads and never writes; it does not judge what it finds.
"""

import os
from pathlib import Path

from astronous.quality.visual_check.catalog import Catalog, Scene, pattern_fields
from astronous.quality.visual_check.evaluate import SceneFacts, SequenceFrame
from astronous.quality.visual_check.images import MAX_PIXEL_BYTES, Frame, ImageError, decode_image

_EXTENSIONS = ("png", "ppm")
# LIMIT: only the last bytes of a log are read, where the summary and the exit code are printed; make it a catalog key
# if a project prints its validation summary first.
LOG_TAIL_BYTES = 8 * 1024 * 1024


def read_facts(catalog: Catalog, captures: Path, reference: Path | None = None) -> dict[str, SceneFacts]:
    """Collect the log, frame and reference frame of every scene in the catalog."""
    return {scene.id: _scene_facts(scene, captures, reference) for scene in catalog.scenes}


def find_frame(root: Path, scene: Scene, number: int | None = None) -> Path | None:
    """Find the frame of a scene, or the frame `number` of its stability run."""
    wanted = scene.frame if number is None else number
    for extension in _extensions(scene.frames):
        candidate = root / scene.frames.format(id=scene.id, frame=wanted, ext=extension)
        if _is_inside_file(root, candidate):
            return candidate
    return None


def _extensions(pattern: str) -> tuple[str, ...]:
    return _EXTENSIONS if "ext" in pattern_fields(pattern) else ("",)


def _is_inside_file(root: Path, path: Path) -> bool:
    """A regular file that stays under `root` once every link is followed: a link must not lead a check elsewhere."""
    return path.is_file() and path.resolve().is_relative_to(root.resolve())


def _scene_facts(scene: Scene, captures: Path, reference: Path | None) -> SceneFacts:
    log_path = captures / scene.log.format(id=scene.id, frame=scene.frame, ext="")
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
        sequence=_read_sequence(captures, scene),
    )


def _read_sequence(captures: Path, scene: Scene) -> tuple[SequenceFrame, ...]:
    if scene.stability is None:
        return ()
    numbers = range(scene.frame + 1, scene.frame + scene.stability.count)
    return tuple(_sequence_frame(captures, scene, number) for number in numbers)


def _sequence_frame(root: Path, scene: Scene, number: int) -> SequenceFrame:
    path = find_frame(root, scene, number)
    if path is None:
        return SequenceFrame(number, None, None)
    frame, error = _read_frame(path)
    return SequenceFrame(number, frame, error)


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
