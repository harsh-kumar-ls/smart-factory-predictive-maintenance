import numpy as np
import pytest
from pydantic import ValidationError

from smartfactory.sensors import (
    BearingRunToFailureSimulator,
    SimulatedSensor,
    SimulationConfig,
    preset_config,
)


def fast_cfg(**kw):
    base = {"healthy_days": 2.0, "degradation_days": 1.0, "window_interval_s": 3600.0}
    base.update(kw)
    return preset_config(0, 42, **base)


def test_same_seed_is_bit_identical():
    a = BearingRunToFailureSimulator(fast_cfg())
    b = BearingRunToFailureSimulator(fast_cfg())
    for i in (0, 10, a.n_windows - 1):
        wa, wb = a.window(i), b.window(i)
        np.testing.assert_array_equal(wa.vibration_g, wb.vibration_g)
        np.testing.assert_array_equal(wa.temperature_c, wb.temperature_c)
        assert wa.timestamp == wb.timestamp


def test_different_seed_differs_and_random_timeline_is_seeded():
    a = BearingRunToFailureSimulator(preset_config(0, 1))
    b = BearingRunToFailureSimulator(preset_config(0, 2))
    a2 = BearingRunToFailureSimulator(preset_config(0, 1))
    assert a.failure_s != b.failure_s
    assert a.failure_s == a2.failure_s
    assert not np.array_equal(a.window(0).vibration_g, b.window(0).vibration_g)
    assert 10 * 86400 <= a.fault_onset_s <= 18 * 86400
    assert 4 * 86400 <= a.failure_s - a.fault_onset_s <= 8 * 86400


def test_streaming_equals_random_access():
    sensor = SimulatedSensor(fast_cfg())
    sim = BearingRunToFailureSimulator(fast_cfg())
    n = 0
    while (w := sensor.read_window()) is not None:
        np.testing.assert_array_equal(w.vibration_g, sim.window(n).vibration_g)
        n += 1
    assert n == sim.n_windows
    assert sensor.exhausted
    assert sensor.read_window() is None


def test_degradation_curve_monotonic_zero_to_one():
    sim = BearingRunToFailureSimulator(fast_cfg())
    t = np.linspace(0, sim.failure_s, 500)
    d = sim.degradation(t)
    assert d[0] == 0 and d[-1] == pytest.approx(1.0)
    assert np.all(np.diff(d) >= 0)
    assert np.all(d[t < sim.fault_onset_s] == 0)


def test_failure_window_is_degraded_vs_healthy():
    sim = BearingRunToFailureSimulator(fast_cfg(transient_probability=0.0))
    df = sim.feature_frame()
    healthy = df[~df.fault_active]
    last = df.iloc[-1]
    assert last.degradation > 0.9
    assert last.vib_rms > 2 * healthy.vib_rms.max()
    assert last.vib_kurtosis > healthy.vib_kurtosis.max()
    assert last.temp_mean > healthy.temp_mean.mean() + 8
    assert df.attrs["run_id"] == "M1-seed42"


def test_truth_metadata_and_index_bounds():
    sim = BearingRunToFailureSimulator(fast_cfg())
    w = sim.window(0)
    assert w.truth is not None and not w.truth.fault_active
    assert w.truth.failure_time == sim.failure_time
    assert w.window_seconds == pytest.approx(1024 / 3200)
    with pytest.raises(IndexError):
        sim.window(sim.n_windows)


def test_presets_alternate_and_config_validation():
    assert preset_config(0, 0).shaft_hz != preset_config(1, 0).shaft_hz
    assert preset_config(2, 0).machine_id == "M3"
    with pytest.raises(ValidationError):
        SimulationConfig(resonance_hz=2000, sample_rate_hz=3200)
