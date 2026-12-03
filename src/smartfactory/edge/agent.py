"""Edge agent main loop: acquire -> extract features -> buffer -> publish."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime

from smartfactory.edge.buffer import SqliteBuffer
from smartfactory.edge.publisher import StoreAndForwardPublisher
from smartfactory.features import extract_features
from smartfactory.mqtt import ExponentialBackoff, MqttTransport
from smartfactory.schema import TelemetryMessage, telemetry_topic
from smartfactory.sensors.base import SensorSource, SensorWindow

log = logging.getLogger(__name__)


class EdgeAgent:
    def __init__(
        self,
        device_id: str,
        site: str,
        sensor: SensorSource,
        transport: MqttTransport,
        buffer: SqliteBuffer,
        backoff: ExponentialBackoff | None = None,
        clock: Callable[[], float] = time.monotonic,
        include_sim_truth: bool = True,
        ack_timeout_s: float = 5.0,
    ) -> None:
        self.device_id = device_id
        self.site = site
        self.sensor = sensor
        self.transport = transport
        self.buffer = buffer
        self.publisher = StoreAndForwardPublisher(transport, buffer, ack_timeout_s=ack_timeout_s)
        self.backoff = backoff or ExponentialBackoff()
        self.clock = clock
        self.include_sim_truth = include_sim_truth
        self.topic = telemetry_topic(site, device_id)
        self._next_connect_at = float("-inf")
        self.windows_processed = 0
        self.last_window_time: datetime | None = None
        self.connect_failures = 0
        self.invalid_windows = 0
        self._closed = False

    # --------------------------------------------------------------- messages
    def build_message(self, window: SensorWindow) -> TelemetryMessage:
        features = extract_features(
            window.vibration_g, window.temperature_c, window.temperature_interval_s
        )
        return TelemetryMessage(
            device_id=self.device_id,
            machine_id=self.sensor.machine_id,
            seq=self.buffer.next_seq(),
            timestamp=window.timestamp,
            window_seconds=window.window_seconds,
            sample_rate_hz=window.sample_rate_hz,
            n_samples=int(window.vibration_g.size),
            features=features,
            sim=window.truth if self.include_sim_truth else None,
        )

    # ------------------------------------------------------------- connection
    def ensure_connected(self) -> bool:
        if self.transport.is_connected:
            return True
        now = self.clock()
        if now < self._next_connect_at:
            return False
        try:
            self.transport.connect()
        except ConnectionError as exc:
            self.connect_failures += 1
            delay = self.backoff.next_delay()
            self._next_connect_at = now + delay
            log.warning(
                "connect failed; buffering",
                extra={
                    "device_id": self.device_id,
                    "retry_in_s": round(delay, 2),
                    "pending": len(self.buffer),
                    "error": str(exc),
                },
            )
            return False
        self.backoff.reset()
        log.info(
            "connected; draining buffer",
            extra={"device_id": self.device_id, "pending": len(self.buffer)},
        )
        return True

    # ------------------------------------------------------------------- loop
    def step(self) -> bool:
        """Process one window. Returns ``False`` when the sensor is exhausted."""
        window = self.sensor.read_window()
        if window is None:
            return False
        self.last_window_time = window.timestamp
        try:
            msg = self.build_message(window)
        except ValueError as exc:  # NaN sample, out-of-range temperature, ... (incl. pydantic)
            self.invalid_windows += 1
            log.warning(
                "skipping invalid window",
                extra={"device_id": self.device_id, "error": str(exc)[:300]},
            )
            return True
        self.buffer.put(self.topic, msg.to_json().encode())
        if self.ensure_connected():
            self.publisher.flush()
        self.windows_processed += 1
        return True

    def run(
        self,
        stop_event: threading.Event | None = None,
        pace_s: float = 0.0,
        max_windows: int | None = None,
    ) -> None:
        stop_event = stop_event or threading.Event()
        log.info("edge agent started", extra={"device_id": self.device_id, "topic": self.topic})
        try:
            while not stop_event.is_set():
                if max_windows is not None and self.windows_processed >= max_windows:
                    break
                if not self.step():
                    log.info("sensor exhausted", extra={"device_id": self.device_id})
                    break
                if pace_s > 0:
                    stop_event.wait(pace_s)
        finally:
            self.shutdown()

    def shutdown(self, drain_timeout_s: float = 5.0) -> None:
        if self._closed:
            return
        self._closed = True
        deadline = time.monotonic() + drain_timeout_s
        while len(self.buffer) and self.transport.is_connected and time.monotonic() < deadline:
            if not self.publisher.flush():
                break
        pending = len(self.buffer)
        log.info(
            "edge agent stopping",
            extra={
                "device_id": self.device_id,
                "pending_persisted": pending,
                "published": self.publisher.published_total,
            },
        )
        try:
            self.transport.disconnect()
        finally:
            self.buffer.close()
            self.sensor.close()
