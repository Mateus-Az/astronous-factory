"""Entry point of `astronous`: finds the command, gives it what it needs and prints the result.

Exit codes: 0 done, 1 refused (the reason goes to standard error), 2 wrong usage, 130 interrupted.
"""

import errno
import json
import sys
from collections.abc import Callable, Mapping, Sequence

from astronous.cli import local, remote
from astronous.cli.context import Answer, Context
from astronous.cli.forwarded import FORWARDED
from astronous.cli.parser import build_parser
from astronous.common.clock import system_clock
from astronous.common.console import IS_WINDOWS, prepare_console
from astronous.common.errors import AstronousError
from astronous.common.paths import home

Command = Callable[[Context], Answer]

COMMANDS: Mapping[str, Command] = {
    "activate": remote.activate,
    "answer": remote.answer,
    "cancel": remote.cancel,
    "edit": remote.edit,
    "hold": remote.hold,
    "init": local.init,
    "note": remote.note,
    "pause": remote.pause,
    "prompt": remote.prompt,
    "questions": remote.questions,
    "release": remote.release,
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
    prepare_console()
    given = list(sys.argv[1:] if argv is None else argv)
    if given and given[0] in FORWARDED:
        return FORWARDED[given[0]].run(given[0], given[1:])
    options = build_parser().parse_args(given)
    try:
        answer = COMMANDS[options.command](Context(home(), options, system_clock))
        _print(json.dumps(answer.data, ensure_ascii=False, indent=2) if options.json else answer.text)
    except AstronousError as error:
        print(error, file=sys.stderr)
        return 1
    except BrokenPipeError:
        # The reader, such as `head`, had enough. Closing here keeps Python from complaining at exit.
        sys.stderr.close()
    except KeyboardInterrupt:
        return 130
    return 0


def _print(text: str) -> None:
    """Print now, so that a reader who left is noticed here. Windows reports that as a wrong argument.

    Raises:
        BrokenPipeError: Nobody reads the output any more.
    """
    try:
        print(text, flush=True)
    except OSError as error:
        if IS_WINDOWS and error.errno == errno.EINVAL:
            raise BrokenPipeError(error.errno, "nobody reads the output") from error
        raise
