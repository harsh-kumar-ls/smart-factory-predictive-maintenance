import json
import random

import pytest

from smartfactory.edge import EdgeAgent, SqliteBuffer, StoreAndForwardPublisher
from smartfactory.mqtt import ExponentialBackoff, InMemoryBroker, InMemoryTransport
from smartfactory.sensors import SimulatedSensor, preset_config


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make_agent(broker, clock, max_messages=10_000, **sim):
    cfg = preset_config(0, 3, healthy_days=1.0, degradation_days=0.5, **sim)
    return EdgeAgent(
        device_id="pi-m1",
        site="lab",
        sensor=SimulatedSensor(cfg),
        transport=InMemoryTransport(broker, "pi-m1"),
        buffer=SqliteBuffer(max_messages=max_messages),
        backoff=ExponentialBackoff(initial_s=10, max_s=40, jitter=0.0),
        clock=clock,
    )


def test_offline_buffer_then_reconnect_and_flush_in_order():
    broker = InMemoryBroker()
    received = []
    broker.subscribe("factory/+/+/telemetry", lambda t, p: received.append(json.loads(p)["seq"]))
    clock = Clock()
    agent = make_agent(broker, clock)

    for _ in range(3):
        assert agent.step()
    assert received == [0, 1, 2]

    broker.online = False
    for _ in range(5):
        agent.step()
        clock.now += 1
    assert len(agent.buffer) == 5
    assert received == [0, 1, 2]

    broker.online = True
    clock.now += 100  # past the back-off deadline
    agent.step()
    assert received == list(range(9))  # backlog flushed first, order preserved
    assert len(agent.buffer) == 0
    assert agent.publisher.published_total == 9


def test_reconnect_respects_backoff():
    broker = InMemoryBroker()
    broker.online = False
    clock = Clock()
    agent = make_agent(broker, clock)
    tx = agent.transport
    agent.step()  # attempt 1 fails -> next in 10 s
    assert tx.connect_attempts == 1
    clock.now = 5
    agent.step()
    assert tx.connect_attempts == 1  # still backing off
    clock.now = 10
    agent.step()  # attempt 2 fails -> next in 20 s
    assert tx.connect_attempts == 2
    clock.now = 29
    agent.step()
    assert tx.connect_attempts == 2
    clock.now = 30
    agent.step()
    assert tx.connect_attempts == 3
    assert agent.connect_failures == 3
    broker.online = True
    clock.now = 1000
    agent.step()
    assert tx.is_connected
    assert agent.backoff.attempts == 0  # reset after success


def test_bounded_buffer_during_long_outage():
    broker = InMemoryBroker()
    received = []
    broker.subscribe("#", lambda t, p: received.append(json.loads(p)["seq"]))
    clock = Clock()
    agent = make_agent(broker, clock, max_messages=4)
    broker.online = False
    for _ in range(10):
        agent.step()
    assert len(agent.buffer) == 4
    assert agent.buffer.dropped == 6
    broker.online = True
    clock.now = 1e6
    agent.step()
    # the 11th window is buffered before reconnecting, evicting one more old message
    assert received == [7, 8, 9, 10]
    assert agent.buffer.dropped == 7


def test_run_to_exhaustion_and_shutdown():
    broker = InMemoryBroker()
    clock = Clock()
    agent = make_agent(broker, clock, window_interval_s=3600.0)
    agent.run(max_windows=None)
    assert agent.windows_processed == agent.sensor.sim.n_windows
    assert not agent.transport.is_connected
    agent.shutdown()  # idempotent


def test_publisher_stops_on_first_failure():
    class Flaky(InMemoryTransport):
        def __init__(self, broker):
            super().__init__(broker)
            self.calls = 0

        def publish(self, topic, payload, qos=1, timeout=5.0):
            self.calls += 1
            return self.calls != 3 and super().publish(topic, payload, qos, timeout)

    broker = InMemoryBroker()
    tx = Flaky(broker)
    tx.connect()
    buf = SqliteBuffer()
    for i in range(5):
        buf.put("t", str(i).encode())
    pub = StoreAndForwardPublisher(tx, buf)
    assert pub.flush() == 2
    assert [m.payload for m in buf.peek()] == [b"2", b"3", b"4"]
    assert pub.flush() == 3
    assert len(buf) == 0
    assert pub.submit("t", b"x") == 1
    assert pub.flush(max_messages=0) == 0


def test_exponential_backoff_sequence_and_jitter():
    b = ExponentialBackoff(initial_s=1, max_s=8, multiplier=2, jitter=0.0)
    assert [b.next_delay() for _ in range(6)] == [1, 2, 4, 8, 8, 8]
    b.reset()
    assert b.next_delay() == 1
    j = ExponentialBackoff(initial_s=10, max_s=100, jitter=0.2, rng=random.Random(0))
    for _ in range(20):
        assert 0 <= j.next_delay() <= 120
    assert ExponentialBackoff(initial_s=4, jitter=0.25, rng=random.Random(1)).next_delay() == (
        pytest.approx(4, rel=0.25)
    )
