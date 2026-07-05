"""Minimal in-process sliding-window rate limiter for login attempts.

Single-process (dev/local). A multi-instance deployment would move this to
Redis; the call sites would not change. Keyed by a caller-chosen string
(login uses the lowercased email). Only FAILED attempts are recorded, so a
legitimate login after some failures is not itself penalized.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_fails: dict[str, deque[float]] = defaultdict(deque)


def _prune(dq: deque[float], cutoff: float) -> None:
    while dq and dq[0] < cutoff:
        dq.popleft()


def too_many(key: str, limit: int, window_seconds: int) -> bool:
    """True if `key` already has >= `limit` failures within the window."""
    now = time.monotonic()
    with _lock:
        dq = _fails[key]
        _prune(dq, now - window_seconds)
        return len(dq) >= limit


def record_failure(key: str, window_seconds: int) -> None:
    now = time.monotonic()
    with _lock:
        dq = _fails[key]
        _prune(dq, now - window_seconds)
        dq.append(now)


def clear(key: str | None = None) -> None:
    """Reset limiter state (on successful login, or in tests)."""
    with _lock:
        if key is None:
            _fails.clear()
        else:
            _fails.pop(key, None)
