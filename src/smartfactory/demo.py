"""End-to-end, in-process demo (no broker, no Azure needed).

simulated Pi edge agents --(in-memory MQTT, with a network outage)--> bridge
--> offline JSONL sink --> per-machine training --> streaming cloud consumer.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from smartfactory.analytics.model import AnomalyDetector, DetectorConfig
from smartfactory.bridge import Bridge, JsonlSink, read_jsonl
from smartfactory.cloud.consumer import StreamingDetector
from smartfactory.edge import EdgeAgent, SqliteBuffer
from smartfactory.mqtt import ExponentialBackoff, InMemoryBroker, InMemoryTransport
from smartfactory.schema import FEATURE_NAMES, TelemetryMessage
from smartfactory.sensors import SimulatedSensor, preset_config

log = logging.getLogger(__name__)


def messages_to_frame(messages: list[TelemetryMessage]) -> pd.DataFrame:
    rows = []
    for m in messages:
        row: dict[str, Any] = {
            "timestamp": m.timestamp,
            "machine_id": m.machine_id,
            "device_id": m.device_id,
            "seq": m.seq,
            **m.features.model_dump(),
        }
        if m.sim is not None:
            row.update(
                degradation=m.sim.degradation,
                fault_active=m.sim.fault_active,
                fault_onset=m.sim.fault_onset,
                failure_time=m.sim.failure_time,
            )
        rows.append(row)
    return pd.DataFrame(rows).sort_values(["machine_id", "timestamp"]).reset_index(drop=True)


def run_demo(
    out_dir: str | Path = "reports/demo",
    n_machines: int = 2,
    seed: int = 7,
    healthy_days: float = 10.0,
    degradation_days: float = 6.0,
    outage_days: tuple[float, float] | None = (3.0, 3.5),
    train_days: float = 7.0,
    k: int = 4,
    n: int = 6,
    buffer_max_messages: int = 50_000,
) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sink_path = out / "telemetry.jsonl"
    sink_path.unlink(missing_ok=True)
    (out / "dead-letter.jsonl").unlink(missing_ok=True)

    broker = InMemoryBroker()
    bridge_tx = InMemoryTransport(broker, "bridge")
    bridge_tx.connect()
    bridge = Bridge(
        bridge_tx, JsonlSink(sink_path), dead_letter=JsonlSink(out / "dead-letter.jsonl")
    )
    bridge.start()

    agents: list[EdgeAgent] = []
    for i in range(n_machines):
        cfg = preset_config(i, seed, healthy_days=healthy_days, degradation_days=degradation_days)
        device = f"pi-m{i + 1}"
        buf_path = out / f"buffer-{device}.sqlite"
        for suffix in ("", "-wal", "-shm"):
            Path(f"{buf_path}{suffix}").unlink(missing_ok=True)
        agent = EdgeAgent(
            device_id=device,
            site="iitj-lab",
            sensor=SimulatedSensor(cfg),
            transport=InMemoryTransport(broker, device),
            buffer=SqliteBuffer(buf_path, buffer_max_messages),
            backoff=ExponentialBackoff(initial_s=60, max_s=1800, jitter=0.0),
        )
        # Back-off is measured in *simulated* seconds so the demo runs instantly.
        agent.clock = lambda a=agent: a.last_window_time.timestamp() if a.last_window_time else 0.0
        agents.append(agent)

    start = agents[0].sensor.sim.config.start_time  # type: ignore[attr-defined]
    max_backlog = 0
    windows = 0
    while True:
        progressed = False
        for agent in agents:
            sensor: SimulatedSensor = agent.sensor  # type: ignore[assignment]
            if sensor.exhausted:
                continue
            day = sensor._next * sensor.sim.config.window_interval_s / 86400
            if outage_days is not None:
                broker.online = not (outage_days[0] <= day < outage_days[1])
            agent.step()
            windows += 1
            progressed = True
            max_backlog = max(max_backlog, len(agent.buffer))
        if not progressed:
            break
    broker.online = True
    edge_stats = []
    for agent in agents:
        agent.ensure_connected()
        agent.publisher.flush()
        edge_stats.append(
            {
                "device_id": agent.device_id,
                "windows": agent.windows_processed,
                "published": agent.publisher.published_total,
                "connect_failures": agent.connect_failures,
                "dropped": agent.buffer.dropped,
                "pending": len(agent.buffer),
            }
        )
        agent.shutdown()
    bridge.close()

    # ---- cloud side: train on the commissioning period, then stream everything
    messages = list(read_jsonl(sink_path))
    df = messages_to_frame(messages)
    model_dir = out / "models"
    for machine, grp in df.groupby("machine_id"):
        healthy = grp[grp["timestamp"] < start + timedelta(days=train_days)]
        AnomalyDetector(str(machine), DetectorConfig()).fit(healthy[list(FEATURE_NAMES)]).save(
            model_dir / f"{machine}.joblib"
        )
    streaming = StreamingDetector.from_model_dir(model_dir, k=k, n=n)
    eval_start = start + timedelta(days=train_days)
    per_machine: dict[str, Any] = {}
    ordered = sorted(messages, key=lambda m: (m.timestamp, m.machine_id))
    batch_size = 256  # mimic Event Hub-triggered Function batches
    for b in range(0, len(ordered), batch_size):
        batch = ordered[b : b + batch_size]
        for m, det in zip(batch, streaming.process_batch(batch), strict=True):
            if det is None or m.timestamp < eval_start:
                continue
            assert m.sim is not None, "demo messages carry simulation ground truth"
            info = per_machine.setdefault(
                m.machine_id,
                {
                    "fault_onset": m.sim.fault_onset.isoformat(),
                    "failure_time": m.sim.failure_time.isoformat(),
                    "alerts": [],
                    "first_detection": None,
                    "lead_time_h": None,
                },
            )
            if det.alert_started:
                info["alerts"].append(m.timestamp.isoformat())
                if m.timestamp >= m.sim.fault_onset and info["first_detection"] is None:
                    info["first_detection"] = m.timestamp.isoformat()
                    info["lead_time_h"] = round(
                        (m.sim.failure_time - m.timestamp).total_seconds() / 3600, 1
                    )
    for info in per_machine.values():
        onset = info["fault_onset"]
        info["false_alarms"] = sum(1 for a in info["alerts"] if a < onset)

    summary = {
        "data": "simulated",
        "windows_generated": windows,
        "outage_days": list(outage_days) if outage_days else None,
        "max_edge_backlog": max_backlog,
        "edge": edge_stats,
        "bridge": vars(bridge.stats),
        "sink_records": len(messages),
        "lossless": len(messages) == windows,
        "machines": per_machine,
    }
    return summary
