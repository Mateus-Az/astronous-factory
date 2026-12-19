"""Where a message goes. A channel is a port: anything with `name` and `send(message)` works."""

import hashlib
import hmac
import ipaddress
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from astronous.common.clock import Clock
from astronous.common.errors import AdapterError, ConfigError
from astronous.observability.bounded_process import run_bounded
from astronous.observability.notices.compose import to_json
from astronous.observability.notices.model import Message

SIGNATURE_HEADER = "X-Astronous-Signature"
TIMESTAMP_HEADER = "X-Astronous-Timestamp"
_SHOW_ON_WINDOWS = """
$message = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$icon = New-Object System.Windows.Forms.NotifyIcon
$icon.Icon = [System.Drawing.SystemIcons]::Information
$icon.Visible = $true
$icon.ShowBalloonTip(5000, $message.title, "$($message.body) ", 'Info')
Start-Sleep -Seconds 3
$icon.Dispose()
"""
"""Reads the message from its input, because PowerShell would run what a title in its command says."""
DESKTOP_ARGV = (
    ("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SHOW_ON_WINDOWS)
    if sys.platform == "win32"
    else ("notify-send", "--app-name=Astronous", "--urgency={urgency}", "--", "{title}", "{body}")
)
_RESPONSE_LIMIT = 4096
_LOCAL_HOSTS = ("localhost",)


class Channel(Protocol):
    @property
    def name(self) -> str: ...

    def send(self, message: Message) -> None:
        """Deliver the message or raise `AdapterError` saying why it could not."""


@dataclass(frozen=True)
class CommandChannel:
    """Runs a program without a shell. `{title}`, `{body}`, `{person}` and `{urgency}` in an argument are replaced;
    the message as JSON is also written to its standard input."""

    name: str
    argv: Sequence[str]
    timeout_s: float

    def send(self, message: Message) -> None:
        values = {
            "{title}": message.title,
            "{body}": message.body,
            "{person}": message.person,
            "{urgency}": "critical" if message.urgent else "normal",
        }
        argv = [_fill(argument, values) for argument in self.argv]
        outcome = run_bounded(argv, to_json(message), self.timeout_s, _RESPONSE_LIMIT)
        if outcome.timed_out:
            raise AdapterError(f"channel {self.name} took longer than {self.timeout_s:g} s")
        if outcome.exit_code != 0:
            raise AdapterError(f"channel {self.name} exited with code {outcome.exit_code}")


@dataclass(frozen=True)
class WebhookChannel:
    """POSTs the message as JSON. The body is signed with HMAC-SHA256 over `<timestamp>.<body>` with a secret that
    lives in an environment variable, never in the configuration. Redirects are not followed."""

    name: str
    url: str
    secret_env: str
    timeout_s: float
    environ: Mapping[str, str]
    clock: Clock

    def send(self, message: Message) -> None:
        secret = self.environ.get(self.secret_env, "")
        if not secret:
            raise AdapterError(f"channel {self.name}: set ${self.secret_env} to the signing secret")
        body = to_json(message)
        stamp = str(int(self.clock()))
        request = urllib.request.Request(self.url, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header(TIMESTAMP_HEADER, stamp)
        request.add_header(SIGNATURE_HEADER, sign(secret, stamp, body))
        try:
            with _opener().open(request, timeout=self.timeout_s) as response:
                response.read(_RESPONSE_LIMIT)
        except urllib.error.HTTPError as error:
            error.close()
            raise AdapterError(f"channel {self.name}: the endpoint answered {error.code}") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise AdapterError(f"channel {self.name}: cannot reach the endpoint ({error})") from error


def sign(secret: str, timestamp: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body, hashlib.sha256)
    return f"v1={digest.hexdigest()}"


def verify(
    secret: str, timestamp: str, body: bytes, signature: str, now: float, tolerance_s: float = 300.0
) -> bool:
    """For the receiver: true when the signature matches and the timestamp is recent."""
    try:
        fresh = abs(now - int(timestamp)) <= tolerance_s
    except ValueError:
        return False
    return fresh and hmac.compare_digest(sign(secret, timestamp, body), signature)


def check_url(url: str) -> None:
    """Raises `ConfigError` unless the URL is https, or http to this computer."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "https" and host:
        return
    if parts.scheme == "http" and (host in _LOCAL_HOSTS or _is_loopback(host)):
        return
    raise ConfigError(
        f"webhook url must be https, or http to 127.0.0.1; got {parts.scheme or 'no'} scheme for host {host!r}"
    )


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _fill(argument: str, values: Mapping[str, str]) -> str:
    for placeholder, value in values.items():
        argument = argument.replace(placeholder, value)
    return argument


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_arguments: object, **_keywords: object) -> None:
        return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
