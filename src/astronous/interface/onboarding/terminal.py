"""The person's side of the conversation: where text goes and where answers come from. Replaced by a fake in tests."""

import sys
from dataclasses import dataclass, field
from typing import TextIO


@dataclass
class Terminal:
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)
    stdin: TextIO = field(default_factory=lambda: sys.stdin)
    allow_questions: bool = True

    @property
    def interactive(self) -> bool:
        return self.allow_questions and self.stdin.isatty()

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def warn(self, text: str) -> None:
        print(text, file=self.err)

    def ask(self, prompt: str) -> str | None:
        """Read one answer; `None` when there is no one to answer or the person gave an empty line."""
        self.out.write(prompt + " ")
        self.out.flush()
        line = self.stdin.readline()
        return line.strip() or None

    def confirm(self, prompt: str) -> bool:
        return (self.ask(f"{prompt} [y/N]") or "").lower() in ("y", "yes")
