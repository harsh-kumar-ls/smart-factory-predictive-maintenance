import json
import logging

import pytest

from smartfactory.config import BridgeSettings, EdgeSettings, MqttSettings
from smartfactory.logging_setup import JsonFormatter, configure_logging


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("SF_DEVICE_ID", "pi-m2")
    monkeypatch.setenv("SF_BUFFER_MAX_MESSAGES", "123")
    monkeypatch.setenv("SF_MQTT_HOST", "mosquitto")
    monkeypatch.setenv("SF_MQTT_PASSWORD", "s3cret")
    edge, mqtt = EdgeSettings(), MqttSettings()
    assert edge.device_id == "pi-m2" and edge.buffer_max_messages == 123
    conn = mqtt.connection("pi-m2")
    assert conn.host == "mosquitto" and conn.password == "s3cret"
    assert "s3cret" not in repr(mqtt)


def test_bridge_mode(monkeypatch):
    monkeypatch.delenv("IOTHUB_DEVICE_CONNECTION_STRING", raising=False)
    assert BridgeSettings().use_azure is False
    with pytest.raises(ValueError):
        _ = BridgeSettings(mode="azure").use_azure
    monkeypatch.setenv("IOTHUB_DEVICE_CONNECTION_STRING", "HostName=h;DeviceId=d;SharedAccessKey=k")
    s = BridgeSettings()
    assert s.use_azure is True
    assert "SharedAccessKey" not in repr(s)
    assert BridgeSettings(mode="offline").use_azure is False


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_connection_string_stays_offline(monkeypatch, tmp_path, blank):
    # Regression: `cp .env.example .env` / compose `${VAR:-}` give an empty string,
    # which used to count as configured and crash the bridge at startup.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IOTHUB_DEVICE_CONNECTION_STRING", blank)
    s = BridgeSettings()
    assert s.iothub_connection_string is None
    assert s.use_azure is False
    with pytest.raises(ValueError):
        _ = BridgeSettings(mode="azure").use_azure


def test_json_formatter_includes_extras():
    record = logging.makeLogRecord(
        {"name": "x", "levelname": "INFO", "msg": "hi %s", "args": ("there",), "device_id": "pi-m1"}
    )
    doc = json.loads(JsonFormatter().format(record))
    assert doc["msg"] == "hi there" and doc["device_id"] == "pi-m1" and doc["level"] == "INFO"


def test_configure_logging_is_idempotent():
    configure_logging("DEBUG", "text")
    configure_logging("INFO", "json")
    root = logging.getLogger()
    assert sum(getattr(h, "_smartfactory", False) for h in root.handlers) == 1
