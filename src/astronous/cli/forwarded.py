"""Commands that belong to a module with its own options, help and exit codes. Only passes the arguments on.

A module is imported when its command is used, so `astronous status` does not pay for a web page or a sandbox.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import import_module


@dataclass(frozen=True)
class Forwarded:
    module: str
    summary: str
    leading: tuple[str, ...] = ()
    """Arguments that come before those of the person, when the module has several commands of its own."""

    def run(self, name: str, arguments: Sequence[str]) -> int:
        main: Callable[..., int] = import_module(f"astronous.{self.module}.cli").main
        given = [*self.leading, *arguments]
        # Only the rulebook prints examples with the name it was called by.
        return main(given, prog=f"astronous {name}") if self.module == _RULEBOOK else main(given)


_RULEBOOK = "knowledge.rulebook"
_ONBOARDING = "interface.onboarding"
FORWARDED = {
    "add": Forwarded(_ONBOARDING, "read a project and propose its configuration", ("add",)),
    "check": Forwarded(_ONBOARDING, "run the proposed commands of a project in a temporary copy", ("check",)),
    "cleanup": Forwarded("safety.cleanup", "list what is left over, and remove what is proven safe"),
    "collision": Forwarded("quality.collision", "find branches that change the same thing"),
    "doctor": Forwarded(_ONBOARDING, "check the installation", ("doctor",)),
    "evaluation": Forwarded("quality.evaluation", "compare two configurations on cases with a known answer"),
    "findings": Forwarded("quality.findings", "look at the proof of review findings"),
    "host": Forwarded("delivery.host", "issues in, pull requests out"),
    "lessons": Forwarded("knowledge.lessons", "short lessons from past failures"),
    "metrics": Forwarded("observability.metrics", "where time goes, and what slows the factory down"),
    "mutation": Forwarded("quality.mutation", "break the protected line and see if the test notices"),
    "notices": Forwarded("observability.notices", "tell people what waits for them"),
    "panel": Forwarded("interface.panel", "serve the web page of the factory"),
    "precheck": Forwarded("quality.precheck", "checks of seconds before a build of minutes"),
    "rules": Forwarded(_RULEBOOK, "what every agent has to follow, in your words"),
    "sandbox": Forwarded("safety.sandbox", "run a command with only what its task needs"),
    "signals": Forwarded("observability.signals", "turn facts from outside into requests"),
    "skills": Forwarded(_RULEBOOK, "what an agent can look up when it needs it"),
    "usage": Forwarded("routing.usage", "tokens, cost and the forecast of each quota"),
    "workspaces": Forwarded("execution.workspaces", "look at the prepared copies of a machine"),
}
