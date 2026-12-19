"""Who may open the panel: one time links, sessions, other sites, rebound names, and what never leaves the server."""

import json
import re
import stat
import sys
import threading
import unittest

from astronous.common.errors import ConfigError, StateError
from astronous.interface.panel.server import WEB, load_files
from astronous.interface.panel.service import make_link, open_sessions
from astronous.interface.panel.sessions import MAX_LINKS, MAX_SESSIONS, Session
from astronous.interface.panel.settings import parse_settings
from tests.unit.test_panel_world import SECRET, Browser, PanelTest, make_settings


class SessionsTest(PanelTest):
    def setUp(self) -> None:
        super().setUp()
        self.sessions = open_sessions(self.home, make_settings(), lambda: self.now)

    def enter(self) -> Session:
        session = self.sessions.enter(self.sessions.issue_link())
        assert session is not None
        return session

    def test_a_link_opens_one_session(self) -> None:
        token = self.sessions.issue_link()
        session = self.sessions.enter(token)
        assert session is not None
        self.assertTrue(self.sessions.accepts(session))
        self.assertIsNone(self.sessions.enter(token))
        self.assertIsNone(self.sessions.enter(""))

    def test_links_and_sessions_expire(self) -> None:
        token, session = self.sessions.issue_link(), self.enter()
        self.now += 301
        self.assertIsNone(self.sessions.enter(token))
        self.assertTrue(self.sessions.accepts(session))
        self.now += 12 * 3600
        self.assertFalse(self.sessions.accepts(session))

    def test_both_halves_are_needed(self) -> None:
        session = self.enter()
        for given in (
            Session(session.cookie, ""),
            Session("", session.key),
            Session(session.key, session.cookie),
        ):
            self.assertFalse(self.sessions.accepts(given))

    def test_a_session_survives_a_restart_and_is_stored_only_as_digests(self) -> None:
        session = self.enter()
        again = open_sessions(self.home, make_settings(), lambda: self.now)
        self.assertTrue(again.accepts(session))
        file = self.home / "panel" / "sessions.json"
        self.assertNotIn(session.cookie, file.read_text(encoding="utf-8"))
        self.assertNotIn(session.key, file.read_text(encoding="utf-8"))

    @unittest.skipIf(sys.platform == "win32", "reason: the mode of a file says nothing on Windows")
    def test_the_file_of_sessions_is_private(self) -> None:
        self.enter()
        file = self.home / "panel" / "sessions.json"
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)

    def test_two_processes_never_spend_one_link_twice(self) -> None:
        token, found = self.sessions.issue_link(), []
        others = [open_sessions(self.home, make_settings(), lambda: self.now) for _ in range(12)]
        threads = [
            threading.Thread(target=lambda item=item: found.append(item.enter(token))) for item in others
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(session is not None for session in found), 1)

    def test_links_and_sessions_are_bounded(self) -> None:
        for _ in range(MAX_SESSIONS + 5):
            self.enter()
        for _ in range(MAX_LINKS + 5):
            self.sessions.issue_link()
        stored = json.loads((self.home / "panel" / "sessions.json").read_text(encoding="utf-8"))
        self.assertEqual((len(stored["links"]), len(stored["sessions"])), (MAX_LINKS, MAX_SESSIONS))

    def test_damaged_file_is_reported_and_opens_nothing(self) -> None:
        session = self.enter()
        for text in ("{", '{"links": 3}', '{"links": [], "sessions": [1]}'):
            (self.home / "panel" / "sessions.json").write_text(text, encoding="utf-8")
            with self.subTest(text), self.assertRaises(StateError):
                self.sessions.accepts(session)


class DoorTest(PanelTest):
    def setUp(self) -> None:
        super().setUp()
        self.panel = self.open_panel()
        self.browser = self.open_browser(self.panel)

    def test_everything_but_the_page_needs_a_session(self) -> None:
        stranger = Browser(self.panel.port)
        for path in (
            "now",
            "live",
            "requests",
            "request?id=r",
            "capacity",
            "quality",
            "cost",
            "evidence",
            "other",
        ):
            with self.subTest(path):
                self.assertEqual(stranger.call("GET", f"/api/{path}")[0], 401)
        self.assertEqual(stranger.post("/api/answer", {"question": "q"})[0], 401)
        self.assertEqual(stranger.call("GET", "/")[0], 200)

    def test_the_cookie_alone_is_not_enough(self) -> None:
        """Cookies ignore the port, so another program on this computer may receive it."""
        self.browser.key = ""
        self.assertEqual(self.browser.call("GET", "/api/now")[0], 401)

    def test_a_rebound_name_is_refused(self) -> None:
        port = self.panel.port
        for host in (
            f"evil.example:{port}",
            "127.0.0.1",
            "127.0.0.1:1",
            f"127.0.0.1.evil.example:{port}",
            "",
        ):
            with self.subTest(host):
                self.assertEqual(self.browser.call("GET", "/api/now", Host=host)[0], 403)
                self.assertEqual(self.browser.call("GET", "/", Host=host)[0], 403)
        self.assertEqual(self.browser.call("GET", "/api/now", Host=f"localhost:{port}")[0], 200)

    def test_another_site_can_neither_read_nor_change(self) -> None:
        own = f"http://127.0.0.1:{self.panel.port}"
        body = {"question": "q", "answer": "approve"}
        for origin in ("http://evil.example", "null", "http://127.0.0.1:1", None):
            with self.subTest(origin):
                self.assertEqual(self.browser.post("/api/answer", body, Origin=origin)[0], 403)
        self.assertEqual(self.browser.post("/api/answer", body, Content_Type="text/plain")[0], 403)
        self.assertEqual(
            self.browser.post("/api/answer", body, Origin=own, Sec_Fetch_Site="same-site")[0], 403
        )
        self.assertEqual(self.browser.call("GET", "/api/now", Sec_Fetch_Site="cross-site")[0], 403)

    def test_bad_bodies_are_refused(self) -> None:
        for body in (b"{", b"[]", b"[" * 60_000, b'"text"'):
            self.assertEqual(self.browser.post("/api/answer", body)[0], 400)
        self.assertEqual(
            self.browser.post("/api/answer", {"question": "q"}, Content_Length="999999999")[0], 400
        )

    def test_every_answer_carries_the_security_headers(self) -> None:
        for path in ("/", "/app.js", "/api/now", "/missing"):
            headers = self.browser.call("GET", path)[1]
            policy = headers["content-security-policy"]
            self.assertIn("default-src 'none'", policy)
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertNotIn("unsafe", policy)
            self.assertEqual(headers["x-content-type-options"], "nosniff")
            self.assertEqual(headers["cache-control"], "no-store")

    def test_only_the_listed_files_exist(self) -> None:
        for path in ("/../settings.py", "/%2e%2e/settings.py", "/defaults.yaml", "//etc/passwd"):
            self.assertEqual(self.browser.call("GET", path)[0], 404)

    def test_the_operator_secret_never_reaches_the_browser(self) -> None:
        paths = [
            "/api/now",
            "/api/live",
            "/api/capacity",
            "/api/quality",
            "/api/cost",
            "/api/requests",
            *load_files(),
        ]
        for path in paths:
            _, headers, content = self.browser.call("GET", path)
            self.assertNotIn(SECRET, content.decode("utf-8") + json.dumps(headers))
        self.assertNotIn(SECRET, repr(self.connect()) + self.panel.issue_link())

    def test_logging_out_ends_the_session(self) -> None:
        self.assertEqual(self.browser.post("/api/leave", {})[0], 200)
        self.assertEqual(self.browser.call("GET", "/api/now")[0], 401)

    def test_a_second_panel_on_the_same_address_says_what_to_do(self) -> None:
        with self.assertRaisesRegex(ConfigError, "use `link`"):
            self.open_panel(make_settings(listen=f"127.0.0.1:{self.panel.port}"))


class PageTest(unittest.TestCase):
    def test_the_page_uses_nothing_from_outside(self) -> None:
        for path in WEB.iterdir():
            text = path.read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "")
            with self.subTest(path.name):
                self.assertIsNone(re.search(r"https?://|url\(|@import", text))

    def test_text_never_becomes_markup(self) -> None:
        forbidden = (
            r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|\beval\(|new Function|srcdoc"
        )
        for path in WEB.glob("*.js"):
            with self.subTest(path.name):
                self.assertIsNone(re.search(forbidden, path.read_text(encoding="utf-8")))
        page = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\son\w+=|\sstyle=|<style|<script>", page))


class SettingsTest(unittest.TestCase):
    def test_defaults_listen_only_on_this_computer(self) -> None:
        settings = parse_settings({}, "someone")
        self.assertEqual((settings.host, settings.port, settings.person), ("127.0.0.1", 7411, "someone"))

    def test_wrong_values_name_the_key(self) -> None:
        cases = [
            ({"listen": "0.0.0.0:7411"}, "expose: true"),
            ({"listen": "7411"}, "panel.listen"),
            ({"listen": "127.0.0.1:99999"}, "panel.listen"),
            ({"stuck_after": "soon"}, "panel.stuck_after"),
            ({"session": 0}, "panel.session"),
            ({"path": "queue"}, "panel.path"),
            ({"person": ["a"]}, "panel.person"),
            ({"colour": "red"}, "unknown key colour"),
        ]
        for given, message in cases:
            with self.subTest(given), self.assertRaisesRegex(ConfigError, message):
                parse_settings(given, "someone")

    def test_the_link_hides_its_token_from_servers(self) -> None:
        self.assertEqual(make_link(make_settings(), 7411, "t"), "http://127.0.0.1:7411/#enter=t")
        exposed = make_settings(hosts=["panel.example"])
        self.assertEqual(make_link(exposed, 7411, "t"), "http://panel.example:7411/#enter=t")


if __name__ == "__main__":
    unittest.main()
