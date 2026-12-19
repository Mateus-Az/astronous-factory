"""Opens a rule or a skill in the person's editor, on a copy: the rulebook changes only when the result is valid."""

import shutil
import subprocess
import tempfile
from pathlib import Path

from astronous.common.commands import split_command, startable
from astronous.knowledge.rulebook import service
from astronous.knowledge.rulebook.folders import read_rulebook
from astronous.knowledge.rulebook.history import Author
from astronous.knowledge.rulebook.library import Rulebook
from astronous.knowledge.rulebook.model import RulebookError


def edit_by_hand(rulebook: Rulebook, name: str, editor: str, author: Author) -> str:
    """Open a copy in the person's editor; the rulebook changes only when the result is valid."""
    if not editor:
        raise RulebookError(
            "no editor is set; set $EDITOR, use the options of `edit`, or open the file itself"
        )
    key = _key_on_disk(rulebook, name)
    before = read_rulebook(rulebook.folder).items.get(key)
    path = service.main_file(key)
    if before is None:
        raise RulebookError(f"{key} cannot be opened here; look at {rulebook.folder / path}")
    drafts = rulebook.state / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    copy = Path(tempfile.mkdtemp(dir=drafts)) / Path(path).name
    copy.write_bytes(before[path])
    command = [*split_command(editor), str(copy)]
    if code := subprocess.run(startable(command, None, None), check=False).returncode:
        shutil.rmtree(copy.parent)
        raise RulebookError(f"the editor ended with {code}; nothing changed")
    written = copy.read_bytes()
    if written != before[path]:
        try:
            service.replace_text(rulebook, key, before, {**before, path: written}, author)
        except RulebookError as error:
            raise RulebookError(f"{error}\nnothing changed; your text is kept in {copy}") from error
    shutil.rmtree(copy.parent)
    return key if written != before[path] else ""


def _key_on_disk(rulebook: Rulebook, name: str) -> str:
    """Find an item by name even when its file has a problem, because that is when a person edits it."""
    items = read_rulebook(rulebook.folder).items
    found = [key for key in items if name in (key, key.partition("/")[2])]
    return found[0] if len(found) == 1 else rulebook.current().find(name).key
