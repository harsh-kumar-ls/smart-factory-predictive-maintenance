"""Command-line interface: ``smartfactory <command>`` (or ``python -m smartfactory``)."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from smartfactory.logging_setup import configure_logging

log = logging.getLogger("smartfactory.cli")


# --------------------------------------------------------------------------- helpers
def _install_signal_handlers(stop: threading.Event) -> None:
    def _handler(signum: int, _frame: Any) -> None:
        log.info("shutdown requested", extra={"signal": signal.Signals(signum).name})
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _handler)


def load_features(path: str | Path) -> pd.DataFrame:
    """Load features from a ``simulate`` CSV or a bridge JSONL sink file."""
    path = Path(path)
    if path.suffix == ".jsonl":
        from smartfactory.bridge import read_jsonl
        from smartfactory.demo import messages_to_frame

        return messages_to_frame(list(read_jsonl(path)))
    df = pd.read_csv(path)
    for col in ("timestamp", "fault_onset", "failure_time"):
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], utc=True)
    return df


def _print(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


# --------------------------------------------------------------------------- commands
def cmd_simulate(args: argparse.Namespace) -> int:
    from smartfactory.sensors import BearingRunToFailureSimulator, preset_config

    overrides = {
        k: v
        for k, v in (
            ("healthy_days", args.healthy_days),
            ("degradation_days", args.degradation_days),
        )
        if v
    }
    sim = BearingRunToFailureSimulator(preset_config(args.machine_index, args.seed, **overrides))
    df = sim.feature_frame()
    df["fault_onset"] = sim.fault_onset
    df["failure_time"] = sim.failure_time
    out = Path(args.out or f"data/{sim.config.machine_id}-seed{args.seed}.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    _print(
        {
            "out": str(out),
            "machine_id": sim.config.machine_id,
            "windows": len(df),
            "fault_onset": sim.fault_onset,
            "failure_time": sim.failure_time,
            "data": "simulated",
        }
    )
    return 0


def cmd_train(args: argparse.Namespace) -> int:
    from smartfactory.analytics import AnomalyDetector, DetectorConfig
    from smartfactory.schema import FEATURE_NAMES

    df = load_features(args.features)
    machines = [args.machine_id] if args.machine_id else sorted(df["machine_id"].unique())
    results = []
    for machine in machines:
        grp = df[df["machine_id"] == machine].sort_values("timestamp")
        cutoff = grp["timestamp"].min() + timedelta(days=args.train_days)
        healthy = grp[grp["timestamp"] < cutoff]
        det = AnomalyDetector(
            str(machine), DetectorConfig(threshold_quantile=args.threshold_quantile)
        ).fit(healthy[list(FEATURE_NAMES)])
        path = det.save(Path(args.model_dir) / f"{machine}.joblib")
        results.append(
            {
                "machine_id": machine,
                "model": str(path),
                "threshold": det.threshold,
                "n_train": det.n_train,
                "n_calibration": det.n_calibration,
            }
        )
    _print(results)
    return 0


def cmd_detect(args: argparse.Namespace) -> int:
    from smartfactory.analytics import AnomalyDetector, alert_events, k_of_n, lead_time_hours

    det = AnomalyDetector.load(args.model)
    df = load_features(args.features)
    df = df[df["machine_id"] == det.machine_id].sort_values("timestamp").reset_index(drop=True)
    if df.empty:
        print(f"no rows for machine {det.machine_id}", file=sys.stderr)
        return 1
    df["score"] = det.score(df)
    df["anomalous"] = df["score"] > det.threshold
    df["alert"] = k_of_n(df["anomalous"].to_numpy(), args.k, args.n)
    ts = list(df["timestamp"].dt.to_pydatetime())
    events = alert_events(df["alert"].to_numpy(), ts)
    result: dict[str, Any] = {
        "machine_id": det.machine_id,
        "threshold": det.threshold,
        "windows": len(df),
        "anomalous_windows": int(df["anomalous"].sum()),
        "alert_events": [{"start": e.start, "end": e.end, "windows": e.n_windows} for e in events],
    }
    if "failure_time" in df.columns and "fault_onset" in df.columns:
        onset = df["fault_onset"].iloc[0].to_pydatetime()
        failure = df["failure_time"].iloc[0].to_pydatetime()
        after = [e.start for e in events if onset <= e.start <= failure]
        result["simulated_fault_onset"] = onset
        result["simulated_failure"] = failure
        result["lead_time_h"] = lead_time_hours(min(after) if after else None, failure)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(args.out, index=False)
        result["scores_csv"] = args.out
    _print(result)
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    from smartfactory.analytics import DetectorConfig
    from smartfactory.simulation import EvaluationConfig, evaluate

    cfg = EvaluationConfig(
        n_seeds=args.seeds,
        n_machines=args.machines,
        train_days=args.train_days,
        k=args.k,
        n=args.n,
        detector=DetectorConfig(threshold_quantile=args.threshold_quantile),
    )

    def progress(done: int, total: int) -> None:
        if done % 10 == 0 or done == total:
            log.info("evaluation progress", extra={"done": done, "total": total})

    summary = evaluate(cfg, out_dir=args.out, jobs=args.jobs, progress=progress)
    _print(
        {
            k: summary[k]
            for k in (
                "iforest_k_of_n",
                "iforest_raw",
                "rms_3sigma_k_of_n",
                "healthy_machine_days_evaluated",
            )
        }
    )
    print(
        f"\nreports written to {args.out}/ (evaluation.md, evaluation_summary.json, "
        "evaluation_runs.csv) -- SIMULATED data",
        file=sys.stderr,
    )
    return 0


def cmd_roi(args: argparse.Namespace) -> int:
    from smartfactory.roi import RoiAssumptions, compute_roi, render_markdown

    assumptions = RoiAssumptions.from_toml(args.config)
    source = "the `[detection]` defaults in the config"
    if args.evaluation and Path(args.evaluation).exists():
        assumptions = assumptions.with_evaluation(args.evaluation)
        source = f"the simulated evaluation (`{args.evaluation}`)"
    elif args.evaluation:
        log.warning(
            "evaluation file not found; using config defaults", extra={"path": args.evaluation}
        )
    result = compute_roi(assumptions)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(assumptions, result, source))
    out.with_suffix(".json").write_text(
        json.dumps(
            {
                "assumptions": assumptions.model_dump(),
                "result": result.model_dump(),
                "detection_source": source,
            },
            indent=2,
        )
    )
    _print(result.model_dump())
    print(f"\nreport written to {out}", file=sys.stderr)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from smartfactory.demo import run_demo

    summary = run_demo(out_dir=args.out, n_machines=args.machines, seed=args.seed)
    Path(args.out, "demo_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    _print(summary)
    return 0 if summary["lossless"] else 1


def cmd_edge_run(args: argparse.Namespace) -> int:
    from smartfactory.config import EdgeSettings, MqttSettings
    from smartfactory.edge import EdgeAgent, SqliteBuffer
    from smartfactory.mqtt import PahoTransport

    settings = EdgeSettings()
    updates = {
        k: v
        for k, v in {
            "device_id": args.device_id,
            "machine_id": args.machine_id,
            "sim_seed": args.seed,
            "sim_machine_index": args.machine_index,
            "sim_pace_s": args.pace,
            "sensor_mode": args.sensor,
        }.items()
        if v is not None
    }
    settings = settings.model_copy(update=updates)
    mqtt = MqttSettings()
    if args.host:
        mqtt = mqtt.model_copy(update={"host": args.host})
    if args.port:
        mqtt = mqtt.model_copy(update={"port": args.port})

    sensor: Any
    if settings.sensor_mode == "hardware":
        from smartfactory.sensors.hardware import ADXL345, DS18B20, HardwareSensor

        sensor = HardwareSensor(
            settings.machine_id,
            ADXL345(
                bus_number=settings.i2c_bus,
                rate_hz=settings.adxl345_rate_hz,
                axis=settings.adxl345_axis,
            ),
            DS18B20(),
            samples_per_window=settings.samples_per_window,
            window_interval_s=settings.window_interval_s,
            temperature_interval_s=settings.temperature_interval_s,
        )
        pace = 0.0  # the hardware sensor blocks for one interval per window
    else:
        from smartfactory.sensors import SimulatedSensor, preset_config

        overrides = {
            k: v
            for k, v in (
                ("healthy_days", settings.sim_healthy_days),
                ("degradation_days", settings.sim_degradation_days),
            )
            if v
        }
        overrides["machine_id"] = settings.machine_id
        sensor = SimulatedSensor(
            preset_config(settings.sim_machine_index, settings.sim_seed, **overrides)
        )
        pace = settings.sim_pace_s

    agent = EdgeAgent(
        device_id=settings.device_id,
        site=settings.site,
        sensor=sensor,
        transport=PahoTransport(mqtt.connection(settings.device_id)),
        buffer=SqliteBuffer(settings.buffer_path, settings.buffer_max_messages),
        include_sim_truth=settings.sensor_mode == "simulated",
    )
    stop = threading.Event()
    _install_signal_handlers(stop)
    agent.run(stop_event=stop, pace_s=pace, max_windows=args.max_windows)
    return 0


def cmd_bridge_run(args: argparse.Namespace) -> int:
    from smartfactory.bridge import AzureIoTHubSink, Bridge, JsonlSink
    from smartfactory.config import BridgeSettings, MqttSettings
    from smartfactory.mqtt import ExponentialBackoff, PahoTransport

    settings = BridgeSettings()
    if args.offline:
        settings = settings.model_copy(update={"mode": "offline"})
    mqtt = MqttSettings()
    if args.host:
        mqtt = mqtt.model_copy(update={"host": args.host})
    local = JsonlSink(settings.sink_path)
    if settings.use_azure:
        assert settings.iothub_connection_string is not None
        sink: Any = AzureIoTHubSink(
            settings.iothub_connection_string.get_secret_value(), fallback=local
        )
        log.info(
            "forwarding to Azure IoT Hub (local JSONL fallback)",
            extra={"fallback": settings.sink_path},
        )
    else:
        sink = local
        log.info("offline mode: forwarding to local sink", extra={"path": settings.sink_path})
    transport = PahoTransport(mqtt.connection(settings.client_id))
    bridge = Bridge(
        transport,
        sink,
        dead_letter=JsonlSink(settings.dead_letter_path),
        subscription=settings.subscription,
    )
    bridge.start()
    stop = threading.Event()
    _install_signal_handlers(stop)
    backoff = ExponentialBackoff()
    while not stop.is_set():
        try:
            transport.connect()
            break
        except ConnectionError as exc:
            delay = backoff.next_delay()
            log.warning(
                "broker unavailable", extra={"retry_in_s": round(delay, 1), "error": str(exc)}
            )
            stop.wait(delay)
    while not stop.wait(30):
        log.info("bridge stats", extra=vars(bridge.stats))
    bridge.close()
    log.info("bridge stopped", extra=vars(bridge.stats))
    return 0


# --------------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="smartfactory", description=__doc__)
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--log-format", choices=["json", "text"], default="text")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("simulate", help="simulate one run to failure -> features CSV")
    s.add_argument("--machine-index", type=int, default=0)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--healthy-days", type=float)
    s.add_argument("--degradation-days", type=float)
    s.add_argument("--out")
    s.set_defaults(func=cmd_simulate)

    s = sub.add_parser("train", help="train per-machine Isolation Forest on healthy data")
    s.add_argument("--features", required=True, help="CSV from `simulate` or bridge JSONL")
    s.add_argument("--machine-id")
    s.add_argument("--train-days", type=float, default=7.0)
    s.add_argument("--threshold-quantile", type=float, default=0.99)
    s.add_argument("--model-dir", default="models")
    s.set_defaults(func=cmd_train)

    s = sub.add_parser("detect", help="score features with a trained model")
    s.add_argument("--features", required=True)
    s.add_argument("--model", required=True)
    s.add_argument("--k", type=int, default=4)
    s.add_argument("--n", type=int, default=6)
    s.add_argument("--out")
    s.set_defaults(func=cmd_detect)

    s = sub.add_parser("evaluate", help="Monte-Carlo evaluation over seeded runs")
    s.add_argument("--seeds", type=int, default=50)
    s.add_argument("--machines", type=int, default=2)
    s.add_argument("--train-days", type=float, default=7.0)
    s.add_argument("--k", type=int, default=4)
    s.add_argument("--n", type=int, default=6)
    s.add_argument("--threshold-quantile", type=float, default=0.99)
    s.add_argument("--jobs", type=int)
    s.add_argument("--out", default="reports")
    s.set_defaults(func=cmd_evaluate)

    s = sub.add_parser("roi", help="business-case model -> markdown report")
    s.add_argument("--config", default="config/roi_assumptions.toml")
    s.add_argument("--evaluation", default="reports/evaluation_summary.json")
    s.add_argument("--out", default="reports/roi.md")
    s.set_defaults(func=cmd_roi)

    s = sub.add_parser("demo", help="in-process edge -> MQTT -> bridge -> sink -> detector")
    s.add_argument("--out", default="reports/demo")
    s.add_argument("--machines", type=int, default=2)
    s.add_argument("--seed", type=int, default=7)
    s.set_defaults(func=cmd_demo)

    edge = sub.add_parser("edge", help="edge agent").add_subparsers(dest="edge_cmd", required=True)
    s = edge.add_parser("run", help="run the edge agent (settings from SF_* env vars)")
    s.add_argument("--device-id")
    s.add_argument("--machine-id")
    s.add_argument("--machine-index", type=int)
    s.add_argument("--seed", type=int)
    s.add_argument("--sensor", choices=["simulated", "hardware"])
    s.add_argument("--pace", type=float, help="seconds per simulated window")
    s.add_argument("--max-windows", type=int)
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.set_defaults(func=cmd_edge_run)

    bridge = sub.add_parser("bridge", help="MQTT -> IoT Hub bridge").add_subparsers(
        dest="bridge_cmd", required=True
    )
    s = bridge.add_parser("run", help="run the bridge (settings from SF_BRIDGE_* env vars)")
    s.add_argument("--offline", action="store_true", help="never use Azure, local sink only")
    s.add_argument("--host")
    s.set_defaults(func=cmd_bridge_run)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.log_level, args.log_format)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
