"""Monte-Carlo evaluation over many seeded run-to-failure simulations.

For every (machine, seed):
1. simulate the run and compute edge features for every window;
2. train the per-machine detector on the first ``train_days`` (healthy) days;
3. score the rest, smooth with k-of-n, group into alert events;
4. measure lead time, false alarms in the remaining healthy period, missed detections.

Two reference detectors are scored on the same data for context:
* ``iforest_raw``   - the same Isolation Forest without smoothing (k=1, n=1);
* ``rms_3sigma``    - a classic RMS > mean + 3 sigma limit with the same smoothing.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from smartfactory.analytics.alerts import alert_events, k_of_n
from smartfactory.analytics.leadtime import evaluate_run
from smartfactory.analytics.model import AnomalyDetector, DetectorConfig
from smartfactory.sensors.simulator import BearingRunToFailureSimulator, preset_config

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EvaluationConfig:
    n_seeds: int = 50
    n_machines: int = 2
    seed_offset: int = 1000
    train_days: float = 7.0
    k: int = 4
    n: int = 6
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    sim_overrides: dict[str, Any] = field(default_factory=dict)


def _outcome(
    alerts: np.ndarray,
    ts: list[datetime],
    eval_start: datetime,
    onset: datetime,
    failure: datetime,
    mask: np.ndarray,
) -> dict[str, Any]:
    events = alert_events(alerts[mask], [t for t, m in zip(ts, mask, strict=True) if m])
    o = evaluate_run(events, eval_start, onset, failure)
    return {
        "detected": o.detected,
        "lead_time_h": o.lead_time_h,
        "false_alarms": o.false_alarms,
        "healthy_days_evaluated": o.healthy_days_evaluated,
        "first_detection": o.first_detection.isoformat() if o.first_detection else None,
    }


def evaluate_single_run(machine_index: int, seed: int, cfg: EvaluationConfig) -> dict[str, Any]:
    sim_cfg = preset_config(machine_index, seed, **cfg.sim_overrides)
    sim = BearingRunToFailureSimulator(sim_cfg)
    df = sim.feature_frame()
    start = sim_cfg.start_time
    eval_start = start + timedelta(days=cfg.train_days)
    if eval_start >= sim.fault_onset:
        raise ValueError("train_days must be shorter than the healthy period")
    ts = list(pd.to_datetime(df["timestamp"]).dt.to_pydatetime())
    train_mask = np.array([t < eval_start for t in ts])
    eval_mask = ~train_mask

    det = AnomalyDetector(sim_cfg.machine_id, cfg.detector).fit(df[train_mask])
    scores = det.score(df)
    flags = scores > det.threshold

    smoothed = k_of_n(flags, cfg.k, cfg.n)
    main = _outcome(smoothed, ts, eval_start, sim.fault_onset, sim.failure_time, eval_mask)
    raw = _outcome(flags, ts, eval_start, sim.fault_onset, sim.failure_time, eval_mask)

    rms_train = df.loc[train_mask, "vib_rms"]
    rms_limit = rms_train.mean() + 3 * rms_train.std()
    rms_alerts = k_of_n(df["vib_rms"].to_numpy() > rms_limit, cfg.k, cfg.n)
    rms = _outcome(rms_alerts, ts, eval_start, sim.fault_onset, sim.failure_time, eval_mask)

    degradation_at_detection = None
    if main["first_detection"]:
        first = datetime.fromisoformat(main["first_detection"])
        degradation_at_detection = float(df.loc[[t == first for t in ts], "degradation"].iloc[0])

    return {
        "machine_id": sim_cfg.machine_id,
        "seed": seed,
        "fault_onset": sim.fault_onset.isoformat(),
        "failure_time": sim.failure_time.isoformat(),
        "degradation_days": (sim.failure_time - sim.fault_onset).total_seconds() / 86400,
        "threshold": det.threshold,
        **main,
        "degradation_at_detection": degradation_at_detection,
        "raw_detected": raw["detected"],
        "raw_lead_time_h": raw["lead_time_h"],
        "raw_false_alarms": raw["false_alarms"],
        "rms_detected": rms["detected"],
        "rms_lead_time_h": rms["lead_time_h"],
        "rms_false_alarms": rms["false_alarms"],
    }


def _job(args: tuple[int, int, EvaluationConfig]) -> dict[str, Any]:
    return evaluate_single_run(*args)


def _stats(values: pd.Series) -> dict[str, float | None]:
    v = values.dropna().astype(float)
    if v.empty:
        return {"mean": None, "median": None, "p10": None, "p90": None, "min": None, "max": None}
    return {
        "mean": round(float(v.mean()), 2),
        "median": round(float(v.median()), 2),
        "p10": round(float(v.quantile(0.10)), 2),
        "p90": round(float(v.quantile(0.90)), 2),
        "min": round(float(v.min()), 2),
        "max": round(float(v.max()), 2),
    }


def summarize(runs: pd.DataFrame) -> dict[str, Any]:
    days = runs["healthy_days_evaluated"].sum()

    def block(prefix: str) -> dict[str, Any]:
        det = runs[f"{prefix}detected"]
        return {
            "runs": len(runs),
            "detected": int(det.sum()),
            "missed": int((~det.astype(bool)).sum()),
            "detection_rate": round(float(det.mean()), 4),
            "lead_time_h": _stats(runs[f"{prefix}lead_time_h"]),
            "false_alarms": int(runs[f"{prefix}false_alarms"].sum()),
            # Not rounded to 4 dp: the ROI model consumes this value.
            "false_alarms_per_machine_day": round(
                float(runs[f"{prefix}false_alarms"].sum() / days), 6
            )
            if days
            else 0.0,
        }

    summary = {
        "healthy_machine_days_evaluated": round(float(days), 1),
        "iforest_k_of_n": block(""),
        "iforest_raw": block("raw_"),
        "rms_3sigma_k_of_n": block("rms_"),
        "per_machine": {},
        "degradation_at_detection": _stats(runs["degradation_at_detection"]),
    }
    for machine, grp in runs.groupby("machine_id"):
        d = grp["healthy_days_evaluated"].sum()
        summary["per_machine"][machine] = {
            "runs": len(grp),
            "detection_rate": round(float(grp["detected"].mean()), 4),
            "lead_time_h": _stats(grp["lead_time_h"]),
            "false_alarms_per_machine_day": round(float(grp["false_alarms"].sum() / d), 6),
        }
    return summary


def _fmt(v: object) -> str:
    return "n/a" if v is None else f"{v:,.1f}" if isinstance(v, float) else str(v)


def _fmt2(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.2f}"


def render_markdown(summary: dict[str, Any], cfg: EvaluationConfig) -> str:
    m = summary["iforest_k_of_n"]
    lt = m["lead_time_h"]
    lines = [
        "# Detection evaluation (SIMULATED data)",
        "",
        "> All numbers come from the seeded bearing run-to-failure simulator in this",
        "> repository, not from the physical IIT Jodhpur pilot. They show how the pipeline",
        "> behaves on synthetic data and depend on the simulator's assumptions.",
        "",
        f"- Runs: {m['runs']} ({cfg.n_machines} machines x {cfg.n_seeds} seeds), "
        f"training on the first {cfg.train_days:g} healthy days of each run",
        f"- Alert rule: Isolation Forest score > calibrated threshold "
        f"(q={cfg.detector.threshold_quantile}) in >= {cfg.k} of the last {cfg.n} windows "
        "(10-minute windows)",
        f"- Healthy machine-days evaluated for false alarms: "
        f"{summary['healthy_machine_days_evaluated']}",
        "",
        "## Headline (Isolation Forest + k-of-n smoothing)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Detection rate | {m['detection_rate']:.1%} ({m['detected']}/{m['runs']}) |",
        f"| Missed detections | {m['missed']} |",
        f"| Lead time before failure, median | {_fmt(lt['median'])} h |",
        f"| Lead time, mean | {_fmt(lt['mean'])} h |",
        f"| Lead time, p10 - p90 | {_fmt(lt['p10'])} - {_fmt(lt['p90'])} h |",
        f"| False alarms per machine-day | {m['false_alarms_per_machine_day']:.4f} "
        f"({m['false_alarms']} total) |",
        "",
        "## Comparison on the same runs",
        "",
        "| Detector | Detection rate | Median lead (h) | False alarms / machine-day |",
        "|---|---|---|---|",
    ]
    names = {
        "iforest_k_of_n": f"Isolation Forest, {cfg.k}-of-{cfg.n}",
        "iforest_raw": "Isolation Forest, no smoothing",
        "rms_3sigma_k_of_n": f"RMS > mean+3σ, {cfg.k}-of-{cfg.n}",
    }
    for key, label in names.items():
        b = summary[key]
        lines.append(
            f"| {label} | {b['detection_rate']:.1%} | {_fmt(b['lead_time_h']['median'])}"
            f" | {b['false_alarms_per_machine_day']:.4f} |"
        )
    lines += [
        "",
        "Without smoothing, 'detections' and lead times are inflated: random single-window",
        "flags that happen to land after fault onset count as detections. Its false-alarm",
        "rate is the number to look at. The RMS limit has no false alarms here but warns",
        "later, because RMS only rises once the defect is well developed.",
        "",
        "## Per machine",
        "",
        "| Machine | Runs | Detection rate | Median lead (h) | False alarms / machine-day |",
        "|---|---|---|---|---|",
    ]
    for mid, b in summary["per_machine"].items():
        lines.append(
            f"| {mid} | {b['runs']} | {b['detection_rate']:.1%} | "
            f"{_fmt(b['lead_time_h']['median'])} | "
            f"{b['false_alarms_per_machine_day']:.4f} |"
        )
    dd = summary["degradation_at_detection"]
    lines += [
        "",
        f"Degradation index at first sustained alert (0 = onset, 1 = failure): "
        f"median {_fmt2(dd['median'])}, p90 {_fmt2(dd['p90'])}.",
        "",
    ]
    return "\n".join(lines)


def evaluate(
    cfg: EvaluationConfig,
    out_dir: str | Path | None = "reports",
    jobs: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    tasks = [
        (m, cfg.seed_offset + s, cfg) for m in range(cfg.n_machines) for s in range(cfg.n_seeds)
    ]
    jobs = jobs if jobs is not None else min(4, os.cpu_count() or 1)
    rows: list[dict[str, Any]] = []
    if jobs <= 1:
        for i, t in enumerate(tasks):
            rows.append(_job(t))
            if progress:
                progress(i + 1, len(tasks))
    else:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            for i, row in enumerate(pool.map(_job, tasks)):
                rows.append(row)
                if progress:
                    progress(i + 1, len(tasks))
    runs = pd.DataFrame(rows)
    summary = summarize(runs)
    summary["config"] = {
        "n_seeds": cfg.n_seeds,
        "n_machines": cfg.n_machines,
        "seed_offset": cfg.seed_offset,
        "train_days": cfg.train_days,
        "k": cfg.k,
        "n": cfg.n,
        "detector": asdict(cfg.detector),
        "sim_overrides": cfg.sim_overrides,
        "data": "simulated",
    }
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        runs.to_csv(out / "evaluation_runs.csv", index=False)
        (out / "evaluation_summary.json").write_text(json.dumps(summary, indent=2, default=str))
        (out / "evaluation.md").write_text(render_markdown(summary, cfg))
    return summary
