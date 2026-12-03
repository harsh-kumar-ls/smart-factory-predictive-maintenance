from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from smartfactory.analytics import KOfNSmoother, alert_events, k_of_n


def test_k_of_n_examples():
    flags = [1, 0, 1, 1, 0, 0, 0, 1, 1, 1]
    out = k_of_n(flags, k=3, n=4)
    assert out.tolist() == [False, False, False, True, False, False, False, False, False, True]
    assert k_of_n(flags, 1, 1).tolist() == [bool(f) for f in flags]
    assert k_of_n([], 2, 3).size == 0


def test_single_outliers_are_suppressed():
    flags = np.zeros(200, dtype=bool)
    flags[[10, 50, 51, 120]] = True  # isolated spikes, at most 2 adjacent
    assert not k_of_n(flags, 4, 6).any()
    flags[150:160] = True  # sustained
    assert k_of_n(flags, 4, 6).any()


def test_streaming_matches_vectorised():
    rng = np.random.default_rng(0)
    flags = rng.random(2000) < 0.3
    sm = KOfNSmoother(3, 5)
    streamed = [sm.update(f) for f in flags]
    np.testing.assert_array_equal(streamed, k_of_n(flags, 3, 5))
    sm.reset()
    assert sm.update(False) is False


@pytest.mark.parametrize(("k", "n"), [(0, 3), (4, 3)])
def test_invalid_parameters(k, n):
    with pytest.raises(ValueError):
        k_of_n([True], k, n)
    with pytest.raises(ValueError):
        KOfNSmoother(k, n)


def test_alert_events_grouping():
    t0 = datetime(2025, 1, 1, tzinfo=UTC)
    ts = [t0 + timedelta(minutes=10 * i) for i in range(8)]
    events = alert_events([0, 1, 1, 0, 0, 1, 1, 1], ts)
    assert [(e.start, e.end, e.n_windows) for e in events] == [
        (ts[1], ts[2], 2),
        (ts[5], ts[7], 3),
    ]
    assert alert_events([0, 0], ts[:2]) == []
    with pytest.raises(ValueError):
        alert_events([1], ts)
