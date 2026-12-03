import json

import pytest

from smartfactory.bridge import AzureIoTHubSink, Bridge, JsonlSink, MemorySink, read_jsonl
from smartfactory.mqtt import InMemoryBroker, InMemoryTransport
from tests.conftest import make_message

TOPIC = "factory/lab/pi-m1/telemetry"


def setup(tmp_path):
    broker = InMemoryBroker()
    tx = InMemoryTransport(broker, "bridge")
    tx.connect()
    sink = JsonlSink(tmp_path / "sink" / "telemetry.jsonl")
    dead = JsonlSink(tmp_path / "sink" / "dead.jsonl")
    bridge = Bridge(tx, sink, dead_letter=dead)
    bridge.start()
    return broker, bridge


def test_valid_messages_reach_offline_sink(tmp_path):
    broker, bridge = setup(tmp_path)
    for seq in range(3):
        broker.publish(TOPIC, make_message(seq=seq).to_json().encode())
    bridge.close()
    rows = list(read_jsonl(tmp_path / "sink" / "telemetry.jsonl"))
    assert [r.seq for r in rows] == [0, 1, 2]
    assert bridge.stats.forwarded == 3 and bridge.stats.invalid == 0


def test_invalid_and_mismatched_go_to_dead_letter(tmp_path):
    broker, bridge = setup(tmp_path)
    broker.publish(TOPIC, b"not json")
    doc = json.loads(make_message().to_json())
    doc["schema_version"] = "9.9"
    broker.publish(TOPIC, json.dumps(doc).encode())
    broker.publish("factory/lab/pi-OTHER/telemetry", make_message().to_json().encode())
    bridge.handle("bogus/topic", make_message().to_json().encode())
    bridge.close()
    dead = (tmp_path / "sink" / "dead.jsonl").read_text().splitlines()
    assert len(dead) == 4
    assert bridge.stats.invalid == 4 and bridge.stats.forwarded == 0
    assert "device_id does not match topic" in dead[2]


def test_duplicates_are_dropped(tmp_path):
    broker, bridge = setup(tmp_path)
    payload = make_message(seq=7).to_json().encode()
    broker.publish(TOPIC, payload)
    broker.publish(TOPIC, payload)  # QoS1 redelivery
    assert bridge.stats.forwarded == 1 and bridge.stats.duplicates == 1


def test_dedup_window_is_bounded():
    bridge = Bridge(InMemoryTransport(InMemoryBroker()), MemorySink(), dedup_window=2)
    for seq in (1, 2, 3):
        bridge.handle(TOPIC, make_message(seq=seq).to_json().encode())
    bridge.handle(TOPIC, make_message(seq=1).to_json().encode())  # evicted -> accepted again
    assert bridge.stats.forwarded == 4


def test_sink_error_is_counted():
    class Broken(MemorySink):
        def write(self, message):
            raise OSError("disk full")

    bridge = Bridge(InMemoryTransport(InMemoryBroker()), Broken())
    bridge.handle(TOPIC, make_message().to_json().encode())
    assert bridge.stats.sink_errors == 1


class FakeIoTHubClient:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []
        self.connected = False

    def connect(self):
        self.connected = True

    def send_message(self, msg):
        if self.fail:
            raise ConnectionError("hub unreachable")
        self.sent.append(msg)

    def shutdown(self):
        self.connected = False


def test_azure_sink_sends_with_properties():
    client = FakeIoTHubClient()
    sink = AzureIoTHubSink("HostName=x;DeviceId=y;SharedAccessKey=z", client=client)
    sink.write(make_message(seq=4))
    msg = client.sent[0]
    assert json.loads(msg.data)["seq"] == 4
    assert msg.custom_properties["machine_id"] == "M1"
    assert msg.custom_properties["schema_version"] == "1.0"
    assert msg.message_id == "pi-m1:4"
    assert msg.content_type == "application/json"
    sink.close()
    assert not client.connected


def test_azure_sink_falls_back_offline():
    fallback = MemorySink()
    sink = AzureIoTHubSink("unused", fallback=fallback, client=FakeIoTHubClient(fail=True))
    sink.write(make_message(seq=1))
    assert sink.failed == 1 and [m.seq for m in fallback.messages] == [1]
    no_fallback = AzureIoTHubSink("unused", client=FakeIoTHubClient(fail=True))
    with pytest.raises(ConnectionError):
        no_fallback.write(make_message())
