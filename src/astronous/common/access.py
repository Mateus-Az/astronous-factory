"""Who can reach a file: mode bits on POSIX, the access list on Windows, where the mode bits mean nothing.

It also knows how Windows refuses to touch a file that another program holds open. It does not read or write content.
"""

import sys
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

_ALLOW_TYPES = frozenset({0x0, 0x9})
"""Plain and conditional entries that grant; both start with the mask and the account."""
_OTHER_ALLOW_TYPES = frozenset({0x4, 0x5, 0xB})
"""Entries that grant in another layout. Files do not normally have them, so their account is not read."""
_INHERIT_ONLY = 0x8
_REACHING = 0x1 | 0x2 | 0x4 | 0x20 | 0x40000 | 0x80000 | 0x10000000 | 0x20000000 | 0x40000000 | 0x80000000
"""Read, write, append, execute, change the list, take ownership, and the four generic rights."""
_OWNER_RIGHTS = "S-1-3-4"
_SYSTEM = ("S-1-5-18", "S-1-5-32-544")
"""The system and the administrators, who like root can reach every file anyway."""
_UNKNOWN = "an unknown account"
_EVERYONE = "S-1-1-0"


@dataclass(frozen=True)
class Entry:
    """One line of a Windows access list."""

    kind: int
    flags: int
    mask: int
    account: str


def outsiders(entries: Iterable[Entry], owner: str, trusted: Collection[str]) -> tuple[str, ...]:
    """Return the accounts outside `trusted` that the list lets read or change the file, sorted."""
    found = set()
    for entry in entries:
        if entry.flags & _INHERIT_ONLY:
            continue
        if entry.kind in _OTHER_ALLOW_TYPES:
            found.add(_UNKNOWN)
        elif entry.kind in _ALLOW_TYPES and entry.mask & _REACHING:
            account = owner if entry.account == _OWNER_RIGHTS else entry.account
            if account not in trusted:
                found.add(account)
    return tuple(sorted(found))


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _FILE_OBJECT = 1
    _OWNER_AND_LIST = 0x1 | 0x4
    _LIST_AND_PROTECT = 0x4 | 0x80000000
    _TOKEN_QUERY = 0x8
    _TOKEN_USER = 1
    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _pointer = ctypes.POINTER(ctypes.c_void_p)
    _advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi.GetNamedSecurityInfoW.argtypes = (
        *(wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD),
        *(_pointer, _pointer, _pointer, _pointer, _pointer),
    )
    _advapi.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi.SetNamedSecurityInfoW.argtypes = (
        *(wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD),
        *(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
    )
    _advapi.GetAce.argtypes = (ctypes.c_void_p, wintypes.DWORD, _pointer)
    _advapi.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR))
    _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        *(wintypes.LPCWSTR, wintypes.DWORD, _pointer),
        ctypes.c_void_p,
    )
    _advapi.GetSecurityDescriptorDacl.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
        _pointer,
        ctypes.POINTER(wintypes.BOOL),
    )
    _advapi.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    _advapi.GetTokenInformation.argtypes = (
        *(wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel.LocalFree.argtypes = (ctypes.c_void_p,)

    class _AclHeader(ctypes.Structure):
        _fields_ = (
            ("revision", ctypes.c_ubyte),
            ("zero", ctypes.c_ubyte),
            ("size", wintypes.WORD),
            ("count", wintypes.WORD),
            ("zero_too", wintypes.WORD),
        )

    class _AllowEntry(ctypes.Structure):
        _fields_ = (
            ("kind", ctypes.c_ubyte),
            ("flags", ctypes.c_ubyte),
            ("size", wintypes.WORD),
            ("mask", wintypes.DWORD),
            ("account", wintypes.DWORD),  # the first of the bytes of the account
        )

    def remedy_if_exposed(path: Path) -> str:
        """Return the command that makes the file private; empty when no other account can reach it.

        Raises:
            OSError: The access list cannot be read.
        """
        others = _others(path)
        if not others:
            return ""
        removed = "".join(f" *{account}" for account in others if account != _UNKNOWN)
        command = f'icacls "{path}" /inheritance:r /grant:r *{_current_account()}:F'
        return f"{command} /remove:g{removed}" if removed else command

    def make_private(path: Path) -> None:
        """Let only this account, the system and the administrators reach the file.

        Raises:
            OSError: The access list cannot be written.
        """
        accounts = (_current_account(), *_SYSTEM)
        form = "D:P" + "".join(f"(A;;FA;;;{account})" for account in accounts)
        descriptor, listed = ctypes.c_void_p(), ctypes.c_void_p()
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        _require(_advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(form, 1, descriptor, None))
        try:
            _require(_advapi.GetSecurityDescriptorDacl(descriptor, present, listed, defaulted))
            _succeed(
                _advapi.SetNamedSecurityInfoW(
                    str(path), _FILE_OBJECT, _LIST_AND_PROTECT, None, None, listed, None
                )
            )
        finally:
            _kernel.LocalFree(descriptor)

    def held_by_another(error: OSError) -> bool:
        """Say whether Windows may have refused only because another program has the file open right now."""
        return isinstance(error, PermissionError)

    def _others(path: Path) -> tuple[str, ...]:
        owner, listed, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        _succeed(
            _advapi.GetNamedSecurityInfoW(
                str(path), _FILE_OBJECT, _OWNER_AND_LIST, owner, None, listed, None, descriptor
            )
        )
        try:
            if not listed:
                return (_EVERYONE,)  # A file without a list is open to all.
            owned_by = _text_of(owner.value or 0)
            trusted = (_current_account(), *_SYSTEM)
            return outsiders(_entries(listed), owned_by, trusted)
        finally:
            _kernel.LocalFree(descriptor)

    def _entries(listed: ctypes.c_void_p) -> list[Entry]:
        found = []
        for index in range(_AclHeader.from_address(listed.value or 0).count):
            address = ctypes.c_void_p()
            _require(_advapi.GetAce(listed, index, address))
            entry = _AllowEntry.from_address(address.value or 0)
            account = ""
            if entry.kind in _ALLOW_TYPES:
                account = _text_of((address.value or 0) + _AllowEntry.account.offset)
            found.append(Entry(entry.kind, entry.flags, entry.mask, account))
        return found

    def _text_of(account: int) -> str:
        text = wintypes.LPWSTR()
        _require(_advapi.ConvertSidToStringSidW(account, text))
        try:
            return str(text.value)
        finally:
            _kernel.LocalFree(text)

    def _current_account() -> str:
        token, size = wintypes.HANDLE(), wintypes.DWORD()
        _require(_advapi.OpenProcessToken(_kernel.GetCurrentProcess(), _TOKEN_QUERY, token))
        try:
            _advapi.GetTokenInformation(token, _TOKEN_USER, None, 0, size)
            answer = ctypes.create_string_buffer(size.value)
            _require(_advapi.GetTokenInformation(token, _TOKEN_USER, answer, size, size))
            return _text_of(ctypes.c_void_p.from_buffer(answer).value or 0)
        finally:
            _kernel.CloseHandle(token)

    def _require(succeeded: int) -> None:
        if not succeeded:
            raise ctypes.WinError(ctypes.get_last_error())

    def _succeed(code: int) -> None:
        if code:
            raise ctypes.WinError(code)

else:
    import stat

    def remedy_if_exposed(path: Path) -> str:
        """Return the command that makes the file private; empty when no other account can reach it.

        Raises:
            OSError: The file cannot be examined.
        """
        return f"chmod 600 {path}" if stat.S_IMODE(path.stat().st_mode) & 0o077 else ""

    def make_private(path: Path) -> None:
        """Let only the owner reach the file.

        Raises:
            OSError: The mode cannot be changed.
        """
        path.chmod(0o600)

    def held_by_another(error: OSError) -> bool:
        """Say whether the refusal can pass by itself. Here an open file never blocks, so a refusal is real."""
        return False
