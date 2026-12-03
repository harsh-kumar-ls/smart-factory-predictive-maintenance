"""Seeded, physics-flavoured run-to-failure simulator for a rolling-element bearing.

Model (per acquisition window):

* **Shaft signature** - 1x and 2x running-speed sinusoids (residual unbalance /
  misalignment) scaled by the machine load.
* **Broadband noise** - Gaussian sensor + process noise; grows with late-stage wear.
* **Outer-race defect** - after fault onset, an impulse train at the ball-pass
  frequency (BPFO) with small slip jitter, each impulse ringing at a structural
  resonance (exponentially decaying sinusoid). Impulse amplitude grows with the
  degradation index ``d``, which first raises kurtosis / crest factor and later RMS.
* **Benign transients** - rare one-off knocks in healthy operation (tool changes,
  door slams) that create single-window outliers; alert smoothing must absorb them.
* **Temperature** - ambient daily cycle + load self-heating + friction heating
  proportional to ``d`` + sensor noise.
* **Operating schedule** - two production shifts, reduced night load, low-load Sundays.

Degradation index after onset: ``d(tau) = (exp(g*tau) - 1) / (exp(g) - 1)`` with
``tau`` in [0, 1] from fault onset to failure, i.e. slow initiation and accelerating
damage, the classic bearing life curve. ``d == 1`` defines functional failure.

Every window is generated from an RNG seeded by ``(seed, machine, window_index)``, so
streaming (``SimulatedSensor``) and batch generation produce bit-identical data.
"""

from __future__ import annotations

import zlib
from datetime import UTC, datetime, timedelta

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from smartfactory.schema import SimulationTruth
from smartfactory.sensors.base import SensorWindow


class SimulationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    machine_id: str = "M1"
    seed: int = 0
    start_time: datetime = datetime(2025, 1, 6, tzinfo=UTC)  # a Monday

    # Acquisition
    sample_rate_hz: float = Field(3200.0, gt=0)  # ADXL345 max output data rate
    samples_per_window: int = Field(1024, ge=64)
    window_interval_s: float = Field(600.0, gt=0)  # one burst every 10 minutes
    temperature_interval_s: float = Field(60.0, gt=0)

    # Run-to-failure timeline. ``None`` = draw from the seeded RNG.
    healthy_days: float | None = Field(None, gt=0)
    degradation_days: float | None = Field(None, gt=0)
    healthy_days_range: tuple[float, float] = (10.0, 18.0)
    degradation_days_range: tuple[float, float] = (4.0, 8.0)
    degradation_shape: float = Field(4.0, gt=0)

    # Machine kinematics / vibration amplitudes (g)
    shaft_hz: float = Field(24.75, gt=0)
    bpfo_order: float = Field(3.58, gt=0)
    resonance_hz: float = Field(1150.0, gt=0)
    ring_decay_s: float = Field(0.0015, gt=0)
    base_vibration_g: float = Field(0.08, ge=0)
    noise_g: float = Field(0.03, ge=0)
    impulse_g_at_failure: float = Field(1.0, ge=0)
    noise_growth_at_failure: float = Field(2.0, ge=0)
    transient_probability: float = Field(0.004, ge=0, le=1)
    transient_g: tuple[float, float] = (0.4, 1.4)

    # Temperature (degC)
    ambient_c: float = 27.0
    ambient_daily_amplitude_c: float = 3.0
    self_heating_c: float = 12.0
    thermal_time_constant_s: float = Field(2700.0, gt=0)  # first-order lag of housing temp
    temp_rise_at_failure_c: float = 15.0
    temp_noise_c: float = Field(0.15, ge=0)

    @model_validator(mode="after")
    def _check(self) -> SimulationConfig:
        if self.resonance_hz >= self.sample_rate_hz / 2:
            raise ValueError("resonance_hz must be below Nyquist")
        if self.start_time.tzinfo is None:
            raise ValueError("start_time must be timezone-aware")
        return self


MACHINE_PRESETS: dict[str, dict[str, float]] = {
    # Centrifugal pump driven by a 4-pole motor (1485 rpm), 6205-type bearing.
    "pump": {
        "shaft_hz": 24.75,
        "bpfo_order": 3.58,
        "resonance_hz": 1150.0,
        "base_vibration_g": 0.08,
        "noise_g": 0.03,
        "self_heating_c": 12.0,
    },
    # Blower driven by a 2-pole motor (2950 rpm), different bearing geometry.
    "blower": {
        "shaft_hz": 49.2,
        "bpfo_order": 3.05,
        "resonance_hz": 1400.0,
        "base_vibration_g": 0.12,
        "noise_g": 0.04,
        "self_heating_c": 16.0,
    },
}


def preset_config(machine_index: int, seed: int, **overrides: object) -> SimulationConfig:
    """Config for lab machine ``M{index+1}``; machines alternate pump / blower."""
    preset = list(MACHINE_PRESETS.values())[machine_index % len(MACHINE_PRESETS)]
    params: dict[str, object] = {"machine_id": f"M{machine_index + 1}", "seed": seed, **preset}
    params.update(overrides)
    return SimulationConfig(**params)


def _machine_key(machine_id: str) -> int:
    return zlib.crc32(machine_id.encode())


class BearingRunToFailureSimulator:
    """Deterministic generator of acquisition windows for one run to failure."""

    def __init__(self, config: SimulationConfig) -> None:
        self.config = c = config
        self._key = _machine_key(c.machine_id)
        rng = np.random.default_rng([c.seed, self._key])
        healthy = (
            c.healthy_days if c.healthy_days is not None else rng.uniform(*c.healthy_days_range)
        )
        degr = (
            c.degradation_days
            if c.degradation_days is not None
            else rng.uniform(*c.degradation_days_range)
        )
        self.fault_onset_s = float(healthy) * 86400.0
        self.failure_s = self.fault_onset_s + float(degr) * 86400.0
        self.n_windows = int(np.floor(self.failure_s / c.window_interval_s)) + 1
        self._load_bias = float(rng.normal(1.0, 0.05))
        self._phase = rng.uniform(0, 2 * np.pi, size=2)
        self._slip = float(rng.uniform(0.01, 0.02))
        self.run_id = f"{c.machine_id}-seed{c.seed}"
        ring_n = int(np.ceil(6 * c.ring_decay_s * c.sample_rate_hz))
        tk = np.arange(ring_n) / c.sample_rate_hz
        self._ring = np.exp(-tk / c.ring_decay_s) * np.sin(2 * np.pi * c.resonance_hz * tk)

    # ----------------------------------------------------------------- timeline
    @property
    def fault_onset(self) -> datetime:
        return self.config.start_time + timedelta(seconds=self.fault_onset_s)

    @property
    def failure_time(self) -> datetime:
        return self.config.start_time + timedelta(seconds=self.failure_s)

    def degradation(self, t_s: float | np.ndarray) -> np.ndarray:
        t = np.asarray(t_s, dtype=float)
        tau = np.clip((t - self.fault_onset_s) / (self.failure_s - self.fault_onset_s), 0, 1)
        g = self.config.degradation_shape
        return np.expm1(g * tau) / np.expm1(g)

    def load(self, t_s: float | np.ndarray) -> np.ndarray:
        t = np.asarray(t_s, dtype=float)
        start = self.config.start_time
        sec_of_day = (start.hour * 3600 + start.minute * 60 + start.second + t) % 86400
        hour = sec_of_day / 3600.0
        day = (start.weekday() + (start.hour * 3600 + t) // 86400) % 7
        shift = np.where((hour >= 6) & (hour < 22), 1.0, 0.6)
        return np.where(day == 6, 0.45, shift) * self._load_bias

    def lagged_load(self, t_s: np.ndarray) -> np.ndarray:
        """Load passed through a first-order thermal lag (discrete exponential kernel)."""
        c = self.config
        step = 300.0
        lags = np.arange(0, 5 * c.thermal_time_constant_s, step)
        w = np.exp(-lags / c.thermal_time_constant_s)
        w /= w.sum()
        t = np.asarray(t_s, dtype=float)[..., None] - lags
        return (self.load(np.maximum(t, 0.0)) * w).sum(axis=-1)

    def temperature(self, t_s: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        c = self.config
        hour = ((c.start_time.hour * 3600 + t_s) % 86400) / 3600.0
        ambient = c.ambient_c + c.ambient_daily_amplitude_c * np.sin(2 * np.pi * (hour - 9) / 24)
        temp = (
            ambient
            + c.self_heating_c * self.lagged_load(t_s)
            + c.temp_rise_at_failure_c * self.degradation(t_s)
        )
        return temp + rng.normal(0.0, c.temp_noise_c, size=np.shape(t_s))

    # ---------------------------------------------------------------- windows
    def window(self, index: int) -> SensorWindow:
        if not 0 <= index < self.n_windows:
            raise IndexError(f"window index {index} outside run (0..{self.n_windows - 1})")
        c = self.config
        rng = np.random.default_rng([c.seed, self._key, index])
        t0 = index * c.window_interval_s
        d = float(self.degradation(t0))
        load = float(self.load(t0)) * (1 + rng.normal(0, 0.03))
        n = c.samples_per_window
        t = np.arange(n) / c.sample_rate_hz

        w = 2 * np.pi * c.shaft_hz
        amp = c.base_vibration_g * load
        x = amp * np.sin(w * t + self._phase[0]) + 0.4 * amp * np.sin(2 * w * t + self._phase[1])
        x += rng.normal(
            0.0, c.noise_g * (0.8 + 0.2 * load) * (1 + c.noise_growth_at_failure * d), size=n
        )

        if d > 0:
            period = 1.0 / (c.bpfo_order * c.shaft_hz)
            first = rng.uniform(0, period)
            times = np.arange(first, n / c.sample_rate_hz, period)
            times = times + rng.normal(0, self._slip * period, size=times.size)
            idx = np.clip(np.round(times * c.sample_rate_hz).astype(int), 0, n - 1)
            train = np.zeros(n)
            np.add.at(train, idx, c.impulse_g_at_failure * d * rng.uniform(0.7, 1.3, idx.size))
            x += np.convolve(train, self._ring)[:n]

        if rng.random() < c.transient_probability:
            knock = np.zeros(n)
            knock[rng.integers(0, n)] = rng.uniform(*c.transient_g) * rng.choice([-1, 1])
            x += np.convolve(knock, self._ring * 1.5)[:n]

        x += 1.0  # gravity on the measurement axis (removed by feature extraction)

        n_temp = max(1, round(c.window_interval_s / c.temperature_interval_s))
        t_temp = t0 - (n_temp - 1 - np.arange(n_temp)) * c.temperature_interval_s
        temps = self.temperature(t_temp, rng)

        timestamp = c.start_time + timedelta(seconds=t0)
        truth = SimulationTruth(
            run_id=self.run_id,
            degradation=min(1.0, max(0.0, d)),
            fault_active=t0 >= self.fault_onset_s,
            fault_onset=self.fault_onset,
            failure_time=self.failure_time,
        )
        return SensorWindow(
            timestamp=timestamp,
            vibration_g=x,
            sample_rate_hz=c.sample_rate_hz,
            temperature_c=temps,
            temperature_interval_s=c.temperature_interval_s,
            truth=truth,
        )

    def feature_frame(self):  # -> pandas.DataFrame
        """Run the whole simulation through edge feature extraction (batch mode)."""
        import pandas as pd

        from smartfactory.features import extract_features

        rows = []
        for i in range(self.n_windows):
            win = self.window(i)
            f = extract_features(win.vibration_g, win.temperature_c, win.temperature_interval_s)
            assert win.truth is not None
            rows.append(
                {
                    "timestamp": win.timestamp,
                    "machine_id": self.config.machine_id,
                    **f.model_dump(),
                    "degradation": win.truth.degradation,
                    "fault_active": win.truth.fault_active,
                }
            )
        df = pd.DataFrame(rows)
        df.attrs.update(
            run_id=self.run_id,
            fault_onset=self.fault_onset.isoformat(),
            failure_time=self.failure_time.isoformat(),
        )
        return df


class SimulatedSensor:
    """Streaming ``SensorSource`` over a simulated run (exhausts at failure)."""

    def __init__(self, config: SimulationConfig) -> None:
        self.sim = BearingRunToFailureSimulator(config)
        self.machine_id = config.machine_id
        self._next = 0

    @property
    def exhausted(self) -> bool:
        return self._next >= self.sim.n_windows

    def read_window(self) -> SensorWindow | None:
        if self.exhausted:
            return None
        win = self.sim.window(self._next)
        self._next += 1
        return win

    def close(self) -> None:  # nothing to release
        return None
