"""Keeps the state in SQLite, hands out leased work and answers the local API; one thread writes.

What happens next is decided by `engine`. This package never starts a process and never connects to a machine.
"""
