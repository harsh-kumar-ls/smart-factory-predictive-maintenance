import pytest

from smartfactory.edge import SqliteBuffer


def test_fifo_peek_and_ack():
    buf = SqliteBuffer()
    ids = [buf.put("t", f"m{i}".encode()) for i in range(5)]
    assert len(buf) == 5
    batch = buf.peek(3)
    assert [m.payload for m in batch] == [b"m0", b"m1", b"m2"]
    buf.ack([m.id for m in batch[:2]])
    assert [m.payload for m in buf.peek()] == [b"m2", b"m3", b"m4"]
    assert ids == sorted(ids)
    buf.ack([])


def test_bounded_drops_oldest_and_counts():
    buf = SqliteBuffer(max_messages=3)
    for i in range(10):
        buf.put("t", str(i).encode())
    assert len(buf) == 3
    assert [m.payload for m in buf.peek()] == [b"7", b"8", b"9"]
    assert buf.dropped == 7


def test_persists_across_restart(tmp_path):
    path = tmp_path / "edge" / "buf.sqlite"
    buf = SqliteBuffer(path, max_messages=100)
    buf.put("factory/x/pi/telemetry", b"hello", qos=1)
    assert buf.next_seq() == 0
    assert buf.next_seq() == 1
    buf.close()
    reopened = SqliteBuffer(path, max_messages=100)
    msgs = reopened.peek()
    assert len(msgs) == 1
    assert msgs[0].topic == "factory/x/pi/telemetry"
    assert msgs[0].payload == b"hello"
    assert msgs[0].qos == 1
    assert reopened.next_seq() == 2  # sequence survives restarts
    reopened.close()


def test_invalid_bound():
    with pytest.raises(ValueError):
        SqliteBuffer(max_messages=0)
