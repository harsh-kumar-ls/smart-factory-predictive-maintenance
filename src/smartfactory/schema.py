"""Versioned telemetry message schema shared by edge, bridge and cloud.

Messages are JSON documents published on ``factory/{site}/{device_id}/telemetry``.
``schema_version`` is a literal so that consumers reject documents they do not
understand instead of silently mis-parsing them. Models are strict: JSON values of the
wrong type (``"7"`` or ``true`` for ``seq``, an epoch integer for ``timestamp``) are
rejected rather than coerced.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from smartfactory import SCHEMA_VERSION

TOPIC_PREFIX = "factory"
_ID_RE = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"

FEATURE_NAMES: tuple[str, ...] = (
    "vib_rms",
    "vib_peak",
    "vib_crest_factor",
    "vib_kurtosis",
    "vib_skewness",
    "temp_mean",
    "temp_slope",
)


class FeatureVector(BaseModel):
    """Per-window condition-monitoring features computed on the edge."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    vib_rms: float = Field(ge=0, description="RMS of AC vibration, g")
    vib_peak: float = Field(ge=0, description="max |AC vibration|, g")
    vib_crest_factor: float = Field(ge=0, description="peak / rms")
    vib_kurtosis: float = Field(ge=0, description="Pearson kurtosis (Gaussian = 3)")
    vib_skewness: float
    temp_mean: float = Field(ge=-55, le=125, description="degC (DS18B20 range)")
    temp_slope: float = Field(description="degC per hour over the window")

    @field_validator("*")
    @classmethod
    def _finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("feature values must be finite")
        return v

    def as_list(self) -> list[float]:
        return [getattr(self, n) for n in FEATURE_NAMES]


class SimulationTruth(BaseModel):
    """Ground truth attached only by the simulator (never used by the detector)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    run_id: str
    degradation: float = Field(ge=0, le=1)
    fault_active: bool
    fault_onset: datetime
    failure_time: datetime


class TelemetryMessage(BaseModel):
    """Schema v1.0 telemetry document."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["1.0"] = SCHEMA_VERSION  # type: ignore[assignment]
    device_id: str = Field(pattern=_ID_RE)
    machine_id: str = Field(pattern=_ID_RE)
    seq: int = Field(ge=0)
    timestamp: datetime
    window_seconds: float = Field(gt=0)
    sample_rate_hz: float = Field(gt=0)
    n_samples: int = Field(gt=1)
    features: FeatureVector
    sim: SimulationTruth | None = None

    @field_validator("timestamp")
    @classmethod
    def _tz_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware (UTC recommended)")
        return v

    @model_validator(mode="after")
    def _window_consistent(self) -> TelemetryMessage:
        expected = self.n_samples / self.sample_rate_hz
        if not math.isclose(expected, self.window_seconds, rel_tol=1e-3):
            raise ValueError("window_seconds must equal n_samples / sample_rate_hz")
        return self

    def to_json(self) -> str:
        return self.model_dump_json(exclude_none=True)

    @property
    def dedup_key(self) -> tuple[str, int, datetime]:
        # A QoS 1 redelivery is byte-identical. Including the timestamp keeps a device
        # whose seq restarted at 0 (lost SQLite file) from being dropped as duplicates.
        return (self.device_id, self.seq, self.timestamp)


def telemetry_topic(site: str, device_id: str) -> str:
    return f"{TOPIC_PREFIX}/{site}/{device_id}/telemetry"


TELEMETRY_SUBSCRIPTION = f"{TOPIC_PREFIX}/+/+/telemetry"
_TOPIC_RE = re.compile(rf"^{TOPIC_PREFIX}/([^/]+)/([^/]+)/telemetry$")


def parse_topic(topic: str) -> tuple[str, str] | None:
    """Return ``(site, device_id)`` for a telemetry topic, else ``None``."""
    m = _TOPIC_RE.match(topic)
    return (m.group(1), m.group(2)) if m else None
