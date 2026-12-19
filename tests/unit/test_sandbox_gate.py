"""The way out of a closed network: what passes the gate and what does not, with a fake server on this machine."""

import http.server
import socket
import threading
import unittest
from collections.abc import Iterator
from contextlib import contextmanager

from astronous.common.errors import ConfigError
from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.gate import Gate
from astronous.safety.sandbox.hosts import is_allowed, is_machine_address, parse_host
from astronous.safety.sandbox.system import SUPPORTS_UNIX_SOCKETS, unix_socket
from tests.unit.sandbox_world import SandboxTestCase

FETCH = """
import http.client, os, sys
proxy = os.environ['HTTPS_PROXY'].rpartition(':')[2]
for target in sys.argv[1:]:
    host, _, port = target.rpartition(':')
    connection = http.client.HTTPConnection('127.0.0.1', int(proxy), timeout=5)
    connection.set_tunnel(host, int(port))
    try:
        connection.request('GET', '/')
        print(connection.getresponse().read().decode())
    except OSError as error:
        print('refused', error)
"""


class Hello(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802  name fixed by the standard library
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"hello from the listed host")

    def log_message(self, *_: object) -> None:
        pass


@contextmanager
def fake_server() -> Iterator[int]:
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hello) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_address[1]
        server.shutdown()


class HostListTest(unittest.TestCase):
    def test_an_entry_covers_only_what_it_says(self) -> None:
        allowed = [parse_host(entry) for entry in ("api.example.com", "*.example.org", "git.example.com:22")]
        cases = {
            ("api.example.com", 443): True,
            ("API.example.com.", 443): True,
            ("api.example.com", 80): False,
            ("x.api.example.com", 443): False,
            ("api.example.com.evil.test", 443): False,
            ("a.example.org", 443): True,
            ("example.org", 443): False,
            ("badexample.org", 443): False,
            ("git.example.com", 22): True,
            ("git.example.com", 443): False,
        }
        for (host, port), expected in cases.items():
            with self.subTest(host=host, port=port):
                self.assertEqual(is_allowed(allowed, host, port), expected)

    def test_an_entry_that_is_not_a_host_is_refused(self) -> None:
        for entry in (
            "*",
            "*.",
            "",
            "a b",
            "http://x",
            "x:0",
            "x:99999",
            "x:",
            "a..b",
            "*.*.com",
            "x/y",
            "x\n",
        ):
            with self.subTest(entry), self.assertRaises(ConfigError):
                parse_host(entry)

    def test_addresses_of_the_machine_are_recognized_in_every_spelling(self) -> None:
        for address in (
            "127.0.0.1",
            "::1",
            "::ffff:127.0.0.1",
            "::ffff:a9fe:a9fe",
            "fe80::1%eth0",
            "0.0.0.0",
            "::",
        ):
            self.assertTrue(is_machine_address(address), address)
        self.assertFalse(is_machine_address("2001:db8::10"))


class GateTest(SandboxTestCase):
    def ask(self, gate: Gate, request: bytes) -> bytes:
        with unix_socket() as client:
            client.settimeout(5)
            client.connect(str(gate.path))
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            answer = b""
            while block := client.recv(4096):
                answer += block
            return answer

    @unittest.skipUnless(SUPPORTS_UNIX_SOCKETS, "reason: Unix sockets are not supported on this platform")
    def test_a_name_that_resolves_to_this_machine_is_refused(self) -> None:
        with (
            fake_server() as port,
            Gate(self.root / "gate", [f"trap.example.com:{port}"], lambda *_: ["127.0.0.1"]) as gate,
        ):
            answer = self.ask(gate, f"CONNECT trap.example.com:{port} HTTP/1.1\r\n\r\n".encode())
            self.assertIn(b" 403 ", answer)
            self.assertEqual(gate.refused, (f"trap.example.com:{port}",))

    @unittest.skipUnless(SUPPORTS_UNIX_SOCKETS, "reason: Unix sockets are not supported on this platform")
    def test_broken_requests_get_an_answer_and_open_nothing(self) -> None:
        with Gate(self.root / "gate", ["127.0.0.1:1"]) as gate:
            for request in (
                b"GET http://127.0.0.1:1/ HTTP/1.1\r\n\r\n",
                b"CONNECT 127.0.0.1 HTTP/1.1\r\n\r\n",
                b"CONNECT 127.0.0.1:99999999999 HTTP/1.1\r\n\r\n",
                b"CONNECT \xff\xfe:1 HTTP/1.1\r\n\r\n",
                b"\x16\x03\x01" + b"\x00" * 9000,
                b"",
            ):
                with self.subTest(request[:30]):
                    self.assertIn(b" 405 ", self.ask(gate, request))

    @unittest.skipUnless(SUPPORTS_UNIX_SOCKETS, "reason: Unix sockets are not supported on this platform")
    def test_a_listed_host_that_is_down_is_told_apart_from_a_refused_one(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
        with Gate(self.root / "gate", [f"127.0.0.1:{port}"]) as gate:
            self.assertIn(b" 502 ", self.ask(gate, f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode()))
            self.assertEqual(gate.refused, ())

    @unittest.skipUnless(SUPPORTS_UNIX_SOCKETS, "reason: Unix sockets are not supported on this platform")
    def test_the_list_of_refused_hosts_is_bounded(self) -> None:
        with Gate(self.root / "gate", []) as gate:
            for number in range(70):
                self.ask(gate, f"CONNECT host-{number}:443 HTTP/1.1\r\n\r\n".encode())
            self.assertEqual(len(gate.refused), 50)

    @unittest.skipUnless(SUPPORTS_UNIX_SOCKETS, "reason: Unix sockets are not supported on this platform")
    def test_a_path_too_long_for_a_socket_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(SandboxError, "network gate"), Gate(self.root / ("x" * 120), []):
            pass

    @unittest.skipIf(SUPPORTS_UNIX_SOCKETS, "reason: only applies where Unix sockets are unavailable")
    def test_gate_reports_unix_sockets_unavailable(self) -> None:
        with self.assertRaisesRegex(SandboxError, "Unix sockets"):
            Gate(self.root / "gate", [])

    def test_inside_the_sandbox_only_the_listed_host_answers(self) -> None:
        for finding in self.each_strong_backend():
            with self.subTest(finding.name), fake_server() as listed, fake_server() as other:
                targets = (f"127.0.0.1:{listed}", f"127.0.0.1:{other}", "example.com:443")
                result = self.run_in(finding, "python3", "-c", FETCH, *targets, hosts=(targets[0],))
                lines = result.output.splitlines()
                self.assertEqual(lines[0], "hello from the listed host", result.errors)
                self.assertTrue(all(line.startswith("refused") for line in lines[1:]), lines)
                self.assertEqual(result.evidence.refused_hosts, tuple(sorted(targets[1:])))

    def test_going_around_the_proxy_reaches_nothing(self) -> None:
        code = "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2)"
        for finding in self.each_strong_backend():
            with self.subTest(finding.name), fake_server() as port:
                result = self.run_in(finding, "python3", "-c", code, str(port), hosts=(f"127.0.0.1:{port}",))
                self.assertIn("refused", result.errors)

    def test_the_exit_code_passes_through_the_relay(self) -> None:
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                for command, code in (
                    (("sh", "-c", "exit 9"), 9),
                    (("sh", "-c", "kill -9 $$"), 137),
                    (("nothing",), 127),
                ):
                    result = self.run_in(finding, *command, hosts=("example.com",))
                    self.assertEqual(result.evidence.exit_code, code, result.errors)


if __name__ == "__main__":
    unittest.main()
