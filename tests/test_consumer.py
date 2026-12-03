import numpy as np

from smartfactory.analytics import AnomalyDetector, k_of_n
from smartfactory.cloud import StreamingDetector, handle_event_batch
from tests.conftest import make_message
from tests.test_model import healthy_frame


def detector():
    return AnomalyDetector("M1").fit(healthy_frame())


def messages(n_normal=40, n_fault=20):
    rng = np.random.default_rng(5)
    out = []
    for i in range(n_normal + n_fault):
        faulty = i >= n_normal
        out.append(
            make_message(
                seq=i,
                vib_rms=float(rng.normal(0.06, 0.005)) * (3 if faulty else 1),
                vib_kurtosis=float(rng.normal(2.6, 0.1)) * (4 if faulty else 1),
                temp_mean=38.0 + (10 if faulty else 0),
            )
        )
    return out


def test_streaming_matches_batch_k_of_n(tmp_path):
    det = detector()
    det.save(tmp_path / "M1.joblib")
    stream = StreamingDetector.from_model_dir(tmp_path, k=3, n=5)
    msgs = messages()
    results = [stream.process(m) for m in msgs]
    flags = det.predict(np.array([m.features.as_list() for m in msgs]))
    np.testing.assert_array_equal([r.anomalous for r in results], flags)
    np.testing.assert_array_equal([r.alert_active for r in results], k_of_n(flags, 3, 5))
    starts = [r.seq for r in results if r.alert_started]
    assert starts and starts[0] >= 40


def test_batch_processing_equals_single(tmp_path):
    msgs = messages()
    single = StreamingDetector({"M1": detector()}, 4, 6)
    batch = StreamingDetector({"M1": detector()}, 4, 6)
    a = [single.process(m) for m in msgs]
    b = batch.process_batch(msgs)
    assert [x.alert_active for x in a] == [x.alert_active for x in b]


def test_handle_event_batch_skips_invalid_and_unknown_machines():
    stream = StreamingDetector({"M1": detector()}, 4, 6)
    bodies = [m.to_json() for m in messages()]
    bodies.insert(5, "{not valid")
    bodies.append(make_message(seq=999, machine_id="M9").to_json().encode())
    alerts = handle_event_batch(bodies, stream)
    assert len(alerts) == 1
    assert alerts[0].machine_id == "M1"
    assert alerts[0].to_dict()["timestamp"].startswith("2025-01-06")
    assert stream.process(make_message(machine_id="M9")) is None


def test_from_empty_model_dir_raises(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        StreamingDetector.from_model_dir(tmp_path)
