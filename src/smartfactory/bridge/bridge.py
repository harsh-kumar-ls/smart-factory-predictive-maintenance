"""MQTT subscriber that validates telemetry and forwards it to a sink."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from smartfactory.bridge.sinks import JsonlSink, Sink, dead_letter_record
from smartfactory.mqtt import MqttTransport
from smartfactory.schema import TELEMETRY_SUBSCRIPTION, TelemetryMessage, parse_topic

log = logging.getLogger(__name__)

# Plausibility limits. Old data is legitimate (the edge buffers through long outages),
# but a timestamp before this date means an unsynchronised Pi clock (no RTC).
MIN_TIMESTAMP = datetime(2020, 1, 1, tzinfo=UTC)


@dataclass
class BridgeStats:
    received: int = 0
    forwarded: int = 0
    duplicates: int = 0
    invalid: int = 0
    sink_errors: int = 0


class Bridge:
    def __init__(
        self,
        transport: MqttTransport,
        sink: Sink,
        dead_letter: JsonlSink | None = None,
        subscription: str = TELEMETRY_SUBSCRIPTION,
        dedup_window: int = 100_000,
        max_payload_bytes: int = 64 * 1024,
        max_future_skew: timedelta = timedelta(minutes=5),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.transport = transport
        self.sink = sink
        self.dead_letter = dead_letter
        self.subscription = subscription
        self.dedup_window = dedup_window
        self.max_payload_bytes = max_payload_bytes
        self.max_future_skew = max_future_skew
        self.clock = clock
        self._seen: OrderedDict[tuple[str, int], None] = OrderedDict()
        self._lock = threading.Lock()
        self.stats = BridgeStats()

    def start(self) -> None:
        self.transport.subscribe(self.subscription, self.handle, qos=1)
        log.info("bridge subscribed", extra={"subscription": self.subscription})

    def _reject(self, topic: str, payload: bytes, error: str) -> None:
        self.stats.invalid += 1
        log.warning("invalid telemetry", extra={"topic": topic, "error": error[:300]})
        if self.dead_letter is not None:
            self.dead_letter.write_raw(dead_letter_record(topic, payload, error))

    def handle(self, topic: str, payload: bytes) -> None:
        with self._lock:
            self.stats.received += 1
            parsed = parse_topic(topic)
            if parsed is None:
                self._reject(topic, payload, "unexpected topic")
                return
            if len(payload) > self.max_payload_bytes:
                self._reject(topic, payload, f"payload larger than {self.max_payload_bytes} bytes")
                return
            try:
                msg = TelemetryMessage.model_validate_json(payload)
            except ValidationError as exc:
                self._reject(topic, payload, str(exc))
                return
            if msg.device_id != parsed[1]:
                self._reject(topic, payload, "device_id does not match topic")
                return
            if msg.timestamp < MIN_TIMESTAMP:
                self._reject(topic, payload, "timestamp before 2020 (device clock not set?)")
                return
            if msg.timestamp > self.clock() + self.max_future_skew:
                self._reject(topic, payload, "timestamp in the future")
                return
            key = msg.dedup_key
            if key in self._seen:  # QoS 1 is at-least-once
                self.stats.duplicates += 1
                return
            try:
                self.sink.write(msg)
            except Exception:
                self.stats.sink_errors += 1
                log.exception("sink write failed", extra={"device_id": msg.device_id})
                return
            self._seen[key] = None
            if len(self._seen) > self.dedup_window:
                self._seen.popitem(last=False)
            self.stats.forwarded += 1

    def close(self) -> None:
        try:
            self.transport.disconnect()
        finally:
            self.sink.close()
            if self.dead_letter is not None:
                self.dead_letter.close()
