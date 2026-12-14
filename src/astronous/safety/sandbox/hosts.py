"""Decides whether a host is on the list. It resolves and opens nothing."""

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass

from astronous.common.errors import ConfigError

DEFAULT_PORT = 443
NAME = re.compile(r"(\*\.)?[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?)*")


@dataclass(frozen=True)
class AllowedHost:
    """One entry: `name`, `name:port`, `*.name` or an address. Without a port it means 443."""

    name: str
    port: int

    def matches(self, host: str, port: int) -> bool:
        if port != self.port:
            return False
        if self.name.startswith("*."):
            return host.endswith(self.name[1:])
        return host == self.name


def parse_host(entry: str) -> AllowedHost:
    name, separator, port = entry.lower().rpartition(":")
    if not separator:
        name, port = entry.lower(), str(DEFAULT_PORT)
    valid_port = port.isascii() and port.isdigit() and 0 < int(port) < 65536
    if not NAME.fullmatch(name) or not valid_port:
        raise ConfigError(f"sandbox: {entry!r} is not a host; write name, name:port or *.name")
    return AllowedHost(name, int(port))


def is_allowed(allowed: Iterable[AllowedHost], host: str, port: int) -> bool:
    name = host.lower().rstrip(".")
    return any(entry.matches(name, port) for entry in allowed)


def is_literal_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_machine_address(address: str) -> bool:
    """Tell whether an address reaches this machine or its link, such as a cloud metadata service.

    A listed name that resolves to one of them would turn the list into a door to local services.
    """
    found = ipaddress.ip_address(address.partition("%")[0])
    mapped = getattr(found, "ipv4_mapped", None)
    found = mapped or found
    return found.is_loopback or found.is_link_local or found.is_unspecified or found.is_multicast
