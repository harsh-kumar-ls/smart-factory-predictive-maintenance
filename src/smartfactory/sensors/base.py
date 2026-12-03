"""Sensor abstraction shared by the simulator and the hardware drivers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable

import numpy as np

from smartfactory.schema import SimulationTruth


@dataclass(frozen=True)
class SensorWindow:
    """One acquisition window: a vibration burst plus the temperature samples
    collected since the previous window."""

    timestamp: datetime
    vibration_g: np.ndarray
    sample_rate_hz: float
    temperature_c: np.ndarray
    temperature_interval_s: float
    truth: SimulationTruth | None = field(default=None)

    @property
    def window_seconds(self) -> float:
        return self.vibration_g.size / self.sample_rate_hz


@runtime_checkable
class SensorSource(Protocol):
    """Anything that can produce acquisition windows.

    ``read_window`` returns ``None`` when the source is exhausted (e.g. a simulated
    run reached failure). Hardware sources block until the next window is ready.
    """

    machine_id: str

    def read_window(self) -> SensorWindow | None: ...

    def close(self) -> None: ...
