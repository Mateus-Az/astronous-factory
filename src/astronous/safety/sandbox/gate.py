"""The only way out of a closed network: a proxy on a Unix socket that opens listed hosts and nothing else.

It accepts CONNECT, the method of HTTPS clients. It does not read what passes, so a listed host can receive anything
the command can read.
"""

import contextlib
import socket
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.hosts import is_allowed, is_literal_address, is_machine_address, parse_host
from astronous.safety.sandbox.system import unix_socket

Resolver = Callable[[str, int], list[str]]
BLOCK = 65536
HEADER_LIMIT = 8192
CONNECTIONS = 64
CONNECT_SECONDS = 10.0
REFUSALS_KEPT = 50


def resolve(host: str, port: int) -> list[str]:
    return [str(entry[4][0]) for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


class Gate:
    """Serves one run. Use it as a context manager; leaving it closes every connection."""

    def __init__(self, path: Path, hosts: Iterable[str], resolver: Resolver = resolve) -> None:
        self.path = path
        self._allowed = tuple(parse_host(host) for host in hosts)
        self._resolver = resolver
        self._refused: set[str] = set()
        self._open: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(CONNECTIONS)
        self._listener = unix_socket()

    @property
    def refused(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._refused))

    def __enter__(self) -> "Gate":
        try:
            self._listener.bind(str(self.path))
        except OSError as error:
            self._listener.close()
            raise SandboxError(f"cannot open the network gate at {self.path}: {error}") from error
        self._listener.listen(CONNECTIONS)
        threading.Thread(target=self._serve, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        with contextlib.suppress(OSError):
            self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        with self._lock:
            for connection in self._open:
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                client.close()
                continue
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        try:
            with self._tracked(client), contextlib.suppress(OSError):
                client.settimeout(CONNECT_SECONDS)
                self._answer(client)
        finally:
            self._slots.release()

    def _answer(self, client: socket.socket) -> None:
        target = _read_target(client)
        if target is None:
            client.sendall(b"HTTP/1.1 405 Only CONNECT is served; use https\r\nConnection: close\r\n\r\n")
            return
        address = self._approve(*target)
        if address is None:
            client.sendall(b"HTTP/1.1 403 The sandbox does not allow this host\r\nConnection: close\r\n\r\n")
            return
        try:
            server = socket.create_connection((address, target[1]), CONNECT_SECONDS)
        except OSError:
            client.sendall(b"HTTP/1.1 502 The host did not answer\r\nConnection: close\r\n\r\n")
            return
        with self._tracked(server):
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            _join(client, server)

    def _approve(self, host: str, port: int) -> str | None:
        """Return the address to open. It is resolved once, so a second answer cannot differ from the checked one."""
        if is_allowed(self._allowed, host, port):
            if is_literal_address(host):
                return host
            with contextlib.suppress(OSError, UnicodeError):
                addresses = self._resolver(host, port)
                if addresses and not any(is_machine_address(address) for address in addresses):
                    return addresses[0]
        with self._lock:
            if len(self._refused) < REFUSALS_KEPT:
                self._refused.add(f"{host}:{port}")
        return None

    @contextlib.contextmanager
    def _tracked(self, connection: socket.socket) -> Iterator[None]:
        with self._lock:
            self._open.add(connection)
        try:
            yield
        finally:
            with self._lock:
                self._open.discard(connection)
            connection.close()


def _read_target(client: socket.socket) -> tuple[str, int] | None:
    header = b""
    while b"\r\n\r\n" not in header:
        block = client.recv(HEADER_LIMIT)
        header += block
        if not block or len(header) > HEADER_LIMIT:
            return None
    parts = header.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
    if len(parts) != 3 or parts[0] != "CONNECT":
        return None
    host, _, port = parts[1].rpartition(":")
    valid = port.isascii() and port.isdigit() and len(port) <= 5 and host.isascii() and host.isprintable()
    return (host, int(port)) if valid and len(host) <= 253 else None


def _join(client: socket.socket, server: socket.socket) -> None:
    client.settimeout(None)
    server.settimeout(None)
    outward = threading.Thread(target=_copy, args=(client, server), daemon=True)
    outward.start()
    _copy(server, client)
    outward.join()


def _copy(source: socket.socket, target: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while block := source.recv(BLOCK):
            target.sendall(block)
    with contextlib.suppress(OSError):
        target.shutdown(socket.SHUT_WR)
