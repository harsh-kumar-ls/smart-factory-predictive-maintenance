"""Alert smoothing: raise an alert only when >= k of the last n windows are anomalous.

Single-window outliers (a dropped tool, a door slam) are common on a shop floor; a
k-of-n vote turns noisy per-window flags into *sustained* alerts.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime

import numpy as np


def _check(k: int, n: int) -> None:
    if not 1 <= k <= n:
        raise ValueError("require 1 <= k <= n")


def k_of_n(flags: np.ndarray | list[bool], k: int, n: int) -> np.ndarray:
    """Vectorised smoothing. Output[i] is True iff >= k of flags[max(0,i-n+1)..i] are True."""
    _check(k, n)
    f = np.asarray(flags, dtype=int)
    if f.size == 0:
        return np.zeros(0, dtype=bool)
    csum = np.concatenate([[0], np.cumsum(f)])
    idx = np.arange(1, f.size + 1)
    window_sum = csum[idx] - csum[np.maximum(0, idx - n)]
    return window_sum >= k


class KOfNSmoother:
    """Streaming equivalent of :func:`k_of_n` (state per machine)."""

    def __init__(self, k: int, n: int) -> None:
        _check(k, n)
        self.k, self.n = k, n
        self._window: deque[bool] = deque(maxlen=n)

    def update(self, flag: bool) -> bool:
        self._window.append(bool(flag))
        return sum(self._window) >= self.k

    def reset(self) -> None:
        self._window.clear()


@dataclass(frozen=True)
class AlertEvent:
    start: datetime
    end: datetime
    n_windows: int


def alert_events(alerts: np.ndarray | list[bool], timestamps: list[datetime]) -> list[AlertEvent]:
    """Group consecutive smoothed alerts into events (start = first alerting window)."""
    a = np.asarray(alerts, dtype=bool)
    if a.size != len(timestamps):
        raise ValueError("alerts and timestamps must have equal length")
    events: list[AlertEvent] = []
    start = None
    for i, on in enumerate(a):
        if on and start is None:
            start = i
        elif not on and start is not None:
            events.append(AlertEvent(timestamps[start], timestamps[i - 1], i - start))
            start = None
    if start is not None:
        events.append(AlertEvent(timestamps[start], timestamps[-1], a.size - start))
    return events
