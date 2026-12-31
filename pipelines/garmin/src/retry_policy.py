"""Bounded retry policy for idempotent Garmin/Drive calls.

429/quota/account-lock is a hard stop (exit 7): never retried.
Only transient 502/503/504 (and one 401 token refresh, handled by
callers) retry, with exponential backoff + jitter, bounded attempts.
"""

from __future__ import annotations

import random
from collections.abc import Callable

HARD_STOP_STATUSES = frozenset({429})
TRANSIENT_STATUSES = frozenset({502, 503, 504})
MAX_ATTEMPTS = 4


class RateLimitHardStop(RuntimeError):
    """Provider rate limit/quota: stop now, exit code 7, no retry."""

    exit_code = 7


def backoff_s(attempt: int, rand: Callable[[], float] = random.random) -> float:
    """Backoff before retry ``attempt`` (0-based), with jitter.

    >>> backoff_s(0, rand=lambda: 0.0)
    5.0
    >>> backoff_s(2, rand=lambda: 0.5)
    17.5
    """
    return 5.0 * (attempt + 1) + rand() * 5.0


def should_retry(status: int | None, attempt: int) -> bool:
    """Return True only for transient statuses within the bound.

    >>> should_retry(429, 0), should_retry(503, 0), should_retry(503, 3)
    (False, True, False)
    """
    return status in TRANSIENT_STATUSES and attempt < MAX_ATTEMPTS - 1


def is_hard_stop(status: int | None) -> bool:
    """Return True when ``status`` must stop the run immediately."""
    return status in HARD_STOP_STATUSES
