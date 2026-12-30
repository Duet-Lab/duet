"""One deploy at a time in one place: a tab, or a workspace's own folder.

The lock of a tab is held while its agents are built and installed and, when the
tab comes back from the Basket, until it is on the bar. Instructions and the
ticket are read under it: a deploy that read them before waiting would put old
text over new. Different tabs don't wait for each other.

Order: this lock first, then briefly `disk_lock` or the layout lock. A deploy
reads the ticket, so whoever waits for a deploy must have let go of `disk_lock`.

These per-target locks are local. The outer deployment lock excludes other processes.
"""

from __future__ import annotations

import threading
from collections import Counter
from contextlib import contextmanager

LOCK_TIMEOUT_SECONDS = 60

_guard = threading.Lock()
# Reentrant: a tab that comes back holds its lock and deploys each of its agents.
_locks: dict[str, threading.RLock] = {}
# Deploys that run or wait, by place and agent.
_deploys: Counter[tuple[str, str]] = Counter()


class DeployBusy(Exception):
    """Another deploy in the same place didn't finish in time."""


@contextmanager
def deploy_lock(place: str, agent: str = ""):
    """Hold the lock of a tab (its ticket number) or of a workspace (its folder).

    `agent` is the one that is about to be deployed there, for `deploying`.
    """
    with _guard:
        lock = _locks.setdefault(place, threading.RLock())
        _deploys[place, agent] += 1
    try:
        if not lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
            raise DeployBusy(f"another deploy into {place} is still running. Try again")
        try:
            yield
        finally:
            lock.release()
    finally:
        with _guard:
            _deploys[place, agent] -= 1


def deploying(place: str, agent: str) -> bool:
    """Whether a deploy of the agent into the place is running or waiting. Its folder may not exist yet."""
    with _guard:
        return _deploys[place, agent] > 0
