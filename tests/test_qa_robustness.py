"""QA regression tests for bugs found during independent review."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from smartfactory.bridge import Bridge
from smartfactory.bridge.sinks import MemorySink
from smartfactory.cli import main
from smartfactory.edge import EdgeAgent, SqliteBuffer
from smartfactory.mqtt import ExponentialBackoff, InMemoryBroker, InMemoryTransport
from smartfactory.schema import TelemetryMessage
from smartfactory.sensors.base import SensorWindow
from smartfactory.simulation.evaluate import summarize
from tests.conftest import make_message

TOPIC = "factory/lab/pi-m1/telemetry"
NOW = datetime(2025, 1, 6, 1, tzinfo=UTC)


def _payload(**overrides: object) -> bytes:
    doc = json.loads(make_message().to_json())
    doc.update(overrides)
    return json.dumps(doc).encode()


def _bridge(**kwargs: object) -> tuple[Bridge, MemorySink]:
    broker = InMemoryBroker()
    tx = InMemoryTransport(broker)
    tx.connect()
    sink = MemorySink()
    return Bridge(tx, sink, clock=lambda: NOW, **kwargs), sink


# --------------------------------------------------------------------- backoff
def test_backoff_survives_a_long_outage():
    """2.0 ** 1024 overflows a float; a ~17 h outage at the 60 s cap must not crash."""
    b = ExponentialBackoff(initial_s=1, max_s=60, jitter=0.1)
    delays = [b.next_delay() for _ in range(5000)]
    assert max(delays) <= 60 * 1.1
    assert delays[-1] >= 60 * 0.9


# ---------------------------------------------------------------------- schema
@pytest.mark.parametrize(
    "overrides",
    [
        {"seq": True},  # bool silently became seq=1
        {"seq": "7"},
        {"n_samples": 1024.0},
        {"timestamp": 0},  # epoch integer silently became 1970-01-01
        {"features": {**json.loads(make_message().to_json())["features"], "vib_rms": "0.5"}},
    ],
)
def test_schema_rejects_wrong_json_types(overrides):
    with pytest.raises(ValidationError):
        TelemetryMessage.model_validate_json(_payload(**overrides))


def test_schema_still_accepts_integer_json_for_float_fields():
    msg = TelemetryMessage.model_validate_json(_payload(sample_rate_hz=3200, window_seconds=0.32))
    assert msg.sample_rate_hz == 3200.0


# ---------------------------------------------------------------------- bridge
@pytest.mark.parametrize(
    "timestamp",
    ["2999-01-01T00:00:00Z", "1970-01-01T00:00:00Z", "2025-01-06T02:00:00Z"],
)
def test_bridge_dead_letters_implausible_timestamps(timestamp):
    bridge, sink = _bridge()
    bridge.handle(TOPIC, _payload(timestamp=timestamp))
    assert bridge.stats.invalid == 1
    assert sink.messages == []


def test_bridge_accepts_old_buffered_data_and_small_clock_skew():
    bridge, _ = _bridge()
    bridge.handle(TOPIC, _payload(seq=1, timestamp="2024-03-01T00:00:00Z"))  # backlog
    bridge.handle(TOPIC, _payload(seq=2, timestamp="2025-01-06T01:04:00Z"))  # 4 min skew
    assert bridge.stats.forwarded == 2


def test_bridge_dead_letters_oversized_payload():
    bridge, sink = _bridge(max_payload_bytes=4096)
    bridge.handle(TOPIC, _payload() + b" " * 5000)  # valid JSON, just too big
    assert bridge.stats.invalid == 1
    assert sink.messages == []


def test_bridge_does_not_drop_new_data_after_device_seq_reset():
    """A re-flashed Pi (lost SQLite file) restarts seq at 0. Its new windows must not be
    mistaken for QoS 1 redeliveries, while true redeliveries are still dropped."""
    bridge, _ = _bridge()
    bridge.handle(TOPIC, _payload(seq=0, timestamp="2025-01-05T00:00:00Z"))
    bridge.handle(TOPIC, _payload(seq=0, timestamp="2025-01-05T00:00:00Z"))  # redelivery
    bridge.handle(TOPIC, _payload(seq=0, timestamp="2025-01-06T00:10:00Z"))  # after reset
    assert bridge.stats.duplicates == 1
    assert bridge.stats.forwarded == 2


# ------------------------------------------------------------------ edge agent
class _BadThenGoodSensor:
    machine_id = "M1"

    def __init__(self) -> None:
        self.windows = [
            np.array([0.1, np.nan, 0.2, 0.0]),  # glitchy I2C read
            np.array([0.1, -0.1, 0.2, 0.0]),
        ]

    def read_window(self) -> SensorWindow | None:
        if not self.windows:
            return None
        vib = self.windows.pop(0)
        return SensorWindow(
            timestamp=NOW,
            vibration_g=vib,
            sample_rate_hz=3200.0,
            temperature_c=np.array([30.0, 30.1]),
            temperature_interval_s=60.0,
        )

    def close(self) -> None:
        return None


def test_edge_agent_skips_an_invalid_window_instead_of_crashing():
    broker = InMemoryBroker()
    received: list[bytes] = []
    broker.subscribe("factory/+/+/telemetry", lambda t, p: received.append(p))
    agent = EdgeAgent(
        "pi-m1", "lab", _BadThenGoodSensor(), InMemoryTransport(broker), SqliteBuffer()
    )
    assert agent.step() is True  # bad window: skipped, agent keeps running
    assert agent.step() is True
    assert agent.invalid_windows == 1
    assert len(received) == 1


# ------------------------------------------------------------------ evaluation
def test_false_alarm_rate_is_not_rounded_to_four_decimals():
    """The ROI consumes this number; 1/744.6 = 0.001343, not 0.0013 (a 3 % error)."""
    runs = pd.DataFrame(
        {
            "machine_id": ["M1"],
            "healthy_days_evaluated": [744.6],
            "detected": [True],
            "lead_time_h": [60.0],
            "false_alarms": [1],
            "degradation_at_detection": [0.1],
            "raw_detected": [True],
            "raw_lead_time_h": [60.0],
            "raw_false_alarms": [1],
            "rms_detected": [True],
            "rms_lead_time_h": [30.0],
            "rms_false_alarms": [0],
        }
    )
    s = summarize(runs)
    assert s["iforest_k_of_n"]["false_alarms_per_machine_day"] == pytest.approx(1 / 744.6, 1e-4)
    assert s["per_machine"]["M1"]["false_alarms_per_machine_day"] == pytest.approx(1 / 744.6, 1e-4)


def test_cli_detect_ignores_alerts_after_failure(tmp_path, capsys):
    """An alert that starts after the failure is not a detection (no negative lead time)."""
    from smartfactory.analytics import AnomalyDetector

    rng = np.random.default_rng(0)
    n_healthy, n_after = 600, 12
    start = datetime(2025, 1, 6, tzinfo=UTC)
    ts = [start + timedelta(minutes=10 * i) for i in range(n_healthy + n_after)]
    feats = rng.normal(1.0, 0.05, size=(n_healthy + n_after, 7))
    feats[n_healthy:] = 50.0  # strongly anomalous, but only after the failure
    cols = [
        "vib_rms",
        "vib_peak",
        "vib_crest_factor",
        "vib_kurtosis",
        "vib_skewness",
        "temp_mean",
        "temp_slope",
    ]
    df = pd.DataFrame(feats, columns=cols)
    df.insert(0, "timestamp", ts)
    df.insert(1, "machine_id", "M1")
    df["fault_onset"] = ts[n_healthy - 20]
    df["failure_time"] = ts[n_healthy - 1]
    csv = tmp_path / "f.csv"
    df.to_csv(csv, index=False)
    AnomalyDetector("M1").fit(df.loc[: n_healthy - 100, cols]).save(tmp_path / "M1.joblib")
    assert main(["detect", "--features", str(csv), "--model", str(tmp_path / "M1.joblib")]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["lead_time_h"] is None or result["lead_time_h"] >= 0
