"""Tells a person what waits for them, once per reason, through the channel they chose."""

from astronous.observability.notices.channels import Channel, CommandChannel, WebhookChannel, sign, verify
from astronous.observability.notices.cli import main, parse_matters
from astronous.observability.notices.compose import render
from astronous.observability.notices.decide import plan
from astronous.observability.notices.model import (
    Delivery,
    Entry,
    Ledger,
    Matter,
    Message,
    Person,
    Plan,
    QuietHours,
    Rules,
)
from astronous.observability.notices.safe_text import scrub
from astronous.observability.notices.service import Report, notify
from astronous.observability.notices.settings import Settings, load_settings

__all__ = [
    "Channel",
    "CommandChannel",
    "Delivery",
    "Entry",
    "Ledger",
    "Matter",
    "Message",
    "Person",
    "Plan",
    "QuietHours",
    "Report",
    "Rules",
    "Settings",
    "WebhookChannel",
    "load_settings",
    "main",
    "notify",
    "parse_matters",
    "plan",
    "render",
    "scrub",
    "sign",
    "verify",
]
