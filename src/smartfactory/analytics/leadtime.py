"""Run-level detection metrics.

Definitions (used consistently by ``evaluate``):

* **Detection**: the first alert event whose start is at/after the true fault onset
  and before failure. **Lead time** = failure time - that event's start, in hours.
* **False alarm**: an alert event that starts in the evaluated healthy period
  (after the training data, before fault onset).
* **Missed detection**: no alert event starts between fault onset and failure.
* **False alarm rate** = false alarms / evaluated healthy machine-days.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from smartfactory.analytics.alerts import AlertEvent


def lead_time_hours(first_alert: datetime | None, failure_time: datetime) -> float | None:
    if first_alert is None:
        return None
    return (failure_time - first_alert).total_seconds() / 3600.0


@dataclass(frozen=True)
class RunOutcome:
    detected: bool
    lead_time_h: float | None
    false_alarms: int
    healthy_days_evaluated: float
    first_detection: datetime | None

    @property
    def false_alarms_per_day(self) -> float:
        if self.healthy_days_evaluated <= 0:
            return 0.0
        return self.false_alarms / self.healthy_days_evaluated


def evaluate_run(
    events: list[AlertEvent],
    eval_start: datetime,
    fault_onset: datetime,
    failure_time: datetime,
) -> RunOutcome:
    if not eval_start <= fault_onset <= failure_time:
        raise ValueError("require eval_start <= fault_onset <= failure_time")
    false_alarms = sum(1 for e in events if eval_start <= e.start < fault_onset)
    detections = [e for e in events if fault_onset <= e.start <= failure_time]
    # An alert that began shortly before onset and is still active at onset is not a
    # detection of this fault; we only count events that start after onset.
    first = min((e.start for e in detections), default=None)
    return RunOutcome(
        detected=first is not None,
        lead_time_h=lead_time_hours(first, failure_time),
        false_alarms=false_alarms,
        healthy_days_evaluated=(fault_onset - eval_start).total_seconds() / 86400.0,
        first_detection=first,
    )
