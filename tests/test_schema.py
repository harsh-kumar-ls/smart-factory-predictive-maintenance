import json
import math

import pytest
from pydantic import ValidationError

from smartfactory.schema import (
    TELEMETRY_SUBSCRIPTION,
    TelemetryMessage,
    parse_topic,
    telemetry_topic,
)
from tests.conftest import make_message


def _doc(msg: TelemetryMessage) -> dict:
    return json.loads(msg.to_json())


def test_roundtrip(message):
    again = TelemetryMessage.model_validate_json(message.to_json())
    assert again == message
    assert _doc(message)["schema_version"] == "1.0"
    assert "sim" not in _doc(message)  # optional, omitted when absent


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("schema_version",), "2.0"),
        (("device_id",), "bad id with spaces"),
        (("seq",), -1),
        (("timestamp",), "2025-01-06T00:00:00"),  # naive
        (("window_seconds",), 1.0),  # inconsistent with n_samples / rate
        (("features", "vib_rms"), -0.1),
        (("features", "temp_mean"), 300.0),
        (("unexpected",), 1),
    ],
)
def test_invalid_documents_rejected(message, path, value):
    doc = _doc(message)
    target = doc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        TelemetryMessage.model_validate(doc)


def test_nan_and_missing_feature_rejected(message):
    doc = _doc(message)
    doc["features"]["vib_kurtosis"] = math.nan
    with pytest.raises(ValidationError):
        TelemetryMessage.model_validate(doc)
    doc = _doc(message)
    del doc["features"]["temp_slope"]
    with pytest.raises(ValidationError):
        TelemetryMessage.model_validate(doc)


def test_topics():
    topic = telemetry_topic("iitj-lab", "pi-m1")
    assert topic == "factory/iitj-lab/pi-m1/telemetry"
    assert parse_topic(topic) == ("iitj-lab", "pi-m1")
    assert parse_topic("factory/a/b/c/telemetry") is None
    assert TELEMETRY_SUBSCRIPTION == "factory/+/+/telemetry"


def test_dedup_key():
    m = make_message(seq=5)
    assert m.dedup_key == ("pi-m1", 5, m.timestamp)
