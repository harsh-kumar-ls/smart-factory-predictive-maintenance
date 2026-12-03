"""MQTT transport abstraction.

``PahoTransport`` wraps a paho-mqtt 2.x client (``CallbackAPIVersion.VERSION2``).
``InMemoryBroker`` / ``InMemoryTransport`` provide a broker-free implementation with
the same interface for tests and the in-process demo, including the ability to take
the "network" down to exercise store-and-forward.
"""

from __future__ import annotations

import logging
import random
import ssl
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import paho.mqtt.client as paho
from paho.mqtt.client import topic_matches_sub

log = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes], None]


class MqttTransport(Protocol):
    @property
    def is_connected(self) -> bool: ...

    def connect(self) -> None:
        """Connect or raise ``ConnectionError``."""

    def disconnect(self) -> None: ...

    def publish(self, topic: str, payload: bytes, qos: int = 1, timeout: float = 5.0) -> bool:
        """Publish and wait for the broker acknowledgement (PUBACK for QoS 1).
        Returns ``True`` only if the message was acknowledged."""

    def subscribe(self, topic_filter: str, handler: MessageHandler, qos: int = 1) -> None: ...


# --------------------------------------------------------------------------- backoff
@dataclass
class ExponentialBackoff:
    """Exponential backoff with full-range multiplicative jitter."""

    initial_s: float = 1.0
    max_s: float = 60.0
    multiplier: float = 2.0
    jitter: float = 0.1
    rng: random.Random = field(default_factory=random.Random)
    attempts: int = 0

    def next_delay(self) -> float:
        try:
            raw = self.initial_s * self.multiplier**self.attempts
        except OverflowError:  # float ** int overflows after ~1024 attempts
            raw = float("inf")
        base = min(self.max_s, raw)
        self.attempts += 1
        if self.jitter:
            base *= 1 + self.rng.uniform(-self.jitter, self.jitter)
        return max(0.0, min(base, self.max_s * (1 + self.jitter)))

    def reset(self) -> None:
        self.attempts = 0


# --------------------------------------------------------------------------- paho
@dataclass
class MqttConnectionSettings:
    host: str = "localhost"
    port: int = 1883
    client_id: str = "smartfactory"
    username: str | None = None
    password: str | None = None
    tls: bool = False
    ca_certs: str | None = None
    keepalive: int = 30
    reconnect_min_s: int = 1
    reconnect_max_s: int = 60


class PahoTransport:
    """paho-mqtt 2.x transport. Paho's network thread auto-reconnects with
    exponential backoff (``reconnect_delay_set``) and we re-subscribe on connect."""

    def __init__(self, settings: MqttConnectionSettings, client: Any | None = None) -> None:
        self.settings = settings
        self._connected = threading.Event()
        self._subs: dict[str, tuple[MessageHandler, int]] = {}
        self._lock = threading.Lock()
        if client is None:
            client = paho.Client(
                callback_api_version=paho.CallbackAPIVersion.VERSION2,
                client_id=settings.client_id,
                clean_session=False,  # keep QoS1 session state across reconnects
                protocol=paho.MQTTv311,
            )
            if settings.username:
                client.username_pw_set(settings.username, settings.password)
            if settings.tls:
                client.tls_set(ca_certs=settings.ca_certs, tls_version=ssl.PROTOCOL_TLS_CLIENT)
            client.reconnect_delay_set(settings.reconnect_min_s, settings.reconnect_max_s)
        self.client = client
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self._loop_started = False

    # paho v2 callback signatures
    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if getattr(reason_code, "is_failure", False):
            log.warning("mqtt connect refused", extra={"reason": str(reason_code)})
            return
        self._connected.set()
        log.info("mqtt connected", extra={"host": self.settings.host})
        with self._lock:
            subs = list(self._subs.items())
        for topic, (_, qos) in subs:
            client.subscribe(topic, qos=qos)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected.clear()
        log.warning("mqtt disconnected", extra={"reason": str(reason_code)})

    def _on_message(self, client, userdata, message) -> None:
        with self._lock:
            handlers = [
                h for t, (h, _) in self._subs.items() if topic_matches_sub(t, message.topic)
            ]
        for handler in handlers:
            try:
                handler(message.topic, message.payload)
            except Exception:  # never kill paho's network thread
                log.exception("message handler failed", extra={"topic": message.topic})

    @property
    def is_connected(self) -> bool:
        return self._connected.is_set()

    def connect(self, timeout: float = 10.0) -> None:
        if self._loop_started:
            # Network loop already running: paho is auto-reconnecting with backoff.
            if not self._connected.wait(min(timeout, 1.0)):
                raise ConnectionError("waiting for paho auto-reconnect")
            return
        try:
            self.client.connect(self.settings.host, self.settings.port, self.settings.keepalive)
        except OSError as exc:
            raise ConnectionError(f"mqtt connect failed: {exc}") from exc
        if not self._loop_started:
            self.client.loop_start()
            self._loop_started = True
        if not self._connected.wait(timeout):
            raise ConnectionError("mqtt CONNACK not received in time")

    def disconnect(self) -> None:
        try:
            self.client.disconnect()
        finally:
            if self._loop_started:
                self.client.loop_stop()
                self._loop_started = False
            self._connected.clear()

    def publish(self, topic: str, payload: bytes, qos: int = 1, timeout: float = 5.0) -> bool:
        if not self.is_connected:
            return False
        info = self.client.publish(topic, payload, qos=qos)
        if info.rc != paho.MQTT_ERR_SUCCESS:
            return False
        if qos == 0:
            return True
        try:
            info.wait_for_publish(timeout)
        except (RuntimeError, ValueError):
            return False
        return bool(info.is_published())

    def subscribe(self, topic_filter: str, handler: MessageHandler, qos: int = 1) -> None:
        with self._lock:
            self._subs[topic_filter] = (handler, qos)
        if self.is_connected:
            self.client.subscribe(topic_filter, qos=qos)


# --------------------------------------------------------------------------- in-memory
class InMemoryBroker:
    """Synchronous in-process broker with MQTT topic-filter matching."""

    def __init__(self) -> None:
        self.online = True
        self._subs: list[tuple[str, MessageHandler]] = []
        self.delivered = 0

    def subscribe(self, topic_filter: str, handler: MessageHandler) -> None:
        self._subs.append((topic_filter, handler))

    def publish(self, topic: str, payload: bytes) -> bool:
        if not self.online:
            return False
        for flt, handler in list(self._subs):
            if topic_matches_sub(flt, topic):
                handler(topic, payload)
                self.delivered += 1
        return True


class InMemoryTransport:
    """``MqttTransport`` backed by an ``InMemoryBroker``. When the broker goes
    offline the transport notices on the next publish and reports disconnected."""

    def __init__(self, broker: InMemoryBroker, client_id: str = "mem") -> None:
        self.broker = broker
        self.client_id = client_id
        self._connected = False
        self.connect_attempts = 0
        self.published: list[tuple[str, bytes]] = []

    @property
    def is_connected(self) -> bool:
        if self._connected and not self.broker.online:
            self._connected = False
        return self._connected

    def connect(self) -> None:
        self.connect_attempts += 1
        if not self.broker.online:
            raise ConnectionError("in-memory broker offline")
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def publish(self, topic: str, payload: bytes, qos: int = 1, timeout: float = 5.0) -> bool:
        if not self.is_connected:
            return False
        ok = self.broker.publish(topic, payload)
        if ok:
            self.published.append((topic, payload))
        else:
            self._connected = False
        return ok

    def subscribe(self, topic_filter: str, handler: MessageHandler, qos: int = 1) -> None:
        self.broker.subscribe(topic_filter, handler)
