"""Picks a machine by kind of work and measured free capacity, and reports idle paid machines.

It reads measurements that others write; it never connects to a machine, starts work or shuts anything down.
"""

from astronous.routing.machines.command import main
from astronous.routing.machines.model import ReservationRequest, WorkRequest
from astronous.routing.machines.router import MachineRouter
from astronous.routing.machines.settings import load_catalog, load_samples

__all__ = ["MachineRouter", "ReservationRequest", "WorkRequest", "load_catalog", "load_samples", "main"]
