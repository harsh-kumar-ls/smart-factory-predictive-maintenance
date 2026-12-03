"""Edge feature extraction for one acquisition window.

Vibration statistics are computed on the AC component (the mean is removed, which
strips gravity / sensor offset from a single-axis MEMS accelerometer):

* RMS      = sqrt(mean(x^2))
* peak     = max |x|
* crest    = peak / RMS          (rises early with impulsive bearing defects)
* kurtosis = m4 / m2^2           (Pearson; Gaussian noise = 3, impacts push it up)
* skewness = m3 / m2^1.5

Temperature features: mean and least-squares slope in degC per hour.
"""

from __future__ import annotations

import numpy as np

from smartfactory.schema import FeatureVector

_EPS = 1e-12


def vibration_features(signal: np.ndarray) -> dict[str, float]:
    x = np.asarray(signal, dtype=float)
    if x.ndim != 1 or x.size < 2:
        raise ValueError("vibration window must be a 1-D array with >= 2 samples")
    if not np.all(np.isfinite(x)):
        raise ValueError("vibration window contains non-finite samples")
    ac = x - x.mean()
    m2 = float(np.mean(ac**2))
    rms = float(np.sqrt(m2))
    peak = float(np.max(np.abs(ac)))
    if m2 < _EPS:
        return {
            "vib_rms": rms,
            "vib_peak": peak,
            "vib_crest_factor": 0.0,
            "vib_kurtosis": 0.0,
            "vib_skewness": 0.0,
        }
    m3 = float(np.mean(ac**3))
    m4 = float(np.mean(ac**4))
    return {
        "vib_rms": rms,
        "vib_peak": peak,
        "vib_crest_factor": peak / rms,
        "vib_kurtosis": m4 / (m2 * m2),
        "vib_skewness": m3 / (m2**1.5),
    }


def temperature_features(samples: np.ndarray, interval_s: float) -> dict[str, float]:
    t = np.asarray(samples, dtype=float)
    if t.ndim != 1 or t.size < 1:
        raise ValueError("temperature window must be a non-empty 1-D array")
    if interval_s <= 0:
        raise ValueError("interval_s must be positive")
    mean = float(t.mean())
    if t.size < 2:
        return {"temp_mean": mean, "temp_slope": 0.0}
    hours = np.arange(t.size, dtype=float) * interval_s / 3600.0
    slope = float(np.polyfit(hours, t, 1)[0])
    return {"temp_mean": mean, "temp_slope": slope}


def extract_features(
    vibration: np.ndarray, temperature: np.ndarray, temp_interval_s: float
) -> FeatureVector:
    return FeatureVector(
        **vibration_features(vibration), **temperature_features(temperature, temp_interval_s)
    )
