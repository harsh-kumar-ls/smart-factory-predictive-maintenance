"""Plain-Python streaming detector used by the Azure Function stub
(``azure/function_app``) and by the local demo.

IoT Hub exposes device-to-cloud messages on its built-in Event Hub-compatible
endpoint; an Event Hub-triggered Function receives batches of message bodies and
passes them to :func:`handle_event_batch`. Per-machine k-of-n state is held in
memory here; a production deployment with several Function instances should keep
it in Durable Entities / Redis or use Stream Analytics windowing instead.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from smartfactory.analytics.alerts import KOfNSmoother
from smartfactory.analytics.model import AnomalyDetector
from smartfactory.schema import TelemetryMessage

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Detection:
    machine_id: str
    device_id: str
    seq: int
    timestamp: datetime
    score: float
    threshold: float
    anomalous: bool
    alert_active: bool
    alert_started: bool

    def to_dict(self) -> dict[str, object]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat()
        return d


class StreamingDetector:
    def __init__(self, detectors: dict[str, AnomalyDetector], k: int = 4, n: int = 6) -> None:
        self.detectors = detectors
        self.k, self.n = k, n
        self._smoothers: dict[str, KOfNSmoother] = {}
        self._active: dict[str, bool] = {}

    @classmethod
    def from_model_dir(cls, model_dir: str | Path, k: int = 4, n: int = 6) -> StreamingDetector:
        detectors = {}
        for path in sorted(Path(model_dir).glob("*.joblib")):
            det = AnomalyDetector.load(path)
            detectors[det.machine_id] = det
        if not detectors:
            raise FileNotFoundError(f"no *.joblib models in {model_dir}")
        return cls(detectors, k, n)

    def process(self, msg: TelemetryMessage) -> Detection | None:
        return self.process_batch([msg])[0]

    def process_batch(self, messages: list[TelemetryMessage]) -> list[Detection | None]:
        """Score a batch (vectorised per machine), then update k-of-n state in order.

        Event Hub delivers batches; scoring 200-tree forests row by row costs ~10 ms
        per message, batch scoring amortises that to microseconds."""
        scores: list[float | None] = [None] * len(messages)
        by_machine: dict[str, list[int]] = {}
        for i, m in enumerate(messages):
            by_machine.setdefault(m.machine_id, []).append(i)
        for machine, idx in by_machine.items():
            det = self.detectors.get(machine)
            if det is None or det.threshold is None:
                log.warning("no model for machine", extra={"machine_id": machine})
                continue
            batch = det.score([messages[i].features.as_list() for i in idx])
            for i, sc in zip(idx, batch, strict=True):
                scores[i] = float(sc)
        out: list[Detection | None] = []
        for msg, score in zip(messages, scores, strict=True):
            if score is None:
                out.append(None)
                continue
            threshold = float(self.detectors[msg.machine_id].threshold)  # type: ignore[arg-type]
            anomalous = score > threshold
            smoother = self._smoothers.setdefault(msg.machine_id, KOfNSmoother(self.k, self.n))
            active = smoother.update(anomalous)
            started = active and not self._active.get(msg.machine_id, False)
            self._active[msg.machine_id] = active
            out.append(
                Detection(
                    msg.machine_id,
                    msg.device_id,
                    msg.seq,
                    msg.timestamp,
                    score,
                    threshold,
                    anomalous,
                    active,
                    started,
                )
            )
        return out


def handle_event_batch(
    bodies: Iterable[str | bytes], detector: StreamingDetector
) -> list[Detection]:
    """Score a batch of IoT Hub message bodies; return detections that *start* an alert."""
    messages: list[TelemetryMessage] = []
    for body in bodies:
        try:
            messages.append(TelemetryMessage.model_validate_json(body))
        except ValidationError as exc:
            log.warning("skipping invalid event", extra={"error": str(exc)[:200]})
    messages.sort(key=lambda m: (m.machine_id, m.timestamp))
    started: list[Detection] = []
    for result in detector.process_batch(messages):
        if result is not None and result.alert_started:
            log.warning("maintenance alert", extra=result.to_dict())
            started.append(result)
    return started
