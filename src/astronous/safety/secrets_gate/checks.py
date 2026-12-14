"""Named filters that decide whether a regular expression match is a real value.

A rule in the configuration picks a filter by name. A filter sees the matched value and its whole line.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

CHECK_NAMES = ("live_value", "literal_value", "url_password", "email_address", "cpf_checksum")
Check = Callable[[str, str], bool]
CPF_DIGITS = 11


@dataclass(frozen=True)
class CheckPolicy:
    """What counts as a placeholder, an environment read or a reserved e-mail address."""

    placeholder: re.Pattern[str]
    environment_read: re.Pattern[str]
    """Code that reads the environment; it clears every value on its line."""

    environment_reference: re.Pattern[str]
    """A variable in place of a value, such as `${NAME}`; it clears only the value that contains it."""

    reserved_email_domains: frozenset[str]
    reserved_email_suffixes: tuple[str, ...]
    automated_email_names: frozenset[str]


class Checks:
    """The filters, bound to a policy and to the shortest literal that counts as a credential."""

    def __init__(self, policy: CheckPolicy, min_literal_length: int) -> None:
        self._policy = policy
        self._min_literal_length = min_literal_length

    def named(self, name: str) -> Check | None:
        """Return the filter called `name`; an empty name means every match counts."""
        if not name:
            return None
        return {
            "live_value": self.live_value,
            "literal_value": self.literal_value,
            "url_password": self.url_password,
            "email_address": self.email_address,
            "cpf_checksum": self.cpf_checksum,
        }[name]

    def live_value(self, value: str, _line: str) -> bool:
        """Anything that is not an explicit placeholder."""
        return not self._policy.placeholder.search(value)

    def literal_value(self, value: str, line: str) -> bool:
        """A long enough value with a letter and a digit, not read from the environment, not a placeholder."""
        return (
            len(value) >= self._min_literal_length
            and any(character.isdigit() for character in value)
            and any(character.isalpha() for character in value)
            and self._is_written_out(value, line)
        )

    def url_password(self, value: str, line: str) -> bool:
        """The password of `scheme://user:<password>@host` is not a placeholder and not a reference to the environment.

        An environment read elsewhere on the line does not count: `getenv("DB", "scheme://u:secret@h")` hardcodes a fallback.
        """
        return self.live_value(value, line) and not self._policy.environment_reference.search(value)

    def _is_written_out(self, value: str, line: str) -> bool:
        return (
            self.live_value(value, line)
            and not self._policy.environment_reference.search(value)
            and not self._policy.environment_read.search(line)
        )

    def email_address(self, value: str, _line: str) -> bool:
        """An address of a real mailbox: not reserved for examples, not a robot, not an image name such as a retina icon."""
        local, _, domain = value.lower().rpartition("@")
        return (
            domain not in self._policy.reserved_email_domains
            and local not in self._policy.automated_email_names
            and not domain.endswith(self._policy.reserved_email_suffixes)
        )

    def cpf_checksum(self, value: str, _line: str) -> bool:
        """An 11-digit Brazilian taxpayer number whose two check digits are right."""
        digits = [int(character) for character in value if character.isdigit()]
        if len(digits) != CPF_DIGITS or len(set(digits)) == 1:
            return False
        return all(_cpf_check_digit(digits, position) == digits[position] for position in (9, 10))


def _cpf_check_digit(digits: list[int], position: int) -> int:
    weighted = sum(
        digit * weight for digit, weight in zip(digits[:position], range(position + 1, 1, -1), strict=True)
    )
    return weighted * 10 % 11 % 10
