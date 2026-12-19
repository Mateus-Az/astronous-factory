"""Windows shells (`powershell`, `pwsh`, `cmd`) and Windows command rules for the guard.

Pure static parsing and classification: nothing runs, no files are read and no `sys.platform` check is needed.
"""

from __future__ import annotations

import base64
import binascii
import posixpath
import re
from collections.abc import Iterator, Mapping, Sequence

from astronous.safety.guard import winpaths
from astronous.safety.guard.context import Context
from astronous.safety.guard.model import RULE_PROCESS, RULE_REMOVAL, Violation
from astronous.safety.guard.shell import UNKNOWN, SimpleCommand

POWERSHELL_NAMES = frozenset({"powershell", "pwsh"})
CMD_NAMES = frozenset({"cmd"})
PS_EXECUTORS = frozenset({"iex", "invoke-expression"})

_PS_DOWNLOADERS = frozenset({"iwr", "invoke-webrequest", "irm", "invoke-restmethod", "curl", "wget"})
_PS_DOWNLOAD_METHODS = ("downloadstring", "downloaddata", "downloadfile")
_PS_VALUED_SHELL_OPTIONS = (
    "executionpolicy",
    "ep",
    "ex",
    "inputformat",
    "if",
    "outputformat",
    "of",
    "windowstyle",
    "w",
    "configurationname",
    "config",
    "settingsfile",
    "custompipename",
    "version",
    "v",
)
_PS_REMOVE_VALUED = ("filter", "include", "exclude", "credential", "erroraction", "ea", "outvariable")
_PS_PATH_OPTIONS = ("path", "literalpath", "lp")
_PS_FILE_OPTIONS = (*_PS_PATH_OPTIONS, "filepath")
_PS_WRITERS = frozenset(
    {
        *("set-content", "sc", "add-content", "ac", "clear-content", "clc"),
        *("out-file", "tee-object", "new-item", "ni", "export-csv", "epcsv", "export-clixml"),
        *("rename-item", "rni", "ren"),
    }
)
_PS_MOVERS = frozenset({"move-item", "mi", "move"})
_PS_COPIERS = _PS_MOVERS | {"copy-item", "cpi", "copy"}
_PS_VALUED = (
    *(*_PS_FILE_OPTIONS, "destination", "name", "value", "encoding", "itemtype", "target", "newname"),
    *("inputobject", "width", "delimiter", "stream", "credential", "filter", "include", "exclude"),
    *("erroraction", "ea", "outvariable", "ov"),
)
"""Options of the commands above that take the next word; the others are switches."""
_CMD_SWITCH = re.compile(r"(?i)/-?[a-z]")
_PS_BACKTICK_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
}

_CMD_RD_SWITCH = re.compile(r"(?i)^(?:/[sq])+$")
_CMD_DEL_SWITCH = re.compile(r"(?i)^(?:/[pfsq]|/a(?::[rshia+-]*)?)+$")
_DRIVE_ARG = re.compile(r"^[A-Za-z]:(?:[/\\].*)?$")
_PS_VAR_NAME = re.compile(r"(?:(?i:env):)?[A-Za-z_]\w*")
_PS_ASSIGNMENT = re.compile(r"^\$([A-Za-z_]\w*)$")
_CMD_VAR = re.compile(r"%([A-Za-z_][A-Za-z0-9_()-]*)%")
_WINDOWS_SYNTAX = re.compile(
    r"(?:[A-Za-z0-9]\^[A-Za-z0-9])"
    r"|(?:[A-Za-z0-9]`[A-Za-z0-9-])"
    r"|(?:%[A-Za-z_][A-Za-z0-9_()-]*%)"
    r"|(?:\$(?i:env):[A-Za-z_]\w*)"
    r"|(?:(?:^|[;&|\n])\s*\$[A-Za-z_]\w*\s*=)"
    r"|(?:\b(?i:iex|invoke-expression)\s*\()"
)


def extra_dialect(text: str, cwd: str | None) -> str | None:
    """Return `cmd` or `powershell` when `text` uses Windows syntax the POSIX scanner would misread.

    In a folder of Windows a backslash may separate folders, while the POSIX scanner drops it.
    """
    if not has_windows_syntax(text):
        is_here = "\\" in text and "<<" not in text and winpaths.is_windows_abs(cwd or "")
        return "powershell" if is_here else None
    if re.search(r"[A-Za-z0-9]\^[A-Za-z0-9]|%[A-Za-z_][A-Za-z0-9_()-]*%", text):
        return "cmd"
    return "powershell"


def has_windows_syntax(text: str) -> bool:
    """Tell whether `text` uses PowerShell or `cmd` syntax that the POSIX scanner would misread."""
    if "<<" in text:
        return False
    return _WINDOWS_SYNTAX.search(text) is not None


def powershell_script(args: Sequence[str], input_text: str | None) -> tuple[str | None, str | None]:
    """Return `(script, working_directory)` run by `powershell` or `pwsh`, or `(None, cwd)` if unreadable/file."""
    index = 0
    working_dir: str | None = None
    while index < len(args):
        word = args[index]
        if not word or word[0] not in ("-", "/"):
            return " ".join(args[index:]), working_dir
        flag, colon, attached = word[1:].partition(":")
        key = flag.casefold()
        if not key or key == "-":
            return " ".join(args[index + 1 :]) or None, working_dir
        if _is_encoded_option(key):
            encoded = attached if colon else (args[index + 1] if index + 1 < len(args) else "")
            return decode_encoded_command(encoded), working_dir
        if _is_prefix(key, "command"):
            script = attached if colon else " ".join(args[index + 1 :])
            return (input_text if script.strip() == "-" else script or None), working_dir
        if _is_prefix(key, "file"):
            return None, working_dir
        if _is_prefix(key, "workingdirectory") or key == "wd":
            working_dir = attached if colon else (args[index + 1] if index + 1 < len(args) else None)
            index += 1 if colon else 2
            continue
        takes_next = not colon and any(_is_prefix(key, option) for option in _PS_VALUED_SHELL_OPTIONS)
        index += 2 if takes_next else 1
    return input_text, working_dir


def decode_encoded_command(encoded: str) -> str | None:
    """Decode a PowerShell `-EncodedCommand` UTF-16LE Base64 payload, or return `None` when unreadable."""
    cleaned = "".join(encoded.split())
    if not cleaned or UNKNOWN in cleaned:
        return None
    padding = "=" * (-len(cleaned) % 4)
    try:
        raw = base64.b64decode(cleaned + padding, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) % 2:
        return None
    try:
        return raw.decode("utf-16-le").lstrip("\ufeff")
    except UnicodeDecodeError:
        return None


def cmd_script(args: Sequence[str]) -> str | None:
    """Return the command line given to `cmd /c` or `cmd /k`, or `None` when none is passed."""
    index = 0
    while index < len(args):
        word = args[index]
        lower = word.casefold()
        if lower in ("/c", "/k"):
            return " ".join(args[index + 1 :]) or None
        if lower.startswith(("/c", "/k")) and len(word) > 2:
            return " ".join((word[2:], *args[index + 1 :]))
        if word.startswith("/"):
            index += 1
            continue
        return None
    return None


def process_violation(
    name: str,
    args: Sequence[str],
    *,
    piped: bool,
    substitutions: Sequence[str],
    previous_words: Sequence[str],
    context: Context,
) -> Violation | None:
    """Flag Windows process killers (`Stop-Process`, `taskkill`) and download-and-execute (`iwr | iex`)."""
    if name in ("stop-process", "spps") or (name == "kill" and _looks_like_ps_kill(args, piped)):
        if piped or not _is_single_ps_pid(args):
            return context.violation(
                RULE_PROCESS,
                name,
                f"{name} without a single numeric process id can stop processes that are not yours",
            )
        return None
    if name == "taskkill":
        if not _is_single_taskkill_pid(args):
            return context.violation(
                RULE_PROCESS,
                "taskkill",
                "taskkill by image name, filter, or remote host can stop processes that are not yours",
            )
        return None
    if name in PS_EXECUTORS and _is_download_exec(args, piped, substitutions, previous_words):
        return context.violation(
            RULE_PROCESS,
            name,
            "piping or passing downloaded content to Invoke-Expression runs unreviewed code",
        )
    return None


def removal_command_violation(name: str, args: Sequence[str], context: Context) -> Violation | None:
    """Flag destructive Windows system commands (`reg delete`, `format`, `Format-Volume`)."""
    if name == "reg" and any(arg.casefold() == "delete" for arg in args[:1]):
        return context.violation(
            RULE_REMOVAL,
            "reg delete",
            "reg delete removes Windows registry keys outside the task's scope",
        )
    if name == "format-volume" or (name == "format" and _is_windows_format(args)):
        return context.violation(
            RULE_REMOVAL,
            "format",
            "format destroys the contents of a drive or volume",
        )
    return None


def removed_paths(name: str, args: Sequence[str]) -> list[str] | None:
    """Return paths removed by `Remove-Item`, `rd`, `del`, `erase`, or `rmdir /s`; `None` for non-Windows forms."""
    if name in ("remove-item", "ri"):
        return _ps_remove_targets(args)
    if name in _PS_MOVERS:
        return _ps_sources_and_destinations(args)[0]
    if name == "rd":
        return _cmd_or_ps_remove_targets(args, _CMD_RD_SWITCH)
    if name == "rmdir":
        if any(_CMD_RD_SWITCH.fullmatch(arg) for arg in args):
            return _cmd_or_ps_remove_targets(args, _CMD_RD_SWITCH)
        return None
    if name in ("del", "erase"):
        return _cmd_or_ps_remove_targets(args, _CMD_DEL_SWITCH)
    return None


def written_paths(name: str, args: Sequence[str]) -> list[str]:
    """Return the files a PowerShell or `cmd` command writes, copies, moves, renames or creates."""
    if name in _PS_WRITERS:
        return _ps_written(args)
    if name in _PS_COPIERS:
        return _ps_sources_and_destinations(args)[1]
    return _downloaded_files(name, args)


def _ps_written(args: Sequence[str]) -> list[str]:
    named, positional = _ps_arguments(args)
    paths = [value for option in _PS_FILE_OPTIONS for value in named.get(option, ())]
    if not paths and positional:
        paths = _split_commas(positional[0])
    names = named.get("name", [])
    return [
        posixpath.join(winpaths.to_slashes(path), name) for path in paths or ["."] for name in names
    ] or paths


def _ps_sources_and_destinations(args: Sequence[str]) -> tuple[list[str], list[str]]:
    named, positional = _ps_arguments([arg for arg in args if not _CMD_SWITCH.fullmatch(arg)])
    sources = [value for option in _PS_PATH_OPTIONS for value in named.get(option, ())]
    if not sources and positional:
        sources = _split_commas(positional.pop(0))
    targets = named.get("destination") or positional[:1]
    if not targets:
        return sources, []
    target = targets[0]
    is_folder = len(sources) > 1 or target in (".", "..") or target.endswith(("/", "\\"))
    if not is_folder:
        return sources, [target]
    folder = winpaths.to_slashes(target)
    return sources, [posixpath.join(folder, winpaths.basename(source)) for source in sources]


def _ps_arguments(args: Sequence[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Split the arguments of a PowerShell command in named values and the others. PowerShell accepts shortened names."""
    named: dict[str, list[str]] = {}
    positional = []
    index = 0
    while index < len(args):
        word = args[index]
        index += 1
        if not word.startswith("-"):
            positional.append(word)
            continue
        flag, colon, attached = word[1:].partition(":")
        option = next((name for name in _PS_VALUED if _is_prefix(flag.casefold(), name)), None)
        if option is None:
            continue
        value = attached if colon else (args[index] if index < len(args) else "")
        index += 0 if colon else 1
        named.setdefault(option, []).extend(_split_commas(value))
    return named, positional


def _downloaded_files(name: str, args: Sequence[str]) -> list[str]:
    if name not in ("iwr", "invoke-webrequest", "irm", "invoke-restmethod"):
        return []
    targets: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word.startswith("-"):
            flag, colon, attached = word[1:].partition(":")
            key = flag.casefold()
            if _is_prefix(key, "outfile") or key == "o":
                value = attached if colon else (args[index + 1] if index + 1 < len(args) else "")
                if value:
                    targets.append(value)
                index += 1 if colon else 2
                continue
        index += 1
    return targets


def windows_commands(text: str, environment: Mapping[str, str], dialect: str) -> Iterator[SimpleCommand]:
    """Split a PowerShell or `cmd` command line into simple commands lazily as `environment` evolves."""
    if dialect == "cmd":
        return _CmdScanner(text, environment).scan()
    return _PowerShellScanner(text, environment).scan()


def _is_prefix(key: str, full: str) -> bool:
    return bool(key) and full.startswith(key)


def _is_encoded_option(key: str) -> bool:
    return key in ("e", "ec") or (len(key) >= 3 and "encodedcommand".startswith(key))


def _looks_like_ps_kill(args: Sequence[str], piped: bool) -> bool:
    if piped:
        return True
    for arg in args:
        lower = arg.casefold()
        if lower.startswith(("-name", "-processname", "-force", "-inputobject", "-id")):
            return True
    return False


def _is_single_ps_pid(args: Sequence[str]) -> bool:
    pids: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word.startswith("-"):
            flag, colon, attached = word[1:].partition(":")
            key = flag.casefold()
            if _is_prefix(key, "id"):
                value = attached if colon else (args[index + 1] if index + 1 < len(args) else "")
                pids.append(value)
                index += 1 if colon else 2
                continue
            if _is_prefix(key, "name") or _is_prefix(key, "processname") or _is_prefix(key, "inputobject"):
                return False
            index += 1
            continue
        pids.append(word)
        index += 1
    return len(pids) == 1 and pids[0].isdigit() and int(pids[0]) > 0


def _is_single_taskkill_pid(args: Sequence[str]) -> bool:
    pids: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        lower = word.casefold()
        if lower in ("/im", "-im", "/fi", "-fi", "/s", "-s"):
            return False
        if lower.startswith(("/im:", "-im:", "/fi:", "-fi:", "/s:", "-s:")):
            return False
        if lower in ("/pid", "-pid"):
            value = args[index + 1] if index + 1 < len(args) else ""
            pids.append(value)
            index += 2
            continue
        if lower.startswith(("/pid:", "-pid:")):
            pids.append(word.split(":", 1)[1])
            index += 1
            continue
        if lower in ("/f", "-f", "/t", "-t"):
            index += 1
            continue
        return False
    return len(pids) == 1 and pids[0].isdigit() and int(pids[0]) > 0


def _is_download_exec(
    args: Sequence[str], piped: bool, substitutions: Sequence[str], previous_words: Sequence[str]
) -> bool:
    if piped and _words_download(previous_words):
        return True
    if any(_text_downloads(sub) for sub in substitutions):
        return True
    return any(_text_downloads(arg) for arg in args)


def _words_download(words: Sequence[str]) -> bool:
    if not words:
        return False
    if winpaths.command_name(words[0]) in _PS_DOWNLOADERS:
        return True
    joined = " ".join(words).casefold()
    return any(method in joined for method in _PS_DOWNLOAD_METHODS)


def _text_downloads(text: str) -> bool:
    lower = text.casefold()
    if any(method in lower for method in _PS_DOWNLOAD_METHODS):
        return True
    for command in _PowerShellScanner(text, {}).scan():
        if command.words and winpaths.command_name(command.words[0]) in _PS_DOWNLOADERS:
            return True
    return False


def _is_windows_format(args: Sequence[str]) -> bool:
    return any(
        _DRIVE_ARG.match(arg) is not None or arg.startswith("/") or arg.casefold().startswith("\\\\?\\volume")
        for arg in args
    )


def _ps_remove_targets(args: Sequence[str]) -> list[str]:
    targets: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word.startswith("-"):
            flag, colon, attached = word[1:].partition(":")
            key = flag.casefold()
            if any(_is_prefix(key, opt) for opt in _PS_PATH_OPTIONS):
                value = attached if colon else (args[index + 1] if index + 1 < len(args) else "")
                targets += _split_commas(value)
                index += 1 if colon else 2
                continue
            takes_next = not colon and any(_is_prefix(key, opt) for opt in _PS_REMOVE_VALUED)
            index += 2 if takes_next else 1
            continue
        targets += _split_commas(word)
        index += 1
    return targets


def _cmd_or_ps_remove_targets(args: Sequence[str], switch_pattern: re.Pattern[str]) -> list[str]:
    filtered = [arg for arg in args if not switch_pattern.fullmatch(arg)]
    return _ps_remove_targets(filtered)


def _split_commas(value: str) -> list[str]:
    return [piece.strip() for piece in value.split(",") if piece.strip()]


def _lookup_env(environment: Mapping[str, str], name: str) -> str:
    if name in environment:
        return environment[name]
    folded = name.casefold()
    for key, value in environment.items():
        if key.casefold() == folded:
            return value
    return UNKNOWN


class _PowerShellScanner:
    """Splits a PowerShell line into simple commands with backtick escapes, `$env:` and `(...)` expressions."""

    def __init__(self, text: str, environment: Mapping[str, str]) -> None:
        self.text = text
        self.environment = environment
        self.pos = 0
        self._commands: list[SimpleCommand] = []
        self._words: list[str] = []
        self._redirects: list[tuple[str, str]] = []
        self._substitutions: list[str] = []
        self._parts: list[str] = []
        self._in_word = False
        self._pending_redirect: str | None = None
        self._piped = False

    def scan(self) -> Iterator[SimpleCommand]:
        while self.pos < len(self.text):
            self._step()
            if self._commands:
                yield from self._take_commands()
        self._end_command()
        yield from self._take_commands()

    def _take_commands(self) -> list[SimpleCommand]:
        ready, self._commands = self._commands, []
        return ready

    def _step(self) -> None:
        char = self.text[self.pos]
        if char == "`":
            self._backtick()
        elif char == "'":
            self._single_quoted()
        elif char == '"':
            self._double_quoted()
        elif char == "$":
            self._dollar()
        else:
            self._step_unquoted(char)

    def _step_unquoted(self, char: str) -> None:
        if char == "#" and not self._in_word:
            end = self.text.find("\n", self.pos)
            self.pos = len(self.text) if end < 0 else end
        elif char in " \t\r":
            self._end_word()
            self.pos += 1
        elif (
            char == "&" and not self._in_word and not self._words and not self.text.startswith("&&", self.pos)
        ):
            self.pos += 1
        elif char == "(" and not self._in_word:
            self._parenthesized()
        elif char in ";&|\n":
            self._separator(char)
        elif char in "<>":
            self._redirect(char)
        elif char == "~" and self._is_tilde_start():
            self._tilde()
        else:
            self._add(char)
            self.pos += 1

    def _is_tilde_start(self) -> bool:
        return not self._in_word and self.text[self.pos + 1 : self.pos + 2] in ("", "/", "\\", " ", "\t")

    def _tilde(self) -> None:
        home = _lookup_env(self.environment, "HOME")
        if home == UNKNOWN:
            home = _lookup_env(self.environment, "USERPROFILE")
        self._add(home)
        self.pos += 1

    def _add(self, piece: str) -> None:
        self._parts.append(piece)
        self._in_word = True

    def _end_word(self) -> None:
        if self._in_word:
            word = "".join(self._parts)
            if self._pending_redirect:
                self._redirects.append((self._pending_redirect, word))
                self._pending_redirect = None
            else:
                self._words.append(word)
        self._parts, self._in_word = [], False

    def _end_command(self) -> None:
        self._end_word()
        if self._words or self._redirects or self._substitutions:
            self._commands.append(
                SimpleCommand(
                    tuple(self._words),
                    tuple(self._redirects),
                    tuple(self._substitutions),
                    piped=self._piped,
                )
            )
            self._piped = False
        self._words, self._redirects, self._substitutions, self._pending_redirect = [], [], [], None

    def _backtick(self) -> None:
        following = self.text[self.pos + 1 : self.pos + 2]
        if following and following != "\n":
            self._add(_PS_BACKTICK_ESCAPES.get(following, following))
        self.pos += 2

    def _single_quoted(self) -> None:
        self._in_word = True
        self.pos += 1
        while self.pos < len(self.text):
            if self.text[self.pos] == "'":
                if self.text[self.pos + 1 : self.pos + 2] == "'":
                    self._parts.append("'")
                    self.pos += 2
                    continue
                self.pos += 1
                return
            self._parts.append(self.text[self.pos])
            self.pos += 1

    def _double_quoted(self) -> None:
        self._in_word = True
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return
            if char == "`":
                self._backtick()
            elif char == "$":
                self._dollar()
            else:
                self._parts.append(char)
                self.pos += 1

    def _dollar(self) -> None:
        following = self.text[self.pos + 1 : self.pos + 2]
        if following == "(":
            end = _matching_paren(self.text, self.pos + 2)
            self._substitutions.append(self.text[self.pos + 2 : end])
            self._add(UNKNOWN)
            self.pos = end + 1
            return
        if following == "{":
            end = self.text.find("}", self.pos + 2)
            end = len(self.text) if end < 0 else end
            raw_name = self.text[self.pos + 2 : end]
            name = raw_name.split(":", 1)[-1] if ":" in raw_name else raw_name
            self._add(_lookup_env(self.environment, name))
            self.pos = end + 1
            return
        match = _PS_VAR_NAME.match(self.text, self.pos + 1)
        if match:
            raw_name = match.group()
            if not self._words and not self._in_word and self._is_assignment_ahead(match.end()):
                self._add(f"${raw_name}")
                self.pos = match.end()
                return
            name = raw_name.split(":", 1)[-1] if ":" in raw_name else raw_name
            self._add(_lookup_env(self.environment, name))
            self.pos = match.end()
            return
        self._add("$")
        self.pos += 1

    def _is_assignment_ahead(self, index: int) -> bool:
        cursor = index
        while cursor < len(self.text) and self.text[cursor] in " \t":
            cursor += 1
        return self.text[cursor : cursor + 1] == "=" and self.text[cursor : cursor + 2] != "=="

    def _parenthesized(self) -> None:
        end = _matching_paren(self.text, self.pos + 1)
        self._substitutions.append(self.text[self.pos + 1 : end])
        self._add(UNKNOWN)
        self.pos = end + 1

    def _separator(self, char: str) -> None:
        self._end_command()
        if self.text.startswith(("&&", "||"), self.pos):
            self.pos += 2
            return
        if char == "|":
            self._piped = True
        self.pos += 1

    def _redirect(self, char: str) -> None:
        if self._parts and "".join(self._parts) in ("1", "2", "3", "4", "5", "6", "*"):
            self._parts, self._in_word = [], False
        else:
            self._end_word()
        self.pos += 1
        if char == ">" and self.text[self.pos : self.pos + 1] == ">":
            self.pos += 1
        if self.text[self.pos : self.pos + 1] == "&":
            self.pos += 2
            return
        self._pending_redirect = char


class _CmdScanner:
    """Splits a `cmd.exe` line into simple commands with `^` escapes and `%VAR%` expansion."""

    def __init__(self, text: str, environment: Mapping[str, str]) -> None:
        self.text = text
        self.environment = environment
        self.pos = 0
        self._commands: list[SimpleCommand] = []
        self._words: list[str] = []
        self._redirects: list[tuple[str, str]] = []
        self._parts: list[str] = []
        self._in_word = False
        self._pending_redirect: str | None = None
        self._piped = False

    def scan(self) -> Iterator[SimpleCommand]:
        while self.pos < len(self.text):
            self._step()
            if self._commands:
                yield from self._take_commands()
        self._end_command()
        yield from self._take_commands()

    def _take_commands(self) -> list[SimpleCommand]:
        ready, self._commands = self._commands, []
        return ready

    def _step(self) -> None:
        char = self.text[self.pos]
        if char == "^":
            following = self.text[self.pos + 1 : self.pos + 2]
            if following and following != "\n":
                self._add(following)
            self.pos += 2
        elif char == '"':
            self._double_quoted()
        elif char == "%":
            self._percent()
        elif char in " \t\r":
            self._end_word()
            self.pos += 1
        elif char in "&|\n()":
            self._separator(char)
        elif char in "<>":
            self._redirect(char)
        else:
            self._add(char)
            self.pos += 1

    def _add(self, piece: str) -> None:
        self._parts.append(piece)
        self._in_word = True

    def _end_word(self) -> None:
        if self._in_word:
            word = "".join(self._parts)
            if self._pending_redirect:
                self._redirects.append((self._pending_redirect, word))
                self._pending_redirect = None
            else:
                self._words.append(word)
        self._parts, self._in_word = [], False

    def _end_command(self) -> None:
        self._end_word()
        if self._words or self._redirects:
            self._commands.append(
                SimpleCommand(tuple(self._words), tuple(self._redirects), piped=self._piped)
            )
            self._piped = False
        self._words, self._redirects, self._pending_redirect = [], [], None

    def _double_quoted(self) -> None:
        self._in_word = True
        self.pos += 1
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == '"':
                self.pos += 1
                return
            if char == "%":
                self._percent()
            else:
                self._parts.append(char)
                self.pos += 1

    def _percent(self) -> None:
        match = _CMD_VAR.match(self.text, self.pos)
        if match:
            self._add(_lookup_env(self.environment, match.group(1)))
            self.pos = match.end()
            return
        self._add("%")
        self.pos += 1

    def _separator(self, char: str) -> None:
        self._end_command()
        if self.text.startswith(("&&", "||"), self.pos):
            self.pos += 2
            return
        if char == "|":
            self._piped = True
        self.pos += 1

    def _redirect(self, char: str) -> None:
        if self._parts and "".join(self._parts).isdigit():
            self._parts, self._in_word = [], False
        else:
            self._end_word()
        self.pos += 1
        if char == ">" and self.text[self.pos : self.pos + 1] == ">":
            self.pos += 1
        if self.text[self.pos : self.pos + 1] == "&":
            self.pos += 2
            return
        self._pending_redirect = char


def _matching_paren(text: str, start: int) -> int:
    depth = 1
    quote = ""
    index = start
    while index < len(text):
        char = text[index]
        if quote:
            if char == "`" and quote == '"':
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text)


def ps_assignment(words: Sequence[str]) -> tuple[str, str] | None:
    """Return `(name, value)` for a PowerShell `$name = value` command, or `None`."""
    if len(words) < 3 or words[1] != "=":
        return None
    match = _PS_ASSIGNMENT.fullmatch(words[0])
    if match is None:
        return None
    return match.group(1), " ".join(words[2:])
