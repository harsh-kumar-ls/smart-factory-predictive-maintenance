"""Per-machine Isolation Forest anomaly detector.

Training uses only the healthy commissioning period of each machine (no fault labels
are needed, which is the point: a new plant has no failure history). The healthy
data is split chronologically: the first part fits ``StandardScaler`` +
``IsolationForest``, the held-out tail calibrates the alarm threshold as a high
quantile of anomaly scores, so the threshold reflects data the forest has not seen.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import IsolationForest
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer, StandardScaler

from smartfactory.schema import FEATURE_NAMES

MODEL_FORMAT_VERSION = 1

# Strictly positive, heavy-tailed vibration features are log-scaled before
# standardisation. Isolation Forest draws split values uniformly between a feature's
# min and max, so a few huge healthy outliers (a knock with kurtosis > 100) would
# otherwise waste almost every split on empty tail space and blunt sensitivity to
# the moderate changes an incipient bearing defect produces.
LOG_FEATURES: frozenset[str] = frozenset(
    {"vib_rms", "vib_peak", "vib_crest_factor", "vib_kurtosis"}
)


def log_columns(X: np.ndarray, cols: tuple[int, ...] = ()) -> np.ndarray:
    out = np.array(X, dtype=float, copy=True)
    if cols:
        idx = list(cols)
        out[:, idx] = np.log(np.maximum(out[:, idx], 1e-9))
    return out


@dataclass(frozen=True)
class DetectorConfig:
    n_estimators: int = 200
    max_samples: int | str = "auto"
    calibration_fraction: float = 0.3
    threshold_quantile: float = 0.99
    random_state: int = 0
    features: tuple[str, ...] = FEATURE_NAMES


@dataclass
class AnomalyDetector:
    machine_id: str
    config: DetectorConfig = field(default_factory=DetectorConfig)
    pipeline: Pipeline | None = None
    threshold: float | None = None
    trained_at: str | None = None
    n_train: int = 0
    n_calibration: int = 0

    # --------------------------------------------------------------- training
    def _matrix(self, data: pd.DataFrame | np.ndarray) -> np.ndarray:
        if isinstance(data, pd.DataFrame):
            missing = [f for f in self.config.features if f not in data.columns]
            if missing:
                raise ValueError(f"missing feature columns: {missing}")
            return data.loc[:, list(self.config.features)].to_numpy(dtype=float)
        arr = np.asarray(data, dtype=float)
        if arr.ndim != 2 or arr.shape[1] != len(self.config.features):
            raise ValueError(f"expected (n, {len(self.config.features)}) feature matrix")
        return arr

    def fit(self, healthy: pd.DataFrame | np.ndarray) -> AnomalyDetector:
        X = self._matrix(healthy)
        if not 0 < self.config.calibration_fraction < 1:
            raise ValueError("calibration_fraction must be in (0, 1)")
        n_cal = round(len(X) * self.config.calibration_fraction)
        n_fit = len(X) - n_cal
        if n_fit < 50 or n_cal < 20:
            raise ValueError(f"need more healthy windows to train (got {len(X)})")
        X_fit, X_cal = X[:n_fit], X[n_fit:]
        log_cols = tuple(i for i, f in enumerate(self.config.features) if f in LOG_FEATURES)
        self.pipeline = Pipeline(
            [
                ("log", FunctionTransformer(log_columns, kw_args={"cols": log_cols})),
                ("scale", StandardScaler()),
                (
                    "iforest",
                    IsolationForest(
                        n_estimators=self.config.n_estimators,
                        max_samples=self.config.max_samples,
                        contamination="auto",
                        random_state=self.config.random_state,
                    ),
                ),
            ]
        )
        self.pipeline.fit(X_fit)
        cal_scores = self.score(X_cal)
        self.threshold = float(np.quantile(cal_scores, self.config.threshold_quantile))
        self.n_train, self.n_calibration = n_fit, n_cal
        self.trained_at = datetime.now(UTC).isoformat()
        return self

    # ---------------------------------------------------------------- scoring
    def score(self, data: pd.DataFrame | np.ndarray) -> np.ndarray:
        """Anomaly score: higher = more anomalous (negated ``score_samples``)."""
        if self.pipeline is None:
            raise RuntimeError("detector is not trained")
        return -self.pipeline.score_samples(self._matrix(data))

    def predict(self, data: pd.DataFrame | np.ndarray) -> np.ndarray:
        if self.threshold is None:
            raise RuntimeError("detector is not calibrated")
        return self.score(data) > self.threshold

    # ------------------------------------------------------------ persistence
    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(
            {
                "format_version": MODEL_FORMAT_VERSION,
                "sklearn_version": sklearn.__version__,
                "machine_id": self.machine_id,
                "config": asdict(self.config),
                "pipeline": self.pipeline,
                "threshold": self.threshold,
                "trained_at": self.trained_at,
                "n_train": self.n_train,
                "n_calibration": self.n_calibration,
            },
            path,
        )
        return path

    @classmethod
    def load(cls, path: str | Path) -> AnomalyDetector:
        blob: dict[str, Any] = joblib.load(path)
        if blob.get("format_version") != MODEL_FORMAT_VERSION:
            raise ValueError(f"unsupported model format: {blob.get('format_version')}")
        cfg = dict(blob["config"])
        cfg["features"] = tuple(cfg["features"])
        return cls(
            machine_id=blob["machine_id"],
            config=DetectorConfig(**cfg),
            pipeline=blob["pipeline"],
            threshold=blob["threshold"],
            trained_at=blob["trained_at"],
            n_train=blob["n_train"],
            n_calibration=blob["n_calibration"],
        )
