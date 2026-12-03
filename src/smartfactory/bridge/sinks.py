"""Destinations for validated telemetry."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

from smartfactory.schema import TelemetryMessage

log = logging.getLogger(__name__)


class Sink(Protocol):
    def write(self, message: TelemetryMessage) -> None: ...

    def close(self) -> None: ...


class MemorySink:
    def __init__(self) -> None:
        self.messages: list[TelemetryMessage] = []

    def write(self, message: TelemetryMessage) -> None:
        self.messages.append(message)

    def close(self) -> None:
        return None


class JsonlSink:
    """Append-only JSON-lines file; the offline stand-in for IoT Hub routing to storage."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", encoding="utf-8")
        self._lock = threading.Lock()
        self.count = 0

    def write(self, message: TelemetryMessage) -> None:
        self.write_raw(message.to_json())

    def write_raw(self, line: str) -> None:
        with self._lock:
            self._fh.write(line.rstrip("\n") + "\n")
            self._fh.flush()
            self.count += 1

    def close(self) -> None:
        with self._lock:
            if not self._fh.closed:
                self._fh.close()


def read_jsonl(path: str | Path) -> Iterator[TelemetryMessage]:
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield TelemetryMessage.model_validate_json(line)


class FanoutSink:
    def __init__(self, *sinks: Sink) -> None:
        self.sinks = sinks

    def write(self, message: TelemetryMessage) -> None:
        for s in self.sinks:
            s.write(message)

    def close(self) -> None:
        for s in self.sinks:
            s.close()


class AzureIoTHubSink:
    """Forward telemetry to Azure IoT Hub as device-to-cloud messages.

    The bridge authenticates as a single IoT Hub *device* (the gateway) using a
    device connection string; the originating machine/device is carried in the
    payload and in message application properties so IoT Hub message routing can
    filter on it (e.g. ``$body.machine_id`` or ``machine_id = 'M1'``).
    If a send fails, the message is written to ``fallback`` so nothing is lost.
    """

    def __init__(
        self,
        connection_string: str,
        fallback: Sink | None = None,
        client: Any | None = None,
    ) -> None:
        if client is None:
            from azure.iot.device import IoTHubDeviceClient  # lazy import

            client = IoTHubDeviceClient.create_from_connection_string(connection_string)
        self.client = client
        self.fallback = fallback
        self.sent = 0
        self.failed = 0
        self._connected = False

    def _ensure_connected(self) -> None:
        if not self._connected:
            self.client.connect()
            self._connected = True

    def write(self, message: TelemetryMessage) -> None:
        from azure.iot.device import Message  # lazy import

        msg = Message(message.to_json(), content_encoding="utf-8", content_type="application/json")
        msg.custom_properties["schema_version"] = message.schema_version
        msg.custom_properties["machine_id"] = message.machine_id
        msg.custom_properties["source_device_id"] = message.device_id
        msg.message_id = f"{message.device_id}:{message.seq}"
        try:
            self._ensure_connected()
            self.client.send_message(msg)
            self.sent += 1
        except Exception as exc:  # azure SDK raises a variety of error types
            self.failed += 1
            self._connected = False
            log.warning("iot hub send failed", extra={"error": str(exc), "id": msg.message_id})
            if self.fallback is None:
                raise
            self.fallback.write(message)

    def close(self) -> None:
        try:
            if self._connected:
                self.client.shutdown()
        finally:
            if self.fallback is not None:
                self.fallback.close()


def dead_letter_record(topic: str, payload: bytes, error: str) -> str:
    return json.dumps(
        {
            "topic": topic,
            "error": error,
            "payload": payload.decode("utf-8", errors="replace")[:4096],
        }
    )
