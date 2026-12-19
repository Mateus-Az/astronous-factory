"""Why the coordinator says no, in the form the API returns."""

from astronous.common.errors import AstronousError


class RefusalError(AstronousError):
    """A request that is not carried out. Nothing was written."""

    def __init__(self, status: int, code: str, message: str, fix: str = "") -> None:
        super().__init__(f"{message}. {fix}" if fix else message)
        self.status = status
        self.code = code
        self.message = message
        self.fix = fix


class StorageError(AstronousError):
    """The database cannot write now, for example because the disk is full. No command of the group took effect."""


def invalid(message: str, fix: str = "") -> RefusalError:
    return RefusalError(400, "invalid", message, fix)


def not_found(what: str) -> RefusalError:
    return RefusalError(404, "not_found", f"{what} does not exist")
