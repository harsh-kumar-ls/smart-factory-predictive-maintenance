import numpy as np
import pytest
from scipy import stats

from smartfactory.features import extract_features, temperature_features, vibration_features


def test_sine_wave_statistics():
    t = np.arange(32000) / 3200.0
    amp = 0.5
    x = amp * np.sin(2 * np.pi * 50 * t) + 1.0  # +1 g DC offset (gravity) must be removed
    f = vibration_features(x)
    assert f["vib_rms"] == pytest.approx(amp / np.sqrt(2), rel=1e-4)
    assert f["vib_peak"] == pytest.approx(amp, rel=1e-4)
    assert f["vib_crest_factor"] == pytest.approx(np.sqrt(2), rel=1e-4)
    assert f["vib_kurtosis"] == pytest.approx(1.5, rel=1e-3)  # sine kurtosis = 3/2
    assert f["vib_skewness"] == pytest.approx(0.0, abs=1e-6)


def test_matches_scipy_on_random_data():
    rng = np.random.default_rng(1)
    x = rng.gamma(2.0, 1.0, size=5000)
    f = vibration_features(x)
    assert f["vib_kurtosis"] == pytest.approx(stats.kurtosis(x, fisher=False), rel=1e-9)
    assert f["vib_skewness"] == pytest.approx(stats.skew(x), rel=1e-9)
    ac = x - x.mean()
    assert f["vib_rms"] == pytest.approx(np.sqrt(np.mean(ac**2)))
    assert f["vib_peak"] == pytest.approx(np.max(np.abs(ac)))


def test_gaussian_kurtosis_near_three_and_impulses_raise_it():
    rng = np.random.default_rng(2)
    noise = rng.normal(0, 1, 200_000)
    assert vibration_features(noise)["vib_kurtosis"] == pytest.approx(3.0, abs=0.05)
    spiky = noise.copy()
    spiky[::1000] += 15
    assert vibration_features(spiky)["vib_kurtosis"] > 5
    assert (
        vibration_features(spiky)["vib_crest_factor"]
        > vibration_features(noise)["vib_crest_factor"]
    )


def test_constant_signal_is_safe():
    f = vibration_features(np.full(100, 1.0))
    assert f == {
        "vib_rms": 0.0,
        "vib_peak": 0.0,
        "vib_crest_factor": 0.0,
        "vib_kurtosis": 0.0,
        "vib_skewness": 0.0,
    }


@pytest.mark.parametrize("bad", [np.array([1.0]), np.zeros((4, 4)), np.array([1.0, np.nan])])
def test_invalid_vibration_rejected(bad):
    with pytest.raises(ValueError, match="vibration"):
        vibration_features(bad)


def test_temperature_slope_per_hour():
    # 0.5 degC per minute = 30 degC per hour
    temps = 40 + 0.5 * np.arange(10)
    f = temperature_features(temps, interval_s=60)
    assert f["temp_slope"] == pytest.approx(30.0)
    assert f["temp_mean"] == pytest.approx(temps.mean())


def test_temperature_single_sample_and_validation():
    assert temperature_features(np.array([25.0]), 60) == {"temp_mean": 25.0, "temp_slope": 0.0}
    with pytest.raises(ValueError):
        temperature_features(np.array([]), 60)
    with pytest.raises(ValueError):
        temperature_features(np.array([1.0, 2.0]), 0)


def test_extract_features_returns_validated_vector():
    rng = np.random.default_rng(0)
    fv = extract_features(rng.normal(0, 0.1, 1024), np.full(10, 35.0), 60)
    assert fv.temp_mean == 35.0
    assert len(fv.as_list()) == 7
