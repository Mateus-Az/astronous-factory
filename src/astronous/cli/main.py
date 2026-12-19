"""Entry point of `astronous`: finds the command, gives it what it needs and prints the result.

Exit codes: 0 done, 1 refused (the reason goes to standard error), 2 wrong usage, 130 interrupted.
"""

import json
import sys
from collections.abc import Callable, Mapping, Sequence

from astronous.cli import local, remote
from astronous.cli.context import Answer, Context
from astronous.cli.forwarded import FORWARDED
from astronous.cli.parser import build_parser
from astronous.common.clock import system_clock
from astronous.common.errors import AstronousError
from astronous.common.paths import home
from astronous.config.platform import use_utf8_console

Command = Callable[[Context], Answer]

COMMANDS: Mapping[str, Command] = {
    "activate": remote.activate,
    "answer": remote.answer,
    "cancel": remote.cancel,
    "edit": remote.edit,
    "init": local.init,
    "note": remote.note,
    "pause": remote.pause,
    "prompt": remote.prompt,
    "questions": remote.questions,
    "reload": remote.reload,
    "replay": remote.replay,
    "resume": remote.resume,
    "simulate": local.simulate,
    "start": local.start,
    "status": remote.status,
    "submit": remote.submit,
    "validate": local.validate,
    "why": remote.why,
    "worker": local.worker,
}


def main(argv: Sequence[str] | None = None) -> int:
    use_utf8_console()
    given = list(sys.argv[1:] if argv is None else argv)
    if given and given[0] in FORWARDED:
        return FORWARDED[given[0]].run(given[0], given[1:])
    options = build_parser().parse_args(given)
    try:
        answer = COMMANDS[options.command](Context(home(), options, system_clock))
        print(json.dumps(answer.data, ensure_ascii=False, indent=2) if options.json else answer.text)
    except AstronousError as error:
        print(error, file=sys.stderr)
        return 1
    except BrokenPipeError:
        # The reader, such as `head`, had enough. Closing here keeps Python from complaining at exit.
        sys.stderr.close()
    except KeyboardInterrupt:
        return 130
    return 0
