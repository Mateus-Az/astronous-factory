"""A read from a pipe that stops waiting, on both systems, and tells silence from the end."""

import os
import unittest
from typing import IO

from astronous.common.pipes import read_within


class ReadWithinTest(unittest.TestCase):
    def setUp(self) -> None:
        reading, writing = os.pipe()
        self.reader: IO[bytes] = os.fdopen(reading, "rb")
        self.writer: IO[bytes] = os.fdopen(writing, "wb", buffering=0)
        self.addCleanup(self.reader.close)
        self.addCleanup(self.writer.close)

    def test_silence_ends_the_wait_and_is_not_the_end(self) -> None:
        self.assertIsNone(read_within(self.reader, 0.02, 100))

    def test_what_was_written_comes_in_pieces_no_larger_than_asked(self) -> None:
        self.writer.write(b"abcdef")
        self.assertEqual(read_within(self.reader, 5, 4), b"abcd")
        self.assertEqual(read_within(self.reader, 5, 4), b"ef")

    def test_the_end_is_told_once_every_writer_closed(self) -> None:
        self.writer.write(b"last")
        self.writer.close()
        self.assertEqual(read_within(self.reader, 5, 100), b"last")
        self.assertEqual(read_within(self.reader, 5, 100), b"")
