import numpy as np
import pandas as pd
import pytest

from smartfactory.analytics import AnomalyDetector, DetectorConfig
from smartfactory.schema import FEATURE_NAMES


def healthy_frame(n=1000, seed=0):
    rng = np.random.default_rng(seed)
    return pd.DataFrame(
        {
            "vib_rms": rng.normal(0.06, 0.005, n),
            "vib_peak": rng.normal(0.18, 0.02, n),
            "vib_crest_factor": rng.normal(3.0, 0.2, n),
            "vib_kurtosis": rng.normal(2.6, 0.1, n),
            "vib_skewness": rng.normal(-0.1, 0.05, n),
            "temp_mean": rng.normal(38, 1.0, n),
            "temp_slope": rng.normal(0, 0.5, n),
        }
    )


def test_train_and_score_separates_faults():
    det = AnomalyDetector("M1").fit(healthy_frame())
    normal = healthy_frame(300, seed=1)
    faulty = normal.copy()
    faulty["vib_rms"] *= 3
    faulty["vib_kurtosis"] *= 4
    faulty["temp_mean"] += 10
    assert det.predict(faulty).mean() > 0.95
    assert det.predict(normal).mean() < 0.05
    assert det.score(faulty).min() > np.median(det.score(normal))


def test_threshold_is_calibration_quantile():
    data = healthy_frame()
    det = AnomalyDetector("M1", DetectorConfig(threshold_quantile=0.9)).fit(data)
    cal = data.iloc[det.n_train :]
    assert det.n_train + det.n_calibration == len(data)
    rate = det.predict(cal).mean()
    assert rate == pytest.approx(0.1, abs=0.02)


def test_deterministic_and_persisted(tmp_path):
    a = AnomalyDetector("M1").fit(healthy_frame())
    b = AnomalyDetector("M1").fit(healthy_frame())
    probe = healthy_frame(50, seed=3)
    np.testing.assert_allclose(a.score(probe), b.score(probe))
    path = a.save(tmp_path / "models" / "M1.joblib")
    loaded = AnomalyDetector.load(path)
    assert loaded.machine_id == "M1"
    assert loaded.threshold == a.threshold
    np.testing.assert_allclose(loaded.score(probe), a.score(probe))
    np.testing.assert_allclose(loaded.score(probe.to_numpy()), a.score(probe))


def test_errors():
    det = AnomalyDetector("M1")
    with pytest.raises(RuntimeError):
        det.score(healthy_frame(10))
    with pytest.raises(ValueError, match="more healthy windows"):
        det.fit(healthy_frame(40))
    with pytest.raises(ValueError, match="missing feature"):
        det.fit(healthy_frame().drop(columns=["temp_slope"]))
    with pytest.raises(ValueError):
        det.fit(np.zeros((100, 3)))
    assert len(FEATURE_NAMES) == 7
