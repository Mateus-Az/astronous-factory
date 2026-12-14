"""What Git and the runner inherit from the process that started the train."""

import os

# Set inside a Git hook. They win over `git -C`, so a reset meant for a lane would hit the hook's repository.
_PLACE_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_PREFIX")
_STORAGE_VARIABLES = ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def child_environment() -> dict[str, str]:
    """Return the environment without the variables that tie Git to one repository."""
    tied = {*_PLACE_VARIABLES, *_STORAGE_VARIABLES}
    return {name: value for name, value in os.environ.items() if name not in tied}
