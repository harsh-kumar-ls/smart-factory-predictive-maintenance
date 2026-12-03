from __future__ import annotations

import logging
from datetime import UTC, datetime

import pytest

from smartfactory.schema import FeatureVector, TelemetryMessage


@pytest.fixture(autouse=True)
def _quiet_logs():
    logging.disable(logging.WARNING)
    yield
    logging.disable(logging.NOTSET)


def make_message(
    seq: int = 0, device_id: str = "pi-m1", machine_id: str = "M1", **feature_overrides: float
) -> TelemetryMessage:
    features = {
        "vib_rms": 0.06,
        "vib_peak": 0.18,
        "vib_crest_factor": 3.0,
        "vib_kurtosis": 2.6,
        "vib_skewness": -0.1,
        "temp_mean": 38.0,
        "temp_slope": 0.1,
    }
    features.update(feature_overrides)
    return TelemetryMessage(
        device_id=device_id,
        machine_id=machine_id,
        seq=seq,
        timestamp=datetime(2025, 1, 6, tzinfo=UTC),
        window_seconds=0.32,
        sample_rate_hz=3200.0,
        n_samples=1024,
        features=FeatureVector(**features),
    )


@pytest.fixture
def message() -> TelemetryMessage:
    return make_message()
