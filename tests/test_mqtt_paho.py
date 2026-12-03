"""PahoTransport against a fake paho client (no broker needed)."""

from types import SimpleNamespace

import paho.mqtt.client as paho

from smartfactory.mqtt import MqttConnectionSettings, PahoTransport


class FakeInfo:
    def __init__(self, rc=paho.MQTT_ERR_SUCCESS, published=True, raise_on_wait=None):
        self.rc = rc
        self._published = published
        self._raise = raise_on_wait

    def wait_for_publish(self, timeout=None):
        if self._raise:
            raise self._raise

    def is_published(self):
        return self._published


class FakePahoClient:
    def __init__(self):
        self.published = []
        self.subscribed = []
        self.next_info = FakeInfo()
        self.loop_started = False
        self.connect_error = None

    def connect(self, host, port, keepalive):
        if self.connect_error:
            raise self.connect_error
        # simulate the broker's CONNACK arriving on the network thread
        self.on_connect(self, None, {}, SimpleNamespace(is_failure=False), None)

    def loop_start(self):
        self.loop_started = True

    def loop_stop(self):
        self.loop_started = False

    def disconnect(self):
        self.on_disconnect(self, None, {}, "normal", None)

    def publish(self, topic, payload, qos=0):
        self.published.append((topic, payload, qos))
        return self.next_info

    def subscribe(self, topic, qos=0):
        self.subscribed.append((topic, qos))


def make():
    client = FakePahoClient()
    return PahoTransport(MqttConnectionSettings(client_id="t"), client=client), client


def test_publish_qos1_waits_for_ack():
    tx, client = make()
    assert tx.publish("a/b", b"x") is False  # not connected yet
    tx.connect()
    assert tx.is_connected and client.loop_started
    assert tx.publish("a/b", b"x", qos=1) is True
    assert client.published == [("a/b", b"x", 1)]


def test_publish_failures_are_reported():
    tx, client = make()
    tx.connect()
    client.next_info = FakeInfo(rc=paho.MQTT_ERR_NO_CONN)
    assert tx.publish("a", b"x") is False
    client.next_info = FakeInfo(published=False)
    assert tx.publish("a", b"x") is False
    client.next_info = FakeInfo(raise_on_wait=RuntimeError("queue"))
    assert tx.publish("a", b"x") is False
    client.next_info = FakeInfo(published=False)
    assert tx.publish("a", b"x", qos=0) is True


def test_subscribe_dispatch_and_resubscribe_on_reconnect():
    tx, client = make()
    got = []
    tx.subscribe("factory/+/+/telemetry", lambda t, p: got.append((t, p)))
    assert client.subscribed == []  # deferred until connected
    tx.connect()
    assert client.subscribed == [("factory/+/+/telemetry", 1)]
    client.on_message(client, None, SimpleNamespace(topic="factory/s/d/telemetry", payload=b"1"))
    client.on_message(client, None, SimpleNamespace(topic="other/topic", payload=b"2"))
    assert got == [("factory/s/d/telemetry", b"1")]
    # broker drops us; paho reconnects and on_connect must re-subscribe
    client.on_disconnect(client, None, {}, "lost", None)
    assert not tx.is_connected
    client.on_connect(client, None, {}, SimpleNamespace(is_failure=False), None)
    assert client.subscribed[-1] == ("factory/+/+/telemetry", 1)


def test_handler_exception_does_not_propagate():
    tx, client = make()

    def boom(t, p):
        raise RuntimeError("bad handler")

    tx.subscribe("#", boom)
    tx.connect()
    client.on_message(client, None, SimpleNamespace(topic="x", payload=b""))


def test_connect_error_and_disconnect():
    tx, client = make()
    client.connect_error = OSError("refused")
    try:
        tx.connect()
        raise AssertionError("expected ConnectionError")
    except ConnectionError:
        pass
    client.connect_error = None
    tx.connect()
    tx.disconnect()
    assert not tx.is_connected and not client.loop_started


def test_refused_connack_does_not_mark_connected():
    tx, client = make()
    client.on_connect(client, None, {}, SimpleNamespace(is_failure=True), None)
    assert not tx.is_connected
