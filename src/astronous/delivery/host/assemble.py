"""Builds the connector of one project from its settings. The one place that knows every implementation."""

import base64
from collections.abc import Mapping
from datetime import date
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from astronous.common.clock import Clock
from astronous.common.files import exclusive_lock
from astronous.delivery.host.connector import Connector
from astronous.delivery.host.git import Remote
from astronous.delivery.host.github import GitHub, Repository
from astronous.delivery.host.http import Api
from astronous.delivery.host.model import CodeHost, Factory
from astronous.delivery.host.outbound import Work
from astronous.delivery.host.plain import PlainGit
from astronous.delivery.host.render import Mask
from astronous.delivery.host.secret import Secret, read_secret
from astronous.delivery.host.settings import Settings
from astronous.delivery.host.state import StateFile
from astronous.safety.secrets_gate import Gate
from astronous.safety.secrets_gate import load_settings as load_secret_rules


def build_connector(
    settings: Settings, factory: Factory, root: Path, environ: Mapping[str, str], clock: Clock
) -> Connector:
    """Join the host, the factory and the state kept under `root`.

    Raises:
        ConfigError: The token cannot be read.
    """
    return Connector(
        host=_build_host(settings, environ, clock),
        factory=factory,
        store=StateFile(root / "state.json"),
        work=Work(settings, secret_mask(None)),
        clock=clock,
        lock=partial(exclusive_lock, root / "cycle.lock"),
    )


def secret_mask(rules: Path | None) -> Mask:
    """Return the function that hides credentials and personal data in what agents wrote."""
    gate = Gate(load_secret_rules(rules), (), date.max)
    return lambda text: gate.mask_text(text).text


def _build_host(settings: Settings, environ: Mapping[str, str], clock: Clock) -> CodeHost:
    if settings.token is None:
        return PlainGit(Remote(settings.clone, settings.remote), settings.base, settings.branch_prefix)
    token = read_secret(settings.token, environ)
    remote = Remote(settings.clone, settings.remote, _git_login(settings, token))
    repository = Repository(
        settings.repository, settings.base, settings.label, settings.draft, settings.login
    )
    return GitHub(Api(settings.api, token, clock), remote, repository, clock)


def _git_login(settings: Settings, token: Secret) -> dict[str, str]:
    """Return the variables that log Git in, only when the remote is on the host the token belongs to."""
    remote = urlsplit(settings.remote)
    owner = (urlsplit(settings.api).hostname or "").removeprefix("api.")
    if remote.scheme != "https" or remote.hostname != owner:
        return {}
    login = base64.b64encode(f"x-access-token:{token.reveal()}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": f"http.https://{remote.netloc}/.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}",
        "GIT_CONFIG_KEY_1": "http.followRedirects",
        "GIT_CONFIG_VALUE_1": "false",
    }
