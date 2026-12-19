"""What the command line does when nobody reads it, and how it names this computer."""

import errno
import unittest
from unittest import mock

from astronous.cli import main as command_line
from astronous.config.sections import calling_address


class OutputTest(unittest.TestCase):
    def test_a_reader_that_left_is_one_error_on_every_system(self) -> None:
        for on_windows, number in ((True, errno.EINVAL), (False, errno.EPIPE)):
            with (
                self.subTest(on_windows=on_windows),
                mock.patch.object(command_line, "IS_WINDOWS", on_windows),
                mock.patch("builtins.print", side_effect=OSError(number, "gone")),
                self.assertRaises(BrokenPipeError),
            ):
                command_line._print("text")

    def test_another_error_of_the_output_stays_what_it_is(self) -> None:
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch("builtins.print", side_effect=full), self.assertRaises(OSError) as raised:
            command_line._print("text")
        self.assertIs(raised.exception, full)


class AddressTest(unittest.TestCase):
    def test_this_computer_is_called_by_its_number(self) -> None:
        called = [calling_address(host) for host in ("0.0.0.0", "localhost", "127.0.0.1", "machine-a")]
        self.assertEqual(called, ["127.0.0.1", "127.0.0.1", "127.0.0.1", "machine-a"])


if __name__ == "__main__":
    unittest.main()
