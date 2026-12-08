"""Trusted workload: imported from the repository root inside the container."""

from src.algorithmic import unique_members


def workload():
    unique_members(range(50000))
