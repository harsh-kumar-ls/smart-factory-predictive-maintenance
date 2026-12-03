"""Store-and-forward publisher: write-ahead to the buffer, publish oldest-first,
delete only after the broker acknowledged (QoS 1 => at-least-once delivery)."""

from __future__ import annotations

import logging

from smartfactory.edge.buffer import SqliteBuffer
from smartfactory.mqtt import MqttTransport

log = logging.getLogger(__name__)


class StoreAndForwardPublisher:
    def __init__(
        self,
        transport: MqttTransport,
        buffer: SqliteBuffer,
        batch_size: int = 200,
        ack_timeout_s: float = 5.0,
        qos: int = 1,
    ) -> None:
        self.transport = transport
        self.buffer = buffer
        self.batch_size = batch_size
        self.ack_timeout_s = ack_timeout_s
        self.qos = qos
        self.published_total = 0

    def submit(self, topic: str, payload: bytes) -> int:
        """Persist the message, then try to drain the buffer. Returns #published now."""
        self.buffer.put(topic, payload, self.qos)
        return self.flush()

    def flush(self, max_messages: int | None = None) -> int:
        """Publish buffered messages oldest-first until empty, disconnected or a
        publish is not acknowledged. Order is preserved: we stop at the first failure."""
        sent = 0
        while self.transport.is_connected:
            batch = self.buffer.peek(self.batch_size)
            if not batch:
                break
            acked: list[int] = []
            failed = False
            for msg in batch:
                if max_messages is not None and sent + len(acked) >= max_messages:
                    break
                if self.transport.publish(msg.topic, msg.payload, msg.qos, self.ack_timeout_s):
                    acked.append(msg.id)
                else:
                    failed = True
                    break
            self.buffer.ack(acked)
            sent += len(acked)
            if failed or (max_messages is not None and sent >= max_messages) or not acked:
                break
        if sent:
            self.published_total += sent
            log.debug("flushed", extra={"count": sent, "pending": len(self.buffer)})
        return sent
