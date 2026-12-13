"""Decodes PNG and PPM frames into a fixed sampling grid, so later measures cost the same at any resolution.

It works on bytes it is given and needs no imaging library. It does not write images and does not resize smoothly.
"""

import re
import struct
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from astronous.common.errors import AstronousError

GRID_WIDTH = 480
GRID_HEIGHT = 270

Pixel = tuple[int, int, int]

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 6: 4}
_PPM_HEADER = re.compile(rb"P6\s+(\d{1,9})\s+(\d{1,9})\s+255\s")
# LIMIT: pixel data above this many bytes is refused so a damaged or hostile file cannot fill memory; raise it for 16K frames.
MAX_PIXEL_BYTES = 256 * 1024 * 1024


class ImageError(AstronousError):
    """A frame could not be decoded; the message names the unsupported or damaged part."""


@dataclass(frozen=True)
class Frame:
    """A frame sampled onto the fixed grid, remembering the size of the original."""

    size: tuple[int, int]
    pixels: tuple[Pixel, ...]


def decode_image(data: bytes) -> Frame:
    """Sample a PNG (8-bit gray, RGB or RGBA, not interlaced) or a binary PPM onto the grid.

    Raises:
        ImageError: The format is not supported or the data is damaged.
    """
    if data.startswith(_PNG_SIGNATURE):
        return _decode_png(data)
    if data.startswith(b"P6"):
        return _decode_ppm(data)
    raise ImageError("unknown image format; capture PNG or binary PPM (P6) frames")


def _decode_ppm(data: bytes) -> Frame:
    header = _PPM_HEADER.match(data)
    if header is None:
        raise ImageError("PPM header is not 'P6 <width> <height> 255' (comments are not supported)")
    width, height = int(header[1]), int(header[2])
    start, stride = header.end(), int(header[1]) * 3
    if len(data) - start < stride * height:
        raise ImageError("PPM data is shorter than its header says")
    rows = (data[start + y * stride : start + (y + 1) * stride] for y in range(height))
    return _frame_from_rows(width, height, 3, rows)


def _decode_png(data: bytes) -> Frame:
    header, compressed = _read_png_chunks(data)
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or color not in _PNG_CHANNELS or interlace:
        raise ImageError("PNG must be 8-bit gray, RGB or RGBA without interlacing")
    if width < 1 or height < 1:
        raise ImageError(f"PNG says its size is {width} by {height}")
    channels = _PNG_CHANNELS[color]
    stride = width * channels
    raw = _inflate(compressed, height * (stride + 1))
    return _frame_from_rows(width, height, channels, _unfiltered_rows(raw, stride, height, channels))


def _inflate(compressed: bytes, expected: int) -> bytes:
    if expected > MAX_PIXEL_BYTES:
        raise ImageError(f"PNG header asks for more than {MAX_PIXEL_BYTES} bytes of pixels")
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(compressed, expected + 1)
    except zlib.error as error:
        raise ImageError(f"PNG pixel data is damaged ({error})") from error
    if len(raw) > expected:
        raise ImageError("PNG pixel data is longer than its header says")
    if not inflater.eof:
        raise ImageError("PNG pixel data is damaged (incomplete or truncated stream)")
    if len(raw) < expected:
        raise ImageError("PNG pixel data is shorter than its header says")
    return raw


def _read_png_chunks(data: bytes) -> tuple[tuple[int, ...], bytes]:
    header: tuple[int, ...] | None = None
    parts: list[bytes] = []
    offset = len(_PNG_SIGNATURE)
    ended = False
    try:
        while offset < len(data) and not ended:
            length, kind = struct.unpack_from(">I4s", data, offset)
            if offset + 12 + length > len(data):
                raise ImageError("PNG is truncated: a chunk goes past the end of the file")
            body = data[offset + 8 : offset + 8 + length]
            offset += 12 + length
            ended = kind == b"IEND"
            if kind == b"IHDR":
                header = struct.unpack(">IIBBBBB", body)
            elif kind == b"IDAT":
                parts.append(body)
    except struct.error as error:
        raise ImageError("PNG is truncated or damaged") from error
    if not ended:
        raise ImageError("PNG is truncated: it has no end chunk")
    if header is None:
        raise ImageError("PNG has no header chunk")
    return header, b"".join(parts)


def _unfiltered_rows(raw: bytes, stride: int, height: int, step: int) -> Iterator[bytearray]:
    prior = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        unfilter = _FILTERS.get(raw[start])
        if unfilter is None:
            raise ImageError(f"PNG uses an unknown row filter ({raw[start]})")
        row = bytearray(raw[start + 1 : start + 1 + stride])
        unfilter(row, prior, step)
        yield row
        prior = row


def _no_filter(row: bytearray, prior: bytearray, step: int) -> None:
    """Rows are stored as they are."""


def _sub(row: bytearray, prior: bytearray, step: int) -> None:
    for x in range(step, len(row)):
        row[x] = (row[x] + row[x - step]) & 255


def _up(row: bytearray, prior: bytearray, step: int) -> None:
    for x in range(len(row)):
        row[x] = (row[x] + prior[x]) & 255


def _average(row: bytearray, prior: bytearray, step: int) -> None:
    for x in range(len(row)):
        left = row[x - step] if x >= step else 0
        row[x] = (row[x] + (left + prior[x]) // 2) & 255


def _paeth(row: bytearray, prior: bytearray, step: int) -> None:
    for x in range(len(row)):
        left = row[x - step] if x >= step else 0
        up = prior[x]
        corner = prior[x - step] if x >= step else 0
        estimate = left + up - corner
        distances = (abs(estimate - left), abs(estimate - up), abs(estimate - corner))
        nearest = (left, up, corner)[distances.index(min(distances))]
        row[x] = (row[x] + nearest) & 255


_FILTERS: dict[int, Callable[[bytearray, bytearray, int], None]] = {
    0: _no_filter,
    1: _sub,
    2: _up,
    3: _average,
    4: _paeth,
}


def _frame_from_rows(width: int, height: int, channels: int, rows: Iterable[bytes | bytearray]) -> Frame:
    if width < 1 or height < 1:
        raise ImageError("image has no pixels")
    columns = [x * width // GRID_WIDTH for x in range(GRID_WIDTH)]
    wanted = {y * height // GRID_HEIGHT for y in range(GRID_HEIGHT)}
    sampled = {y: _sample_row(row, columns, channels) for y, row in enumerate(rows) if y in wanted}
    pixels = tuple(pixel for y in range(GRID_HEIGHT) for pixel in sampled[y * height // GRID_HEIGHT])
    return Frame((width, height), pixels)


def _sample_row(row: bytes | bytearray, columns: list[int], channels: int) -> list[Pixel]:
    if channels == 1:
        return [(row[x], row[x], row[x]) for x in columns]
    return [(row[x * channels], row[x * channels + 1], row[x * channels + 2]) for x in columns]
