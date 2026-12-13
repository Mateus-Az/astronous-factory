"""Behavior of the visual check: decoding, measures, catalog, plan, verdicts and the command line."""

import contextlib
import dataclasses
import functools
import io
import json
import random
import struct
import tempfile
import tracemalloc
import unittest
import zlib
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.quality.visual_check import cli, evaluate, facts, images, measures, plan, presence, report
from astronous.quality.visual_check.catalog import DEFAULT_CATALOG, Presence, load_catalog, parse_catalog
from astronous.quality.visual_check.evaluate import SceneFacts
from astronous.quality.visual_check.images import GRID_HEIGHT, GRID_WIDTH, Frame

GOOD_LOG = "ok\nvalidation summary: errors=0 warnings=2\n"
SIZE = (1920, 1080)


def frame_from(pixel_at, size=SIZE) -> Frame:
    pixels = tuple(pixel_at(x, y) for y in range(GRID_HEIGHT) for x in range(GRID_WIDTH))
    return Frame(size, pixels)


def scene_pixel(x, y):
    return ((x * 3) % 256, (y * 5) % 256, (x + y) % 256)


@functools.cache
def healthy(shift=0) -> Frame:
    return frame_from(lambda x, y: scene_pixel(x + shift, y))


def panel_texture(x, y):
    return (200 - (x % 2) * 60, 90, 220 - (y % 3) * 40)


def with_patch(base: Frame, box, paint) -> Frame:
    """Paint a rectangle of the grid, given as (left, top, right, bottom) fractions; `paint` is a pixel or a function."""
    left, top, right, bottom = (int(box[0] * GRID_WIDTH), int(box[1] * GRID_HEIGHT),
                                int(box[2] * GRID_WIDTH), int(box[3] * GRID_HEIGHT))  # fmt: skip
    pixels = list(base.pixels)
    for y in range(top, bottom):
        for x in range(left, right):
            pixels[y * GRID_WIDTH + x] = paint(x, y) if callable(paint) else paint
    return Frame(base.size, tuple(pixels))


def encode_png(width, height, rows, color=2, filter_kind=0, depth=8, interlace=0) -> bytes:
    """Build a PNG; `rows` are lists of raw sample bytes, filtered with one kind for every row."""
    channels = {0: 1, 2: 3, 6: 4}[color]
    out, prior = bytearray(), bytes(width * channels)
    for row in rows:
        out.append(filter_kind)
        out += _filter(filter_kind, bytes(row), prior, channels)
        prior = bytes(row)

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + b"\0\0\0\0"

    header = struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(out)))
        + chunk(b"IEND", b"")
    )


def _filter(kind, row, prior, step) -> bytes:
    result = bytearray()
    for x, value in enumerate(row):
        left = row[x - step] if x >= step else 0
        up = prior[x]
        corner = prior[x - step] if x >= step else 0
        if kind == 0:
            predicted = 0
        elif kind == 1:
            predicted = left
        elif kind == 2:
            predicted = up
        elif kind == 3:
            predicted = (left + up) // 2
        else:
            estimate = left + up - corner
            distances = (abs(estimate - left), abs(estimate - up), abs(estimate - corner))
            predicted = (left, up, corner)[distances.index(min(distances))]
        result.append((value - predicted) & 255)
    return bytes(result)


def striped_rows(width, height, channels):
    return [
        [(x * 7 + y * 13 + c * 29) % 256 for x in range(width) for c in range(channels)]
        for y in range(height)
    ]


class ImagesTest(unittest.TestCase):
    def test_every_png_row_filter_decodes_to_the_same_pixels(self) -> None:
        rows = striped_rows(24, 12, 3)
        frames = [images.decode_image(encode_png(24, 12, rows, filter_kind=kind)) for kind in range(5)]
        self.assertEqual(len({frame.pixels for frame in frames}), 1)
        first = frames[0].pixels[0]
        self.assertEqual(first, tuple(rows[0][:3]))

    def test_png_with_alpha_ignores_the_alpha_channel(self) -> None:
        rows = [[10, 20, 30, 99] * 4 for _ in range(4)]
        frame = images.decode_image(encode_png(4, 4, rows, color=6, filter_kind=4))
        self.assertEqual(frame.pixels[0], (10, 20, 30))

    def test_gray_png_becomes_equal_channels(self) -> None:
        rows = [[v] * 4 for v in (0, 50, 100, 150)]
        frame = images.decode_image(encode_png(4, 4, rows, color=0, filter_kind=1))
        self.assertEqual(frame.pixels[GRID_WIDTH * (GRID_HEIGHT - 1)], (150, 150, 150))

    def test_binary_ppm_decodes(self) -> None:
        data = b"P6\n2 2\n255\n" + bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 9, 9, 9])
        frame = images.decode_image(data)
        self.assertEqual(frame.size, (2, 2))
        self.assertEqual(frame.pixels[0], (255, 0, 0))
        self.assertEqual(frame.pixels[-1], (9, 9, 9))

    def test_sampling_grid_is_the_same_for_any_resolution(self) -> None:
        small = images.decode_image(encode_png(2, 2, [[255, 0, 0, 0, 255, 0], [0, 0, 255, 9, 9, 9]]))
        self.assertEqual(len(small.pixels), GRID_WIDTH * GRID_HEIGHT)
        self.assertEqual(small.pixels[GRID_WIDTH - 1], (0, 255, 0))
        self.assertEqual(small.pixels[GRID_WIDTH * (GRID_HEIGHT - 1)], (0, 0, 255))

    def test_unsupported_or_damaged_images_are_rejected_with_a_reason(self) -> None:
        good = encode_png(4, 4, striped_rows(4, 4, 3))
        bad_filter = HostileImagesTest.png_with(4, 4, bytes([9] + [0] * 12) * 4)
        short_payload = HostileImagesTest.png_with(4, 4, bytes(10))
        no_eof_stream = zlib.compress(bytes(4 * (4 * 3 + 1)))[:-4]
        no_eof = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I4sIIBBBBB4s", 13, b"IHDR", 4, 4, 8, 2, 0, 0, 0, b"\0\0\0\0")
            + struct.pack(">I4s", len(no_eof_stream), b"IDAT")
            + no_eof_stream
            + b"\0\0\0\0"
        )
        cases = {
            "interlaced": encode_png(4, 4, striped_rows(4, 4, 3), interlace=1),
            "16-bit": encode_png(4, 4, striped_rows(4, 4, 3), depth=16),
            "truncated": good[:30],
            "short png payload": short_payload,
            "missing zlib eof": no_eof,
            "unknown row filter": bad_filter,
            "zero width ppm": b"P6\n0 4\n255\n",
            "not an image": b"hello",
            "short ppm": b"P6\n4 4\n255\nabc",
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(images.ImageError):
                images.decode_image(data)


class HostileImagesTest(unittest.TestCase):
    @staticmethod
    def png_with(width: int, height: int, pixel_data: bytes) -> bytes:
        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + b"\0\0\0\0"

        header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixel_data))
            + chunk(b"IEND", b"")
        )

    def test_pixel_data_longer_than_the_header_says_is_refused_without_inflating_it_all(self) -> None:
        bomb = self.png_with(4, 4, bytes(4 * (4 * 3 + 1)) + bytes(8_000_000))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaisesRegex(images.ImageError, "longer than its header"):
            images.decode_image(bomb)
        self.assertLess(tracemalloc.get_traced_memory()[1], 3_000_000)

    def test_a_header_that_asks_for_gigabytes_is_refused(self) -> None:
        with self.assertRaisesRegex(images.ImageError, "more than"):
            images.decode_image(self.png_with(2**31, 2**31, b"x"))

    def test_a_ppm_with_an_absurd_number_of_digits_is_an_image_error_not_a_crash(self) -> None:
        with self.assertRaises(images.ImageError):
            images.decode_image(b"P6\n" + b"9" * 5000 + b" 1\n255\n")


class MeasuresTest(unittest.TestCase):
    sanity = measures.Sanity()

    def reason(self, frame: Frame):
        return measures.broken_reason(measures.radiometry(frame.pixels), self.sanity)

    def test_real_looking_frame_is_not_broken(self) -> None:
        self.assertIsNone(self.reason(healthy()))

    def test_black_white_and_flat_frames_are_named(self) -> None:
        self.assertEqual(self.reason(frame_from(lambda x, y: (0, 0, 0))), "black frame")
        self.assertEqual(self.reason(frame_from(lambda x, y: (255, 255, 255))), "blown-out frame")
        self.assertEqual(self.reason(frame_from(lambda x, y: (120, 80, 40))), "flat frame")

    def test_bright_frame_without_pure_white_points_is_still_blown_out(self) -> None:
        self.assertEqual(self.reason(frame_from(lambda x, y: (244 + x % 4,) * 3)), "blown-out frame")

    def test_mostly_white_frame_with_detail_is_blown_out(self) -> None:
        frame = frame_from(lambda x, y: (255, 255, 255) if x < GRID_WIDTH // 3 else (90 + x % 40, 80, 70))
        self.assertEqual(self.reason(frame), "blown-out frame")

    def test_black_frame_with_one_bright_pixel_is_still_black(self) -> None:
        frame = with_patch(frame_from(lambda x, y: (0, 0, 0)), (0, 0, 0.01, 0.01), (255, 255, 255))
        self.assertEqual(self.reason(frame), "black frame")

    def test_flat_frame_with_small_bright_speck_is_still_flat(self) -> None:
        frame = with_patch(frame_from(lambda x, y: (120, 120, 120)), (0, 0, 0.1, 0.1), (255, 255, 255))
        self.assertEqual(self.reason(frame), "flat frame")

    def test_region_covers_at_least_one_point(self) -> None:
        self.assertEqual(len(measures.region_indices((0.5, 0.5, 0.5, 0.5))), 1)
        self.assertEqual(len(measures.region_indices(None)), GRID_WIDTH * GRID_HEIGHT)

    def test_difference_counts_only_points_above_the_threshold(self) -> None:
        base = healthy()
        changed = with_patch(base, (0, 0, 0.5, 1), (1, 1, 1))
        every = measures.region_indices(None)
        _, percent = measures.difference(base.pixels, changed.pixels, every, 255)
        self.assertEqual(percent, 0)
        _, percent = measures.difference(base.pixels, base.pixels, every, 8)
        self.assertEqual(percent, 0)


class CatalogTest(unittest.TestCase):
    def test_packaged_default_loads_with_blocking_and_report_scenes(self) -> None:
        catalog = load_catalog()
        self.assertEqual([scene.mode for scene in catalog.scenes], ["block", "block", "block", "block"])
        self.assertTrue(catalog.scenes[3].presences)

    def test_unknown_key_is_refused_so_a_typo_cannot_hide_a_rule(self) -> None:
        raw = {"scenes": [{"id": "a", "presense": []}]}
        with self.assertRaisesRegex(ConfigError, "presense"):
            parse_catalog(raw)

    def test_duplicate_scene_id_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "twice"):
            parse_catalog({"scenes": [{"id": "a"}, {"id": "a"}]})

    def test_the_first_duplicate_scene_in_the_catalog_is_the_one_named(self) -> None:
        ids = [name for letter in "zyxwvutsrq" for name in (letter, letter)]
        with self.assertRaisesRegex(ConfigError, "scene id 'z' appears twice"):
            parse_catalog({"scenes": [{"id": name} for name in ids]})

    def test_a_scene_id_must_be_one_plain_folder_name(self) -> None:
        for name in ("../up", "a/b", "/abs", ".", ".."):
            with self.subTest(name), self.assertRaisesRegex(ConfigError, "plain folder name"):
                parse_catalog({"scenes": [{"id": name}]})

    def test_a_value_of_the_wrong_type_is_a_configuration_error_not_a_crash(self) -> None:
        bad = [
            {"scenes": [{"id": "a", "settings": ["x"]}]},
            {"scenes": [{"id": "a", "presences": 5}]},
            {"scenes": "a"},
            {"sanity": ["x"], "scenes": [{"id": "a"}]},
            {"all_on_file": 5, "scenes": [{"id": "a"}]},
            {"noise": True, "scenes": [{"id": "a"}]},
            {"frame": True, "scenes": [{"id": "a"}]},
        ]
        for raw in bad:
            with self.subTest(raw), self.assertRaises(ConfigError):
                parse_catalog(raw)

    def test_bad_mode_kind_box_and_target_are_refused(self) -> None:
        bad = [
            {"scenes": [{"id": "a", "mode": "maybe"}]},
            {"scenes": [{"id": "a", "presences": [{"name": "p", "kind": "glows"}]}]},
            {
                "scenes": [
                    {"id": "a", "presences": [{"name": "p", "kind": "region", "box": [0.5, 0, 0.2, 1]}]}
                ]
            },
            {
                "scenes": [
                    {"id": "a", "presences": [{"name": "p", "kind": "region", "box": [0, 0.8, 1, 0.2]}]}
                ]
            },
            {"scenes": [{"id": "a", "presences": [{"name": "p", "kind": "must_differ", "target": "zzz"}]}]},
            {"scenes": []},
            {"validation_pattern": "no group", "scenes": [{"id": "a"}]},
            {"exit_pattern": "no group", "scenes": [{"id": "a"}]},
        ]
        for raw in bad:
            with self.subTest(raw), self.assertRaises(ConfigError):
                parse_catalog(raw)

    def test_user_catalog_replaces_scenes_and_keeps_other_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mine.yaml"
            path.write_text("noise: 2\nscenes:\n  - {id: only}\n")
            catalog = load_catalog(path)
        self.assertEqual([scene.id for scene in catalog.scenes], ["only"])
        self.assertEqual(catalog.noise, 2.0)
        self.assertEqual(catalog.scenes[0].frame, 240)
        self.assertIn("errors", catalog.validation_pattern.groupindex)

    def test_scene_patterns_override_the_catalog_defaults(self) -> None:
        catalog = parse_catalog(
            {"frames": "{id}.png", "scenes": [{"id": "a", "log": "{id}.txt"}, {"id": "b"}]}
        )
        self.assertEqual(
            [(scene.frames, scene.log) for scene in catalog.scenes],
            [("{id}.png", "{id}.txt"), ("{id}.png", "{id}/log.txt")],
        )

    def test_stability_needs_a_run_and_only_known_keys_and_placeholders(self) -> None:
        bad = [
            {"scenes": [{"id": "a", "stability": {"count": 1}}]},
            {"scenes": [{"id": "a", "stability": {"count": 2, "extra": 1}}]},
            {"scenes": [{"id": "a", "stability": ["count"]}]},
            {"frames": "{id}.png", "scenes": [{"id": "a", "stability": {"count": 2}}]},
            {"log": "../{id}.log", "scenes": [{"id": "a"}]},
            {"frames": "{scene}.png", "scenes": [{"id": "a"}]},
        ]
        for raw in bad:
            with self.subTest(raw), self.assertRaises(ConfigError):
                parse_catalog(raw)

    def test_missing_catalog_file_is_a_configuration_error(self) -> None:
        with self.assertRaises(ConfigError):
            load_catalog(Path("/nonexistent/visual-check.yaml"))


class PlanTest(unittest.TestCase):
    def test_settings_file_skips_comments_and_adds_the_prefix_once(self) -> None:
        text = "# GLASS=1\n\nFOG=1\nAPP_BLOOM = on\nnot a setting\n"
        self.assertEqual(plan.parse_settings(text, "APP_"), {"APP_FOG": "1", "APP_BLOOM": "on"})

    def test_a_line_without_a_key_is_not_a_setting(self) -> None:
        self.assertEqual(plan.parse_settings("=1\n  = x\nFOG=1\n", "APP_"), {"APP_FOG": "1"})

    def test_all_on_scenes_get_the_settings_and_their_own_settings_win(self) -> None:
        catalog = load_catalog()
        result = plan.plan(catalog, "7", {"APP_FOG": "1", "APP_PANEL_MODEL": "v1"})
        by_id = {capture.id: capture for capture in result.captures}
        self.assertEqual(by_id["overview"].settings, {"APP_VALIDATION": "1"})
        self.assertEqual(by_id["new-panel"].settings["APP_FOG"], "1")
        self.assertEqual(by_id["new-panel"].settings["APP_PANEL_MODEL"], "v2")
        self.assertEqual(len(result.captures), len(catalog.scenes))

    def test_all_on_without_a_settings_file_says_how_to_fix_it(self) -> None:
        with self.assertRaisesRegex(ConfigError, "all_on_file"):
            plan.plan(load_catalog(), "7", None)


def clean_facts(**overrides) -> dict[str, SceneFacts]:
    """Facts for the default catalog where every scene is healthy and the panel is clearly drawn."""
    classic = healthy()
    everything = healthy(shift=3)
    panel = with_patch(everything, (0.6, 0.55, 1.0, 1.0), panel_texture)
    frames = {
        "overview": healthy(shift=5),
        "closeup": classic,
        "all-features": everything,
        "new-panel": panel,
    }
    result = {
        scene_id: SceneFacts(log=GOOD_LOG, image_path=f"{scene_id}.png", frame=frame)
        for scene_id, frame in frames.items()
    }
    result.update(overrides)
    return result


class EvaluateTest(unittest.TestCase):
    catalog = load_catalog()

    def run_batch(self, **overrides):
        return evaluate.evaluate(self.catalog, "1", clean_facts(**overrides))

    def scene(self, result, scene_id):
        return next(scene for scene in result.scenes if scene.id == scene_id)

    def test_clean_batch_passes(self) -> None:
        result = self.run_batch()
        self.assertEqual((result.verdict, result.exit_code), ("PASS", 0))
        self.assertEqual(result.missing, ())

    def test_validation_errors_fail_the_batch_and_are_totalled(self) -> None:
        bad = SceneFacts(log="validation summary: errors=1300000", image_path="x", frame=healthy())
        result = self.run_batch(**{"all-features": bad})
        self.assertEqual((result.verdict, result.exit_code), ("FAIL", 1))
        self.assertEqual(result.summary.validation_errors_total, 1300000)
        self.assertIn("validation_errors", self.scene(result, "all-features").problems[0])

    def test_log_without_validation_summary_is_environment_never_zero(self) -> None:
        silent = SceneFacts(log="started\nfinished\n", image_path="x", frame=healthy())
        result = self.run_batch(overview=silent)
        self.assertEqual((result.verdict, result.exit_code), ("ENVIRONMENT", 2))
        self.assertIsNone(self.scene(result, "overview").validation_errors)

    def test_missing_log_is_environment(self) -> None:
        result = self.run_batch(overview=SceneFacts(image_path="x", frame=healthy()))
        self.assertEqual(result.verdict, "ENVIRONMENT")

    def test_nonzero_process_exit_fails_even_with_clean_validation(self) -> None:
        crashed = SceneFacts(log=GOOD_LOG + "exit_code=139\n", image_path="x", frame=healthy())
        result = self.run_batch(overview=crashed)
        self.assertEqual(result.verdict, "FAIL")
        self.assertIn("process_failed", self.scene(result, "overview").problems[0])

    def test_missing_frame_is_environment_and_listed(self) -> None:
        result = self.run_batch(closeup=SceneFacts(log=GOOD_LOG))
        self.assertEqual(result.verdict, "ENVIRONMENT")
        self.assertEqual(result.missing, ("closeup",))

    def test_unreadable_frame_fails(self) -> None:
        broken = SceneFacts(log=GOOD_LOG, image_path="x", frame_error="PNG is truncated")
        result = self.run_batch(overview=broken)
        self.assertEqual(result.verdict, "FAIL")
        self.assertIn("truncated", self.scene(result, "overview").problems[0])

    def test_black_frame_fails_as_broken_image(self) -> None:
        black = SceneFacts(log=GOOD_LOG, image_path="x", frame=frame_from(lambda x, y: (0, 0, 0)))
        result = self.run_batch(overview=black)
        self.assertEqual(result.verdict, "FAIL")
        self.assertIn("broken_image: black frame", self.scene(result, "overview").problems)

    def test_failure_outranks_missing_data(self) -> None:
        crashed = SceneFacts(log=GOOD_LOG + "exit_code=1\n", image_path="x", frame=healthy())
        result = self.run_batch(overview=crashed, closeup=SceneFacts(log=GOOD_LOG))
        self.assertEqual(result.verdict, "FAIL")

    def test_panel_without_activity_in_its_region_fails_even_with_valid_image(self) -> None:
        for label, paint in (("dark", (4, 4, 4)), ("flat bright", (200, 90, 220))):
            with self.subTest(label):
                bad_corner = with_patch(healthy(shift=3), (0.6, 0.55, 1.0, 1.0), paint)
                result = self.run_batch(
                    **{"new-panel": SceneFacts(log=GOOD_LOG, image_path="x", frame=bad_corner)}
                )
                self.assertEqual(result.verdict, "FAIL")
                self.assertTrue(
                    any(
                        p.startswith("missing_expected: panel is drawn")
                        for p in self.scene(result, "new-panel").problems
                    )
                )

    def test_panel_identical_to_the_classic_one_fails(self) -> None:
        classic = clean_facts()["all-features"]
        same = SceneFacts(log=GOOD_LOG, image_path="x", frame=classic.frame)
        result = self.run_batch(**{"new-panel": same})
        self.assertTrue(
            any("differs from the classic" in problem for problem in self.scene(result, "new-panel").problems)
        )

    def test_report_mode_scene_warns_without_blocking(self) -> None:
        facts_ = clean_facts()
        same = SceneFacts(log=GOOD_LOG, image_path="x", frame=facts_["closeup"].frame)
        result = self.run_batch(**{"all-features": same})
        scene = self.scene(result, "all-features")
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual(scene.state, "warning")
        self.assertIn("all-on differs from default", scene.warnings[0])

    def test_report_mode_scene_never_turns_failures_into_a_verdict(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a", "mode": "report"}, {"id": "b"}]})
        facts_ = {
            "a": SceneFacts(log="validation summary: errors=5"),
            "b": SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy()),
        }
        result = evaluate.evaluate(catalog, "1", facts_)
        self.assertEqual(result.verdict, "PASS")
        self.assertEqual((result.scenes[0].state, result.scenes[0].problems), ("warning", ()))
        self.assertEqual((result.required, result.missing), (("b",), ()))
        self.assertEqual(result.summary.validation_errors_total, 5)

    def test_reference_triage_ignores_noise_and_flags_change(self) -> None:
        catalog = parse_catalog({"noise": 0.5, "scenes": [{"id": "a"}]})
        base = healthy()
        noisy = frame_from(lambda x, y: tuple(min(255, c + (x + y) % 2) for c in scene_pixel(x, y)))
        local_defect = with_patch(
            base,
            (0.0, 0.0, 0.05, 0.1),
            lambda x, y: tuple(c + 30 if c < 200 else c - 30 for c in scene_pixel(x, y)),
        )
        for frame, triage in ((noisy, "same"), (healthy(shift=40), "changed"), (local_defect, "changed")):
            with self.subTest(triage):
                item = SceneFacts(log=GOOD_LOG, image_path="x", frame=frame, reference=base)
                result = evaluate.evaluate(catalog, "1", {"a": item})
                self.assertEqual(result.scenes[0].comparison.triage, triage)

    def test_resolution_change_against_reference_fails(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a"}]})
        item = SceneFacts(
            log=GOOD_LOG,
            image_path="x",
            frame=healthy(),
            reference=dataclasses.replace(healthy(), size=(1280, 720)),
        )
        result = evaluate.evaluate(catalog, "1", {"a": item})
        self.assertEqual(result.verdict, "FAIL")
        self.assertIn("resolution", result.scenes[0].problems[0])

    def test_unreadable_reference_only_warns(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a"}]})
        item = SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy(), reference_error="damaged")
        result = evaluate.evaluate(catalog, "1", {"a": item})
        self.assertEqual((result.verdict, result.scenes[0].state), ("PASS", "warning"))

    def test_option_that_should_be_off_must_stay_within_noise(self) -> None:
        catalog = parse_catalog(
            {
                "noise": 0.5,
                "scenes": [{"id": "a", "presences": [{"name": "off means off", "kind": "must_match"}]}],
            }
        )
        base = healthy()
        local_defect = with_patch(
            base,
            (0.0, 0.0, 0.05, 0.1),
            lambda x, y: tuple(c + 30 if c < 200 else c - 30 for c in scene_pixel(x, y)),
        )
        for label, frame, verdict in (
            ("identical", base, "PASS"),
            ("large patch", with_patch(base, (0.2, 0.2, 0.6, 0.6), (250, 0, 0)), "FAIL"),
            ("small localized patch", local_defect, "FAIL"),
        ):
            with self.subTest(label):
                item = SceneFacts(log=GOOD_LOG, image_path="x", frame=frame, reference=base)
                result = evaluate.evaluate(catalog, "1", {"a": item})
                self.assertEqual(result.verdict, verdict)

    def test_report_mode_presence_with_missing_target_warns_instead_of_blocking(self) -> None:
        catalog = parse_catalog(
            {
                "scenes": [
                    {"id": "a", "mode": "report"},
                    {
                        "id": "b",
                        "presences": [
                            {"name": "vs a", "kind": "must_differ", "target": "a", "mode": "report"}
                        ],
                    },
                ]
            }
        )
        result = evaluate.evaluate(
            catalog, "1", {"b": SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy())}
        )
        self.assertEqual((result.verdict, self.scene(result, "b").state), ("PASS", "warning"))

    def test_missing_target_scene_blocks_but_missing_reference_only_warns(self) -> None:
        catalog = parse_catalog(
            {
                "scenes": [
                    {"id": "a", "presences": [{"name": "vs reference", "kind": "must_differ"}]},
                    {"id": "b", "presences": [{"name": "vs a", "kind": "must_differ", "target": "a"}]},
                ]
            }
        )
        first = SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy())
        second = SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy(shift=40))
        result = evaluate.evaluate(catalog, "1", {"a": first, "b": second})
        self.assertEqual([scene.state for scene in result.scenes], ["warning", "passed"])
        lonely = evaluate.evaluate(catalog, "1", {"b": second})
        self.assertEqual(lonely.verdict, "ENVIRONMENT")

    def test_missing_target_of_a_blocking_rule_is_a_gap_even_when_the_target_only_reports(self) -> None:
        catalog = parse_catalog(
            {
                "scenes": [
                    {"id": "a", "mode": "report"},
                    {"id": "b", "presences": [{"name": "vs a", "kind": "must_differ", "target": "a"}]},
                ]
            }
        )
        item = SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy())
        result = evaluate.evaluate(catalog, "1", {"b": item})
        self.assertEqual(result.verdict, "ENVIRONMENT")

    def test_a_still_sequence_passes_stability_and_per_frame_noise_fails(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a", "stability": {"count": 4, "baseline": 1.0}}]})

        def moving(x, y, number):
            return ((x * 7 + number * 31) % 256, (y * 11 + number * 17) % 256, (x + y + number * 23) % 256)

        still = tuple(evaluate.SequenceFrame(number, healthy(), None) for number in (241, 242, 243))
        noisy = tuple(
            evaluate.SequenceFrame(
                number, frame_from(lambda x, y, n=number: moving(x, y, n)), None
            )
            for number in (241, 242, 243)
        )
        for label, frames, verdict in (("still", still, "PASS"), ("per-frame noise", noisy, "FAIL")):
            with self.subTest(label):
                item = SceneFacts(log=GOOD_LOG, image_path="x", frame=healthy(), sequence=frames)
                result = evaluate.evaluate(catalog, "1", {"a": item})
                self.assertEqual(result.verdict, verdict)
                self.assertEqual(result.scenes[0].stability.pairs, 3)
                if verdict == "FAIL":
                    self.assertIn("unstable_sequence", result.scenes[0].problems[0])

    def test_a_missing_run_frame_asks_to_capture_again_and_an_unreadable_one_fails(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a", "stability": {"count": 3}}]})
        missing = SceneFacts(
            log=GOOD_LOG,
            image_path="x",
            frame=healthy(),
            sequence=(
                evaluate.SequenceFrame(241, None, None),
                evaluate.SequenceFrame(242, healthy(), None),
            ),
        )
        unreadable = SceneFacts(
            log=GOOD_LOG,
            image_path="x",
            frame=healthy(),
            sequence=(evaluate.SequenceFrame(241, None, "PNG is truncated"),),
        )
        self.assertEqual(evaluate.evaluate(catalog, "1", {"a": missing}).verdict, "ENVIRONMENT")
        self.assertEqual(evaluate.evaluate(catalog, "1", {"a": unreadable}).verdict, "FAIL")

    def test_same_facts_in_any_order_give_the_same_result(self) -> None:
        data = clean_facts(
            overview=SceneFacts(log="validation summary: errors=3", image_path="x", frame=healthy())
        )
        shuffled = dict(random.Random(4).sample(sorted(data.items()), len(data)))
        self.assertEqual(self.run_batch_from(data), self.run_batch_from(shuffled))

    def run_batch_from(self, data):
        return evaluate.evaluate(self.catalog, "1", data)


class PresenceTest(unittest.TestCase):
    def make(self, **values) -> Presence:
        defaults = {
            "name": "p", "kind": "region", "box": None, "target": None, "min_percent": 5.0, "lsb_threshold": 8,
            "min_luma": 0.1, "min_saturation": 0.0, "min_contrast": 0.0, "max_mean_difference": 0.0, "mode": None,
        }  # fmt: skip
        return Presence(**{**defaults, **values})

    def test_saturation_filter_ignores_gray_light(self) -> None:
        gray = frame_from(lambda x, y: (200, 200, 200))
        dark_red = frame_from(lambda x, y: (10, 0, 0))
        colored = frame_from(lambda x, y: (200, 40, 40))
        rule = self.make(min_saturation=0.5)
        self.assertFalse(presence.measure_presence(rule, gray, {}, None, 0.5).passed)
        self.assertFalse(presence.measure_presence(rule, dark_red, {}, None, 0.5).passed)
        self.assertTrue(presence.measure_presence(rule, colored, {}, None, 0.5).passed)

    def test_must_match_honors_configured_max_mean_difference(self) -> None:
        base = healthy()
        shifted = frame_from(lambda x, y: tuple(c + 3 if c < 252 else c - 3 for c in scene_pixel(x, y)))
        rule = self.make(kind="must_match", max_mean_difference=4.0)
        self.assertTrue(presence.measure_presence(rule, shifted, {}, base, 0.5).passed)

    def test_comparison_with_another_resolution_is_not_measurable(self) -> None:
        rule = self.make(kind="must_differ")
        other = Frame((640, 360), healthy().pixels)
        result = presence.measure_presence(rule, healthy(), {}, other, 0.5)
        self.assertIsNone(result.passed)


class FilesAndCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog_path = self.root / "catalog.yaml"
        self.catalog_path.write_text("scenes:\n  - {id: main-view, frame: 3}\n")
        self.environ = {"ASTRONOUS_HOME": str(self.root / "home")}

    def capture(self, folder: str, scene="main-view", log=GOOD_LOG, image=True) -> Path:
        base = self.root / folder / scene
        (base / "frames").mkdir(parents=True)
        (base / "log.txt").write_text(log)
        if image:
            (base / "frames" / "frame-3.png").write_bytes(
                encode_png(32, 18, striped_rows(32, 18, 3), filter_kind=4)
            )
        return self.root / folder

    def run_cli(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(list(arguments), self.environ)
        return code, output.getvalue()

    def test_reads_log_and_frame_of_each_scene_and_flags_what_is_missing(self) -> None:
        captures = self.capture("now")
        reference = self.root / "ref" / "main-view" / "frames"
        reference.mkdir(parents=True)
        (reference / "frame-3.ppm").write_bytes(b"P6\n2 2\n255\n" + bytes(12))
        found = facts.read_facts(load_catalog(self.catalog_path), captures, self.root / "ref")["main-view"]
        self.assertIsNotNone(found.frame)
        self.assertIsNotNone(found.reference)
        self.assertIn("errors=0", found.log)
        empty = facts.read_facts(load_catalog(self.catalog_path), self.root / "nothing")["main-view"]
        self.assertEqual((empty.log, empty.image_path, empty.frame), (None, None, None))

    def test_a_flat_layout_is_read_through_configuration_alone(self) -> None:
        self.catalog_path.write_text(
            'frames: "{id}.png"\nlog: "{id}.log"\nscenes:\n  - {id: main-view}\n'
        )
        shots = self.root / "shots"
        shots.mkdir()
        (shots / "main-view.log").write_text(GOOD_LOG)
        (shots / "main-view.png").write_bytes(encode_png(32, 18, striped_rows(32, 18, 3)))
        code, text = self.run_cli(
            "check", "--batch", "9", "--catalog", str(self.catalog_path), "--captures", str(shots)
        )
        self.assertEqual(code, 0)
        self.assertIn("PASS", text)

    def test_log_with_undecodable_bytes_is_still_read(self) -> None:
        captures = self.capture("now")
        (captures / "main-view" / "log.txt").write_bytes(b"\xff\xfe noise\nvalidation summary: errors=0\n")
        found = facts.read_facts(load_catalog(self.catalog_path), captures)["main-view"]
        self.assertIn("errors=0", found.log)

    def test_only_the_end_of_a_huge_log_is_read(self) -> None:
        folder = self.capture("tail", log="x" * 5000 + GOOD_LOG)
        with mock.patch.object(facts, "LOG_TAIL_BYTES", len(GOOD_LOG) + 10):
            collected = facts.read_facts(parse_catalog({"scenes": [{"id": "main-view", "frame": 3}]}), folder)
        log = collected["main-view"].log
        self.assertTrue(log is not None and log.endswith(GOOD_LOG) and len(log) == len(GOOD_LOG) + 10)

    def test_a_frame_file_above_the_size_limit_is_unreadable_not_loaded(self) -> None:
        folder = self.capture("big")
        with mock.patch.object(facts, "MAX_PIXEL_BYTES", 100):
            collected = facts.read_facts(parse_catalog({"scenes": [{"id": "main-view", "frame": 3}]}), folder)
        scene = collected["main-view"]
        self.assertIsNone(scene.frame)
        self.assertIn("larger than", scene.frame_error or "")

    def test_damaged_frame_keeps_the_reason(self) -> None:
        captures = self.capture("now")
        (captures / "main-view" / "frames" / "frame-3.png").write_bytes(b"\x89PNG\r\n\x1a\nxx")
        found = facts.read_facts(load_catalog(self.catalog_path), captures)["main-view"]
        self.assertIsNone(found.frame)
        self.assertIn("PNG", found.frame_error)

    def test_check_writes_results_and_returns_the_verdict_code(self) -> None:
        captures = self.capture("now", log="validation summary: errors=0")
        code, text = self.run_cli(
            "check", "--batch", "9", "--catalog", str(self.catalog_path), "--captures", str(captures)
        )
        written = self.root / "home" / "visual_check" / "9"
        self.assertEqual(json.loads((written / "visual_check.json").read_text())["batch"], "9")
        self.assertIn("Visual check of batch 9", (written / "visual_check.md").read_text())
        self.assertEqual(code, 1 if "FAIL" in text else 0)
        custom_out = self.root / "custom-out"
        self.run_cli(
            "check",
            "--batch",
            "9",
            "--catalog",
            str(self.catalog_path),
            "--captures",
            str(captures),
            "--out",
            str(custom_out),
        )
        self.assertEqual(json.loads((custom_out / "visual_check.json").read_text())["batch"], "9")

    def test_check_without_captures_asks_to_capture_again(self) -> None:
        code, text = self.run_cli(
            "check",
            "--batch",
            "9",
            "--catalog",
            str(self.catalog_path),
            "--captures",
            str(self.root / "none"),
        )
        self.assertEqual(code, 2)
        self.assertIn("ENVIRONMENT", text)

    def test_check_with_a_validation_error_exits_one(self) -> None:
        captures = self.capture("now", log="validation summary: errors=4")
        code, _ = self.run_cli(
            "check", "--batch", "9", "--catalog", str(self.catalog_path), "--captures", str(captures)
        )
        self.assertEqual(code, 1)

    def test_plan_prints_json_for_each_scene(self) -> None:
        self.catalog_path.write_text(
            "settings_prefix: APP_\nscenes:\n  - {id: main-view, frame: 3, all_on: true}\n"
        )
        all_on = self.root / "features.env"
        all_on.write_text("BLOOM=1\n")
        code, text = self.run_cli(
            "plan", "--batch", "4", "--catalog", str(self.catalog_path), "--all-on-file", str(all_on)
        )
        self.assertEqual(code, 0)
        capture = json.loads(text)["captures"][0]
        self.assertEqual((capture["id"], capture["settings"]), ("main-view", {"APP_BLOOM": "1"}))

    def test_batch_name_cannot_escape_the_results_folder(self) -> None:
        code, _ = self.run_cli("plan", "--batch", "../x", "--catalog", str(self.catalog_path))
        self.assertEqual(code, 3)

    def test_bad_catalog_exits_three_with_a_message(self) -> None:
        self.catalog_path.write_text("scenes: [{id: a, mode: maybe}]")
        code, _ = self.run_cli("plan", "--batch", "4", "--catalog", str(self.catalog_path))
        self.assertEqual(code, 3)

    def test_user_configuration_is_used_when_no_catalog_is_given(self) -> None:
        config = self.root / "home" / "config"
        config.mkdir(parents=True)
        (config / "visual_check.yaml").write_text("scenes: [{id: from-home}]")
        _, text = self.run_cli("plan", "--batch", "4")
        self.assertEqual(json.loads(text)["captures"][0]["id"], "from-home")


class ReportTest(unittest.TestCase):
    def test_text_has_at_most_25_lines_and_names_the_verdict(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": f"s{n}"} for n in range(40)]})
        result = evaluate.evaluate(catalog, "5", {})
        text = report.to_markdown(result)
        self.assertLessEqual(len(text.splitlines()), 25)
        self.assertIn("ENVIRONMENT", text.splitlines()[0])

    def test_a_failing_scene_beyond_the_line_limit_is_still_shown_first(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": f"s{n:02d}"} for n in range(40)]})
        broken = {"s39": SceneFacts(log="validation summary: errors=3\n")}
        text = report.to_markdown(evaluate.evaluate(catalog, "5", broken))
        lines = text.splitlines()
        self.assertLessEqual(len(lines), 25)
        self.assertIn("s39", lines[3])
        self.assertIn("failed", lines[3])
        self.assertRegex(lines[-1], r"^\.\.\. \d+ more scenes not shown")

    def test_nothing_is_said_about_hidden_scenes_when_all_fit(self) -> None:
        text = report.to_markdown(evaluate.evaluate(load_catalog(), "5", clean_facts()))
        self.assertNotIn("not shown", text)
        exact = parse_catalog({"scenes": [{"id": f"s{n:02d}"} for n in range(11)]})
        exact_facts = {f"s{n:02d}": SceneFacts(log=GOOD_LOG) for n in range(11)}
        exact_text = report.to_markdown(evaluate.evaluate(exact, "5", exact_facts))
        self.assertEqual(len(exact_text.splitlines()), 25)
        self.assertNotIn("not shown", exact_text)

    def test_dictionary_form_is_plain_data(self) -> None:
        result = evaluate.evaluate(load_catalog(), "5", clean_facts())
        data = report.to_dict(result, {"one": "a" * 40})
        self.assertEqual(json.loads(json.dumps(data))["verdict"], "PASS")
        self.assertEqual(list(data["required"]), [scene.id for scene in result.scenes])
        self.assertTrue(dataclasses.is_dataclass(result))
        self.assertTrue(DEFAULT_CATALOG.is_file())


class ReviewDefectTest(unittest.TestCase):
    def test_symlinks_escaping_captures_or_reference_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            outside = root / "outside"
            outside.mkdir()
            (outside / "log.txt").write_text(GOOD_LOG)
            (outside / "frame-3.png").write_bytes(encode_png(16, 16, striped_rows(16, 16, 3)))
            captures = root / "captures"
            scene_dir = captures / "main-view"
            (scene_dir / "frames").mkdir(parents=True)
            (scene_dir / "log.txt").symlink_to(outside / "log.txt")
            (scene_dir / "frames" / "frame-3.png").symlink_to(outside / "frame-3.png")
            ref_dir = root / "ref"
            (ref_dir / "main-view").mkdir(parents=True)
            (ref_dir / "main-view" / "frames").symlink_to(outside)

            catalog = parse_catalog({"scenes": [{"id": "main-view", "frame": 3}]})
            collected = facts.read_facts(catalog, captures, ref_dir)["main-view"]
            self.assertIsNone(collected.log)
            self.assertIsNone(collected.frame)
            self.assertIsNone(collected.image_path)
            self.assertIsNone(collected.reference)

    def test_later_validation_summary_with_errors_fails_even_after_clean_summary(self) -> None:
        catalog = parse_catalog({"scenes": [{"id": "a"}]})
        log = "validation summary: errors=0 warnings=1\nvalidation summary: errors=7 warnings=2\n"
        result = evaluate.evaluate(catalog, "1", {"a": SceneFacts(log=log, image_path="x", frame=healthy())})
        self.assertEqual((result.verdict, result.exit_code), ("FAIL", 1))
        self.assertEqual(result.scenes[0].validation_errors, 7)
        self.assertEqual(result.summary.validation_errors_total, 7)

    def test_truncated_png_chunk_or_missing_iend_is_rejected(self) -> None:
        good = encode_png(4, 4, striped_rows(4, 4, 3))
        cases = {
            "missing_iend": good[:-12],
            "truncated_iend": good[:-1],
            "truncated_trailing_chunk": good[:-12] + struct.pack(">I4s", 100, b"tEXt") + b"abc",
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(images.ImageError):
                images.decode_image(data)

    def test_zero_width_png_with_huge_height_is_refused_without_inflating(self) -> None:
        bomb = HostileImagesTest.png_with(0, 20_000_000, bytes(20_000_000))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaises(images.ImageError):
            images.decode_image(bomb)
        self.assertLess(tracemalloc.get_traced_memory()[1], 1_000_000)

    def test_nan_infinity_negative_and_unhashable_target_are_refused_in_catalog(self) -> None:
        bad = [
            {"sanity": {"min_mean_luma": float("nan")}, "scenes": [{"id": "a"}]},
            {"noise": float("inf"), "scenes": [{"id": "a"}]},
            {"noise": -1.0, "scenes": [{"id": "a"}]},
            {"frame": -1, "scenes": [{"id": "a"}]},
            {"scenes": [{"id": "a", "presences": [{"name": "p", "kind": "must_differ", "target": ["a"]}]}]},
        ]
        for raw in bad:
            with self.subTest(raw), self.assertRaises(ConfigError):
                parse_catalog(raw)

    def test_unreadable_log_does_not_crash_read_facts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scene_dir = root / "main-view"
            scene_dir.mkdir(parents=True)
            (scene_dir / "log.txt").write_text(GOOD_LOG)
            catalog = parse_catalog({"scenes": [{"id": "main-view", "frame": 3}]})
            with mock.patch.object(Path, "open", side_effect=PermissionError("denied")):
                collected = facts.read_facts(catalog, root)["main-view"]
            self.assertIsNone(collected.log)

    def test_edge_region_indices_stay_in_bounds_and_multiline_notes_keep_markdown_limit(self) -> None:
        edge = measures.region_indices((1.0, 1.0, 1.0, 1.0))
        self.assertEqual(len(edge), 1)
        self.assertLess(edge[0], GRID_WIDTH * GRID_HEIGHT)
        base = healthy()
        self.assertEqual(measures.difference(base.pixels, base.pixels, edge, 8), (0.0, 0.0))

        catalog = parse_catalog(
            {"scenes": [{"id": f"s{n}", "profile": "p\nline2\nline3"} for n in range(15)]}
        )
        result = evaluate.evaluate(catalog, "5", {})
        self.assertLessEqual(len(report.to_markdown(result).splitlines()), 25)


if __name__ == "__main__":
    unittest.main()
