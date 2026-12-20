"""GPU utilization gate for split inference workers.

The worker samples :func:`torch.cuda.utilization` in the background.  When the
worker has been idle for a full rolling window and the observed utilization
over that window is below the configured threshold (50% by default), the
worker exits gracefully with ``reason="gpu_util_gate"`` so a GPU allocation is
not held at low utilization for a long period.  Active inference requests are
never interrupted mid-task; the gate is evaluated only between requests.
"""

from __future__ import annotations

import math
import time
from collections import deque

DEFAULT_MIN_UTILIZATION_PCT = 50.0
DEFAULT_WINDOW_SEC = 120.0


def _positive_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


class UtilizationGate:
    """Rolling-window GPU utilization monitor and low-utilization stop gate."""

    def __init__(
        self,
        *,
        enabled=True,
        min_utilization_pct=DEFAULT_MIN_UTILIZATION_PCT,
        window_sec=DEFAULT_WINDOW_SEC,
    ):
        self.enabled = bool(enabled)
        self.min_utilization_pct = _positive_number(
            min_utilization_pct, "min_utilization_pct"
        )
        if self.min_utilization_pct > 100:
            raise ValueError("min_utilization_pct must be <= 100")
        self.window_sec = _positive_number(window_sec, "window_sec")
        self._samples = deque()

    def _prune(self, now):
        cutoff = now - self.window_sec
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def observe(self, utilization_pct, now=None):
        """Record one utilization sample (percentage 0-100)."""

        if not self.enabled or utilization_pct is None:
            return False
        if isinstance(utilization_pct, bool) or not isinstance(
            utilization_pct, (int, float)
        ):
            return False
        value = float(utilization_pct)
        if not math.isfinite(value):
            return False
        now = time.time() if now is None else float(now)
        value = max(0.0, min(100.0, value))
        self._samples.append((now, value))
        self._prune(now)
        return True

    def rolling_average(self, now=None):
        now = time.time() if now is None else float(now)
        self._prune(now)
        if not self._samples:
            return None
        return sum(value for _, value in self._samples) / len(self._samples)

    def should_stop(self, *, now=None, idle_sec=0.0):
        """Return True when idle long enough with a low rolling average."""

        if not self.enabled:
            return False
        now = time.time() if now is None else float(now)
        if float(idle_sec) + 1e-9 < self.window_sec:
            return False
        average = self.rolling_average(now)
        return average is not None and average < self.min_utilization_pct

    def snapshot(self, now=None):
        now = time.time() if now is None else float(now)
        self._prune(now)
        average = self.rolling_average(now)
        return {
            "enabled": self.enabled,
            "min_utilization_pct": self.min_utilization_pct,
            "window_sec": self.window_sec,
            "rolling_avg_pct": round(average, 3) if average is not None else None,
            "samples": len(self._samples),
        }
