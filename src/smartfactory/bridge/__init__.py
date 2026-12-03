"""Gateway bridge: MQTT -> validation -> Azure IoT Hub (or a local offline sink)."""

from smartfactory.bridge.bridge import Bridge, BridgeStats
from smartfactory.bridge.sinks import (
    AzureIoTHubSink,
    FanoutSink,
    JsonlSink,
    MemorySink,
    Sink,
    read_jsonl,
)

__all__ = [
    "AzureIoTHubSink",
    "Bridge",
    "BridgeStats",
    "FanoutSink",
    "JsonlSink",
    "MemorySink",
    "Sink",
    "read_jsonl",
]
