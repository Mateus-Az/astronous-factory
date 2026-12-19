"""Runs a command inside a closed network and carries its proxy traffic to the gate outside, through a Unix socket.

It runs as a script inside the sandbox and imports no project code. It decides nothing: the gate does. A command that
stops it, or talks to the socket directly, gains nothing.

    relay.py SOCKET program [argument ...]
"""

import contextlib
import os
import socket
import sys
import threading

CONNECTIONS = threading.BoundedSemaphore(64)
BLOCK = 65536
VARIABLES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")


def copy(source: socket.socket, target: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while block := source.recv(BLOCK):
            target.sendall(block)
    with contextlib.suppress(OSError):
        target.shutdown(socket.SHUT_WR)


def carry(client: socket.socket, gate_path: str) -> None:
    family: int | None = getattr(socket, "AF_UNIX", None)
    if family is None:
        return
    with CONNECTIONS, client, socket.socket(family) as gate:
        try:
            gate.connect(gate_path)
        except OSError:
            return
        outward = threading.Thread(target=copy, args=(client, gate), daemon=True)
        outward.start()
        copy(gate, client)
        outward.join()


def serve(listener: socket.socket, gate_path: str) -> None:
    while True:
        client, _ = listener.accept()
        threading.Thread(target=carry, args=(client, gate_path), daemon=True).start()


def main(arguments: list[str]) -> int:
    if sys.platform == "win32":
        raise RuntimeError("relay.py runs inside a Linux sandbox")
    gate_path, *command = arguments
    listener = socket.create_server(("127.0.0.1", 0))
    child = os.fork()
    if child == 0:
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        environment = {**os.environ, **dict.fromkeys(VARIABLES, address), "NO_PROXY": "localhost,127.0.0.1"}
        listener.close()
        try:
            os.execvpe(command[0], command, environment)
        except OSError as error:
            print(f"sandbox: cannot start {command[0]}: {error.strerror}", file=sys.stderr, flush=True)
            os._exit(127)
    threading.Thread(target=serve, args=(listener, gate_path), daemon=True).start()
    code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
