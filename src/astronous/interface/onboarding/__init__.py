"""Onboarding: reads a project, proposes its configuration, proves it, and checks the installation.

Public API: `scan`, `detect`, `propose`, `render_fragment`, `add_to_file`, `plan`, `run_checks`, `run_doctor`, `load_catalog`.
It runs nothing from the project it reads; `check` runs commands only in a temporary copy and only with permission.
"""

from astronous.interface.onboarding.check import plan, run_checks
from astronous.interface.onboarding.data import load_catalog
from astronous.interface.onboarding.detect import detect
from astronous.interface.onboarding.doctor import run_doctor
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.proposal import Answers, Proposal
from astronous.interface.onboarding.propose import propose
from astronous.interface.onboarding.render import render_fragment
from astronous.interface.onboarding.scan import scan
from astronous.interface.onboarding.write import add_to_file

__all__ = [
    "Answers",
    "OnboardingError",
    "Proposal",
    "add_to_file",
    "detect",
    "load_catalog",
    "plan",
    "propose",
    "render_fragment",
    "run_checks",
    "run_doctor",
    "scan",
]
