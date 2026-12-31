"""Request/latency counters for external dependencies (Garmin, Drive).

Counts feed diagnostics ``metrics``/``budget.actual``; the Drive
connector quota is unknown (observed ~2,700-5,400 requests/day,
estimate only, 19/12/2026) so envelopes are labelled estimates.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

# Estimate only: observed connector ceiling, not a documented quota.
DRIVE_QUOTA_ESTIMATE_PER_DAY = (2700, 5400)


@dataclass
class DependencyCounter:
    """Count calls and latency for one dependency."""

    name: str
    requests: int = 0
    latency_ms: float = 0.0
    errors: int = 0
    _t0: float = field(default=0.0, repr=False)

    @contextmanager
    def call(self) -> Generator[None]:
        """Time one call; count it even when it raises."""
        self.requests += 1
        t0 = time.monotonic()
        try:
            yield
        except BaseException:
            self.errors += 1
            raise
        finally:
            self.latency_ms += (time.monotonic() - t0) * 1000.0

    def metrics(self) -> dict[str, float]:
        """Return diagnostics metrics for this dependency."""
        return {
            f"{self.name}_requests": float(self.requests),
            f"{self.name}_latency_ms": round(self.latency_ms, 3),
            f"{self.name}_errors": float(self.errors),
        }
