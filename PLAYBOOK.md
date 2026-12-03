# Smart Factory Predictive Maintenance: Project Playbook

This playbook covers the repository at `smart-factory-predictive-maintenance`
(public copy: <https://github.com/Harsh-employwise/smart-factory-predictive-maintenance>).
It explains how the system works, how to run and operate it, what has been measured, and
where the limits are.

> **How this document was checked.** Each behaviour, flag, environment variable and
> number below comes from the source code, configuration, tests or `reports/`.
> Commands were re-run on 2026-12-03 with the project's `.venv` (Python 3.12.14, macOS).
> Generated output went to a scratch directory, so no repository file other than this
> playbook was changed. Re-running `smartfactory evaluate --seeds 50 --machines 2`,
> `smartfactory roi` and `smartfactory demo` gave output **identical** to the committed
> `reports/`. The **Docker stack, a real Mosquitto broker, Azure IoT Hub, the Azure
> Function and Raspberry Pi hardware were not exercised.** Nobody has run those parts
> end to end, so their sections are deployment guidance and are marked as such.
>
> **About the results.** Every detection and lead-time number in this repository comes
> from a **simulator**. No data from the physical IIT Jodhpur lab pilot is in the
> repository. Section 14 maps each resume claim to what the repository actually
> supports.
>
> **Update (2026-12-03): K1 is fixed.** A blank `IOTHUB_DEVICE_CONNECTION_STRING` is now
> treated as unset, so `auto` mode stays offline (regression test in
> `tests/test_config_logging.py`; test count is now 110). README items 1, 2, 3 and 5 in
> Appendix A have been corrected. References to K1 below describe the earlier behaviour.

---

## Table of contents

1. [Executive summary and business problem](#1-executive-summary-and-business-problem)
2. [Architecture](#2-architecture)
3. [Message schema (v1.0)](#3-message-schema-v10)
4. [Edge: sensors, simulator, features, store-and-forward, MQTT](#4-edge-sensors-simulator-features-store-and-forward-mqtt)
5. [Bridge and cloud](#5-bridge-and-cloud)
6. [Analytics](#6-analytics)
7. [Hardware guide (Raspberry Pi)](#7-hardware-guide-raspberry-pi)
8. [Setup and configuration](#8-setup-and-configuration)
9. [Running: Make targets, CLI, Docker, end-to-end demo](#9-running-make-targets-cli-docker-end-to-end-demo)
10. [Evaluation methodology and results](#10-evaluation-methodology-and-results)
11. [Testing and QA](#11-testing-and-qa)
12. [Operations runbook](#12-operations-runbook)
13. [Security, limitations, known issues, roadmap](#13-security-limitations-known-issues-roadmap)
14. [Resume to repository mapping and interview prep](#14-resume-to-repository-mapping-and-interview-prep)
15. [Appendix: README and code disagreements](#appendix-a-readme-and-code-disagreements)

---

## 1. Executive summary and business problem

### The problem

When a rotating machine (a pump or blower) fails without warning, the plant pays three
costs: the line stops for an unplanned period, the repair has to be done as an
emergency, and other parts are often damaged along the way. Rolling-element bearings
are a common cause. A bearing usually degrades for days before it fails, and the
degradation shows up in vibration (impulsive impacts that raise kurtosis and crest
factor first, then RMS) and in temperature. If that precursor is detected early enough,
an unplanned failure can become a planned repair.

### What the repository delivers

An edge-to-cloud predictive-maintenance pipeline that runs **offline on a laptop**:

| Capability | Where | Status |
|---|---|---|
| Raspberry Pi sensor drivers: ADXL345 accelerometer (I2C) and DS18B20 thermometer (1-Wire) | `src/smartfactory/sensors/hardware.py` | Unit-tested against a fake I2C bus and a temporary sysfs tree. Not run on a real Pi in this repository. |
| Seeded, physics-based bearing run-to-failure simulator | `src/smartfactory/sensors/simulator.py` | Tested |
| Edge feature extraction (RMS, peak, crest factor, kurtosis, skewness, temperature mean and slope) | `src/smartfactory/features.py` | Tested against closed-form values and scipy |
| Edge agent with a SQLite write-ahead outbox, bounded drop-oldest buffer, persisted `seq` and exponential reconnect back-off | `src/smartfactory/edge/` | Tested with an in-memory broker |
| MQTT transport (paho-mqtt 2.x) and an in-memory broker | `src/smartfactory/mqtt.py` | Paho path tested against a fake client only |
| Gateway bridge: validation, dead-letter, de-duplication, forwarding to Azure IoT Hub or a JSONL sink | `src/smartfactory/bridge/` | Tested. The Azure sink is tested with a fake `IoTHubDeviceClient`. |
| Isolation Forest detector per machine, with a calibrated threshold, k-of-n alert smoothing and lead-time metrics | `src/smartfactory/analytics/` | Tested |
| Streaming consumer plus an Azure Function (Event Hub trigger) stub | `src/smartfactory/cloud/`, `azure/function_app/` | Consumer tested. The Function was **never deployed**. |
| Monte-Carlo evaluation with baselines | `src/smartfactory/simulation/evaluate.py` | Reproducible (re-run matched `reports/`) |
| ROI model for a 50-machine plant, with a sensitivity grid | `src/smartfactory/roi.py`, `config/roi_assumptions.toml` | Hand-checked in tests |
| CLI `smartfactory`, Makefile, Dockerfile, docker-compose with Mosquitto, GitHub Actions CI | repository root | CLI verified. Docker was not run. |

### Headline results (simulated; caveats in section 10)

| Metric (Isolation Forest + 4-of-6 smoothing, 100 simulated runs) | Value |
|---|---|
| Detection rate | 100 % (100/100, 0 missed) |
| Median lead time before failure | 67.35 h (p10 45.61 h, p90 89.32 h, min 35.86 h) |
| Runs with lead time of at least 48 h | 86 of 100 (computed from `reports/evaluation_runs.csv`) |
| False alarms | 1 in 744.6 healthy machine-days (0.001343 per machine-day) |
| ROI model, 50 machines, default assumptions plus simulated detection | Payback 4.6 months, NPV USD 291,489 over 5 years at 10 % |

---

## 2. Architecture

### 2.1 System diagram

```mermaid
flowchart LR
  subgraph Machine["Each machine (2 in the lab pilot)"]
    ADXL["ADXL345 accelerometer<br/>I2C, configured ODR 3200 Hz<br/>1024-sample burst"]
    DS["DS18B20 thermometer<br/>1-Wire sysfs, every 60 s"]
    SIM["BearingRunToFailureSimulator<br/>(SF_SENSOR_MODE=simulated)"]
    AG["EdgeAgent<br/>features.extract_features<br/>TelemetryMessage v1.0"]
    BUF[("SqliteBuffer outbox<br/>WAL, max 50,000, drop-oldest<br/>persisted seq")]
    ADXL --> AG
    DS --> AG
    SIM -.-> AG
    AG --> BUF
  end
  BUF -- "MQTT 3.1.1 QoS 1<br/>factory/{site}/{device_id}/telemetry" --> MQ[("Mosquitto 2<br/>persistence on")]
  MQ -- "subscribe factory/+/+/telemetry QoS 1" --> BR["Bridge<br/>topic, size, schema, device match,<br/>timestamp plausibility, dedup"]
  BR -- "invalid" --> DL[("dead-letter.jsonl")]
  BR -- "mode azure/auto<br/>azure-iot-device D2C" --> HUB[("Azure IoT Hub")]
  BR -- "mode offline" --> JS[("telemetry.jsonl")]
  HUB -.->|"send failure: fallback"| JS
  HUB -- "built-in Event Hub endpoint<br/>consumer group analytics" --> FN["Azure Function score_telemetry<br/>StreamingDetector<br/>Isolation Forest + k-of-n"]
  JS -- "smartfactory train / detect" --> OFF["Offline training and scoring"]
  OFF -- "models/*.joblib" --> FN
  FN --> AL["Maintenance alert<br/>(log line; CMMS/Teams hook point)"]
```

### 2.2 Message sequence (one window, including an outage)

```mermaid
sequenceDiagram
  autonumber
  participant S as Sensor (HW or simulator)
  participant A as EdgeAgent
  participant B as SqliteBuffer
  participant M as Mosquitto
  participant G as Bridge
  participant H as IoT Hub (or JSONL)
  participant F as Function / StreamingDetector
  S->>A: read_window() returns SensorWindow
  A->>A: extract_features, seq = buffer.next_seq()
  A->>B: put(topic, payload) before any publish
  alt transport connected, or back-off deadline passed and connect() succeeds
    A->>B: peek(200) oldest first
    loop each buffered message
      A->>M: PUBLISH QoS 1
      M-->>A: PUBACK (wait up to 5 s)
      A->>B: ack(ids) deletes acknowledged rows
    end
  else broker unreachable
    A->>A: connect_failures += 1, next attempt after ExponentialBackoff delay
    Note over A,B: message stays in SQLite, oldest dropped beyond the bound
  end
  M->>G: deliver (persistent session, clean_session False)
  G->>G: topic, 64 KiB limit, strict pydantic, device_id equals topic, 2020 to now+5min, dedup
  alt rejected
    G->>G: append to dead-letter.jsonl, stats.invalid += 1
  else duplicate (device_id, seq, timestamp)
    G->>G: stats.duplicates += 1, drop
  else new and valid
    G->>H: send_message with custom properties
    Note over G,H: on Azure error the message goes to the JSONL fallback
  end
  H->>F: batch of event bodies
  F->>F: validate, sort by machine and time, vectorised score, k-of-n
  F-->>F: log "maintenance alert" when an alert starts
```

### 2.3 Module and file inventory

| Path | Lines | Responsibility |
|---|---|---|
| `src/smartfactory/__init__.py` | 7 | `__version__ = "0.1.0"`, `SCHEMA_VERSION = "1.0"` |
| `src/smartfactory/__main__.py` | 3 | `python -m smartfactory` entry point |
| `src/smartfactory/schema.py` | 122 | Pydantic models `FeatureVector`, `SimulationTruth`, `TelemetryMessage`; `FEATURE_NAMES`; topic helpers `telemetry_topic`, `parse_topic`, `TELEMETRY_SUBSCRIPTION` |
| `src/smartfactory/config.py` | 87 | `MqttSettings` (`SF_MQTT_*`), `EdgeSettings` (`SF_*`), `BridgeSettings` (`SF_BRIDGE_*` and `IOTHUB_DEVICE_CONNECTION_STRING`) via pydantic-settings, with an optional `.env` file |
| `src/smartfactory/logging_setup.py` | 68 | `JsonFormatter` (JSON lines), `KeyValueFormatter` (text), `configure_logging` (idempotent; quietens `azure`, `paho` and `urllib3` to WARNING) |
| `src/smartfactory/features.py` | 72 | `vibration_features`, `temperature_features`, `extract_features` |
| `src/smartfactory/mqtt.py` | 248 | `MqttTransport` protocol, `ExponentialBackoff`, `MqttConnectionSettings`, `PahoTransport`, `InMemoryBroker`, `InMemoryTransport` |
| `src/smartfactory/sensors/base.py` | 43 | `SensorWindow` dataclass, `SensorSource` protocol |
| `src/smartfactory/sensors/hardware.py` | 190 | `ADXL345` (smbus2, lazy import), `DS18B20` (sysfs), `HardwareSensor` |
| `src/smartfactory/sensors/simulator.py` | 298 | `SimulationConfig`, `MACHINE_PRESETS` (pump, blower), `preset_config`, `BearingRunToFailureSimulator`, `SimulatedSensor` |
| `src/smartfactory/edge/agent.py` | 161 | `EdgeAgent`: acquire, extract, buffer, connect with back-off, flush, graceful shutdown |
| `src/smartfactory/edge/buffer.py` | 126 | `SqliteBuffer`: outbox table, `meta` table (seq, dropped), bounded drop-oldest |
| `src/smartfactory/edge/publisher.py` | 60 | `StoreAndForwardPublisher`: oldest-first publish, delete after ack, stop at first failure |
| `src/smartfactory/bridge/bridge.py` | 113 | `Bridge`, `BridgeStats`, `MIN_TIMESTAMP`: the validation and dedup pipeline |
| `src/smartfactory/bridge/sinks.py` | 146 | `Sink` protocol, `MemorySink`, `JsonlSink`, `read_jsonl`, `FanoutSink`, `AzureIoTHubSink`, `dead_letter_record` |
| `src/smartfactory/cloud/consumer.py` | 126 | `Detection`, `StreamingDetector`, `handle_event_batch` |
| `src/smartfactory/analytics/model.py` | 158 | `DetectorConfig`, `AnomalyDetector` (log, scaler and Isolation Forest pipeline, calibration, joblib persistence), `LOG_FEATURES` |
| `src/smartfactory/analytics/alerts.py` | 71 | `k_of_n` (vectorised), `KOfNSmoother` (streaming), `AlertEvent`, `alert_events` |
| `src/smartfactory/analytics/leadtime.py` | 61 | `lead_time_hours`, `RunOutcome`, `evaluate_run`: definitions of detection, false alarm and missed detection |
| `src/smartfactory/simulation/evaluate.py` | 296 | `EvaluationConfig`, `evaluate_single_run`, `summarize`, `render_markdown`, `evaluate` (process pool) |
| `src/smartfactory/roi.py` | 240 | `RoiAssumptions` (TOML), `compute_roi`, `sensitivity`, `render_markdown` |
| `src/smartfactory/demo.py` | 181 | `run_demo`: an in-process end-to-end run with an outage; `messages_to_frame` |
| `src/smartfactory/cli.py` | 433 | argparse CLI: `simulate`, `train`, `detect`, `evaluate`, `roi`, `demo`, `edge run`, `bridge run` |
| `azure/function_app/function_app.py` | 41 | Python v2-model Event Hub-triggered Function `score_telemetry` (stub) |
| `azure/function_app/host.json` | 7 | Functions host v2.0, extension bundle `[4.*, 5.0.0)` |
| `azure/function_app/requirements.txt` | 2 | `azure-functions`, `smartfactory-pdm` |
| `config/roi_assumptions.toml` | 42 | All business-case inputs |
| `config/mosquitto/mosquitto.conf` | 8 | Local broker: listener 1883, anonymous, persistence, `max_queued_messages 10000` |
| `docker-compose.yml` | 65 | `broker`, `edge-m1`, `edge-m2`, `bridge` and four named volumes |
| `Dockerfile` | 22 | `python:3.12-slim`, non-root user uid 10001, `ENTRYPOINT ["smartfactory", "--log-format", "json"]` |
| `Makefile` | 44 | Developer targets (section 9.1) |
| `.github/workflows/ci.yml` | 46 | CI jobs `lint-test` (matrix 3.11, 3.12) and `docker` |
| `.env.example` | n/a | Template for environment variables (placeholders only) |
| `tests/` | 17 files | 110 tests (section 11) |
| `reports/` | n/a | Committed evaluation, ROI and demo outputs (section 10) |

---

## 3. Message schema (v1.0)

Source: `src/smartfactory/schema.py`. Every model sets
`ConfigDict(extra="forbid", frozen=True, strict=True)`:

- unknown fields are rejected;
- instances are immutable;
- **strict typing**: `"7"` or `true` is not coerced to an int, an epoch integer is not
  accepted as a timestamp, and `"0.5"` is not accepted as a float. A JSON *integer* is
  still accepted for a float field, so `"sample_rate_hz": 3200` is valid (test
  `test_schema_still_accepts_integer_json_for_float_fields`).

### 3.1 Topic

| Item | Value |
|---|---|
| Publish topic | `factory/{site}/{device_id}/telemetry` (`telemetry_topic`) |
| Bridge subscription | `factory/+/+/telemetry` (`TELEMETRY_SUBSCRIPTION`) |
| Topic parsing | regex `^factory/([^/]+)/([^/]+)/telemetry$` returns `(site, device_id)`. Deeper paths such as `factory/a/b/c/telemetry` return `None`. |
| QoS | 1 on both publish and subscribe |

### 3.2 `TelemetryMessage` (top level)

| Field | Type | Required | Validation |
|---|---|---|---|
| `schema_version` | `Literal["1.0"]` | defaults to `"1.0"` | Any other value is rejected |
| `device_id` | str | yes | regex `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (1 to 64 characters, alphanumeric first) |
| `machine_id` | str | yes | same regex |
| `seq` | int | yes | `>= 0`, strict int (bool and string rejected) |
| `timestamp` | datetime | yes | Must be timezone-aware (a naive ISO string is rejected); strict (an epoch int is rejected) |
| `window_seconds` | float | yes | `> 0` |
| `sample_rate_hz` | float | yes | `> 0` |
| `n_samples` | int | yes | `> 1`, strict int (`1024.0` rejected) |
| `features` | `FeatureVector` | yes | see 3.3 |
| `sim` | `SimulationTruth` or null | no | Omitted from JSON when absent (`to_json` uses `exclude_none=True`) |
| model rule | n/a | n/a | `window_seconds` must equal `n_samples / sample_rate_hz` within `rel_tol=1e-3` |

### 3.3 `FeatureVector` (`features`)

| Field | Unit | Validation |
|---|---|---|
| `vib_rms` | g | `>= 0`, finite |
| `vib_peak` | g | `>= 0`, finite |
| `vib_crest_factor` | ratio | `>= 0`, finite |
| `vib_kurtosis` | Pearson (Gaussian = 3) | `>= 0`, finite |
| `vib_skewness` | n/a | finite |
| `temp_mean` | °C | `-55 <= x <= 125` (DS18B20 range), finite |
| `temp_slope` | °C per hour | finite |

The order in `FEATURE_NAMES` (which is also the model input order) is: `vib_rms, vib_peak,
vib_crest_factor, vib_kurtosis, vib_skewness, temp_mean, temp_slope`.

### 3.4 `SimulationTruth` (`sim`, simulator only)

| Field | Type | Validation |
|---|---|---|
| `run_id` | str | e.g. `M1-seed7` |
| `degradation` | float | `0 <= d <= 1` |
| `fault_active` | bool | strict |
| `fault_onset` | datetime | strict (the timezone check applies only to the top-level `timestamp`) |
| `failure_time` | datetime | strict |

`sim` carries ground truth for evaluation and is **never used as a model input**. In
`smartfactory edge run` it is included only when `sensor_mode == "simulated"`.

### 3.5 Example (actual first line of a demo sink, `M1`, seed 7)

```json
{"schema_version":"1.0","device_id":"pi-m1","machine_id":"M1","seq":0,"timestamp":"2025-01-06T00:00:00Z","window_seconds":0.32,"sample_rate_hz":3200.0,"n_samples":1024,"features":{"vib_rms":0.04490237624230443,"vib_peak":0.12704965518510258,"vib_crest_factor":2.8294639575311322,"vib_kurtosis":2.6296692992633237,"vib_skewness":-0.22265038120061192,"temp_mean":31.70522927915016,"temp_slope":1.17383295470683},"sim":{"run_id":"M1-seed7","degradation":0.0,"fault_active":false,"fault_onset":"2025-01-16T00:00:00Z","failure_time":"2025-01-22T00:00:00Z"}}
```

Measured sizes over the demo output: about **555 bytes** per line with `sim`, and a median of
**412 bytes** without it (first 500 messages).

### 3.6 Dedup key and versioning

- **Dedup key:** `TelemetryMessage.dedup_key = (device_id, seq, timestamp)`. A QoS 1
  redelivery is byte-identical, so it matches the key. The timestamp is part of the key
  so that a re-flashed Pi whose `seq` restarted at 0 is **not** mistaken for a
  redelivery (QA fix; test `test_bridge_does_not_drop_new_data_after_device_seq_reset`).
- **Versioning:** `schema_version` is a literal. A consumer rejects versions it does not
  understand instead of misreading them. A v2 schema would need a new model and a bridge
  that accepts both. No such code exists yet.

### 3.7 Bridge rejection (dead-letter) reasons

Checked in this order in `Bridge.handle`. Each rejection increments `stats.invalid`,
logs a WARNING `invalid telemetry`, and appends a dead-letter record when a dead-letter
sink is configured.

| # | Check | `error` text written to the dead-letter file |
|---|---|---|
| 1 | Topic does not match `factory/<site>/<device>/telemetry` | `unexpected topic` |
| 2 | Payload larger than `max_payload_bytes` (default 64 × 1024 = 65,536) | `payload larger than 65536 bytes` |
| 3 | Pydantic validation fails (JSON syntax, missing or extra field, wrong type, range, naive timestamp, NaN, window inconsistency, schema version) | The full pydantic `ValidationError` text, e.g. `1 validation error for TelemetryMessage ... schema_version Input should be '1.0'` |
| 4 | `device_id` in the payload is not the device segment of the topic | `device_id does not match topic` |
| 5 | `timestamp < 2020-01-01T00:00:00Z` (`MIN_TIMESTAMP`; usually an unsynchronised Pi clock, since the Pi has no RTC) | `timestamp before 2020 (device clock not set?)` |
| 6 | `timestamp > clock() + 5 minutes` | `timestamp in the future` |

Dead-letter record format (`dead_letter_record`): one JSON object per line with
`{"topic": ..., "error": ..., "payload": <utf-8, invalid bytes replaced, truncated to 4096 characters>}`.

Two outcomes are **not** dead-lettered:
- duplicates: counted in `stats.duplicates` and silently dropped;
- sink write errors: counted in `stats.sink_errors` and logged with `log.exception`. The
  message is **not** stored anywhere (see known issue K2).

---

## 4. Edge: sensors, simulator, features, store-and-forward, MQTT

### 4.1 Sensor abstraction

`SensorWindow` (`sensors/base.py`) holds one acquisition window: `timestamp`,
`vibration_g` (1-D array), `sample_rate_hz`, `temperature_c` (1-D array),
`temperature_interval_s`, and optional `truth`. `window_seconds` is derived as
`vibration_g.size / sample_rate_hz`.

A `SensorSource` exposes `machine_id`, `read_window()` (which returns `None` when the
source is exhausted) and `close()`.

### 4.2 Hardware sensors (`sensors/hardware.py`)

**ADXL345** (I2C via `smbus2`, imported lazily; install the `[pi]` extra):

| Item | Value in code |
|---|---|
| Address | `0x53` (SDO tied to GND) |
| Device ID check | `REG_DEVID 0x00` must read `0xE5`; otherwise `RuntimeError` |
| Data rate | `REG_BW_RATE 0x2C` ← code from `BW_RATE_CODES = {3200: 0x0F, 1600: 0x0E, 800: 0x0D, 400: 0x0C, 200: 0x0B, 100: 0x0A}`. Any other `rate_hz` raises `ValueError`. |
| Format | `REG_DATA_FORMAT 0x31` ← `0x0B` (FULL_RES, ±16 g) |
| Power | `REG_POWER_CTL 0x2D` ← `0x08` (measure mode) |
| Scale | `0.0039` g/LSB, little-endian two's-complement decode of X0..Z1 |
| Axis | `x`, `y` or `z` (default `z`); any other value raises `ValueError` |
| Burst | `read_burst(n)` reads 6 bytes from `0x32` per sample and keeps the chosen axis. It sleeps `1/rate_hz` between reads **only if that period is longer than 0.5 ms**. At 3200 Hz (0.3125 ms) and 1600 Hz (0.625 ms is longer, so it sleeps) the behaviour therefore differs: **at 3200 Hz reads are not paced at all**. |

**DS18B20** (Linux `w1-gpio`/`w1-therm` sysfs):

| Item | Value in code |
|---|---|
| Discovery | first match of `/sys/bus/w1/devices/28-*/w1_slave` (sorted), or an explicit `device_path` |
| Parse | line 1 must end in `YES` (CRC). Line 2 must contain `t=<millidegrees>`. |
| Rejections | CRC failure, missing `t=`, and exactly `85.0 °C` (the power-on reset value) |
| Retries | `read_c(retries=3)` with `0.2 s` sleeps, then `RuntimeError` |

**HardwareSensor.read_window()** takes `n_temp = max(1, round(window_interval_s /
temperature_interval_s))` temperature readings, sleeping `temperature_interval_s` between
them (`n_temp - 1` sleeps). It then reads a burst of `samples_per_window` vibration
samples. The timestamp is the wall clock **after** the burst. With the defaults (600 s,
60 s, 1024 samples) that is 10 readings and 9 × 60 s = 540 s of sleep, plus the sensor
read times. One window therefore takes a little over 540 s, **not exactly 600 s**
(see known issue K6).

### 4.3 Simulator (`sensors/simulator.py`)

A deterministic generator of acquisition windows for one rolling-element-bearing run
to failure. Every window uses its own RNG seeded with `[seed, crc32(machine_id), index]`,
so streaming output (`SimulatedSensor`) and random access (`window(i)`) are bit-identical.
Tests check this.

#### Parameters (`SimulationConfig`, defaults)

| Group | Parameter | Default | Meaning |
|---|---|---|---|
| Identity | `machine_id`, `seed`, `start_time` | `M1`, `0`, `2025-01-06T00:00Z` (a Monday) | `start_time` must be timezone-aware |
| Acquisition | `sample_rate_hz` | 3200 | ADXL345 maximum output data rate |
| | `samples_per_window` | 1024 (≥ 64) | so a window lasts 0.32 s |
| | `window_interval_s` | 600 | one burst every 10 min, so 144 windows per day |
| | `temperature_interval_s` | 60 | 10 temperature samples per window |
| Timeline | `healthy_days` / `degradation_days` | `None`, so drawn from the RNG | |
| | `healthy_days_range` | (10, 18) days | uniform |
| | `degradation_days_range` | (4, 8) days | uniform |
| | `degradation_shape` g | 4.0 | |
| Kinematics | `shaft_hz`, `bpfo_order`, `resonance_hz` | 24.75, 3.58, 1150 | resonance must be below Nyquist |
| | `ring_decay_s` | 0.0015 | decay constant of each impulse ring |
| Amplitudes (g) | `base_vibration_g`, `noise_g` | 0.08, 0.03 | |
| | `impulse_g_at_failure` | 1.0 | |
| | `noise_growth_at_failure` | 2.0 | noise × (1 + 2d) |
| | `transient_probability` | 0.004 | benign knock in 0.4 % of windows |
| | `transient_g` | (0.4, 1.4) | |
| Temperature (°C) | `ambient_c`, `ambient_daily_amplitude_c` | 27.0, 3.0 | |
| | `self_heating_c` | 12.0 | |
| | `thermal_time_constant_s` | 2700 | first-order housing lag |
| | `temp_rise_at_failure_c` | 15.0 | |
| | `temp_noise_c` | 0.15 | |

#### Machine presets (`preset_config(machine_index, seed)`; machines alternate)

| Index | ID | Preset | shaft_hz (rpm) | bpfo_order, so BPFO | resonance_hz | base_vibration_g | noise_g | self_heating_c |
|---|---|---|---|---|---|---|---|---|
| 0, 2, 4, … | M1, M3, … | pump (4-pole motor, 6205-type bearing) | 24.75 (1485) | 3.58, so 88.6 Hz | 1150 | 0.08 | 0.03 | 12 |
| 1, 3, 5, … | M2, M4, … | blower (2-pole motor) | 49.2 (2950) | 3.05, so 150.1 Hz | 1400 | 0.12 | 0.04 | 16 |

#### Physics per window (index i, t₀ = i × window_interval_s)

- **Degradation index:** τ = clip((t − onset)/(failure − onset), 0, 1),
  **d(τ) = (e^{gτ} − 1)/(e^{g} − 1)** with g = 4. Initiation is slow and damage then
  accelerates. d = 1 at failure.
- **Load:** 1.0 from 06:00 to 22:00, 0.6 at night, 0.45 all day on Sunday. This is
  multiplied by a per-run `load_bias ~ N(1, 0.05)` and a per-window factor `(1 + N(0, 0.03))`.
- **Shaft signature:** `A·sin(ωt+φ₀) + 0.4·A·sin(2ωt+φ₁)`, where A = base_vibration_g × load
  and ω = 2π·shaft_hz.
- **Broadband noise:** `N(0, noise_g·(0.8 + 0.2·load)·(1 + noise_growth_at_failure·d))`.
- **Outer-race defect** (only when d > 0): an impulse train with period
  1/(bpfo_order·shaft_hz). It starts at a random phase and has slip jitter
  N(0, slip·period), where slip ~ U(0.01, 0.02) per run. Impulse amplitude is
  `impulse_g_at_failure · d · U(0.7, 1.3)`. Each impulse is convolved with a ring
  `exp(−t/ring_decay_s)·sin(2π·resonance_hz·t)` that is 29 samples long
  (`ceil(6·0.0015·3200)`).
- **Benign transient:** with probability 0.004 per window, one knock of
  U(0.4, 1.4) g with a random sign, ringing at 1.5 × the ring kernel.
- **Gravity:** `+1.0 g` is added (and removed again by feature extraction).
- **Temperature:** 10 samples at 60 s spacing that end at t₀:
  `27 + 3·sin(2π(hour − 9)/24) + self_heating_c·lagged_load + 15·d + N(0, 0.15)`.
  `lagged_load` convolves the load with an exponential kernel (time constant 2700 s,
  300 s steps, lags up to 5τ).
- **Run length:** `n_windows = floor(failure_s / window_interval_s) + 1`. A
  `SimulatedSensor` returns `None` after the last window (failure).

### 4.4 Feature definitions (`features.py`)

Vibration features are computed on the AC component `ac = x − mean(x)`. This removes
gravity and sensor offset.

| Feature | Formula |
|---|---|
| `vib_rms` | √(m₂), m₂ = mean(ac²) |
| `vib_peak` | max \|ac\| |
| `vib_crest_factor` | peak / rms |
| `vib_kurtosis` | m₄ / m₂² (Pearson; Gaussian noise ≈ 3; impacts raise it) |
| `vib_skewness` | m₃ / m₂^1.5 |
| `temp_mean` | mean(T) |
| `temp_slope` | least-squares slope (`np.polyfit` degree 1) of T against time in hours, where sample k is at k·interval_s/3600. It is 0.0 when there is only one sample. |

Guards: the vibration window must be 1-D with at least 2 samples, all finite, or
`ValueError` is raised. If m₂ < 1e-12 (a constant signal), crest, kurtosis and skewness
are returned as 0.0. Temperature must be non-empty and 1-D with `interval_s > 0`.
`extract_features` returns a validated `FeatureVector`, so an out-of-range temperature
(such as 300 °C) raises a pydantic `ValidationError`, which is a subclass of
`ValueError`.

### 4.5 Edge agent loop (`edge/agent.py`)

`EdgeAgent.step()`:
1. `window = sensor.read_window()`. `None` means the sensor is exhausted and `step` returns `False`.
2. `build_message`: extract features and build a `TelemetryMessage` with
   `seq = buffer.next_seq()`. If this raises `ValueError` (a NaN sample, a temperature
   out of range, or a pydantic error), the window is **skipped**: `invalid_windows += 1`,
   a WARNING `skipping invalid window` is logged, and the agent keeps running. This is a
   QA fix. Before it, one bad I2C read killed the agent.
3. `buffer.put(topic, json_bytes)`. This is a write-ahead: it happens **before** any publish.
4. `ensure_connected()`. If connected, or the back-off deadline has passed and
   `transport.connect()` succeeds, it calls `publisher.flush()`.
5. `windows_processed += 1`.

`run(stop_event, pace_s, max_windows)` loops until the stop event fires, `max_windows`
is reached or the sensor is exhausted. Between windows it waits `pace_s` with
`stop_event.wait`, which wakes immediately on a signal. It always calls `shutdown()` at
the end.

### 4.6 Store-and-forward buffer (`edge/buffer.py`)

| Property | Implementation |
|---|---|
| Storage | SQLite file (`SF_BUFFER_PATH`, default `data/edge-buffer.sqlite`, relative to the working directory). The parent directory is created if needed. `:memory:` is used in tests. |
| Durability mode | `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL` (file-backed only) |
| Tables | `outbox(id INTEGER PK AUTOINCREMENT, topic TEXT, payload BLOB, qos INTEGER DEFAULT 1, created_at REAL DEFAULT julianday('now'))` and `meta(key TEXT PK, value INTEGER)` |
| Bound | `max_messages` (`SF_BUFFER_MAX_MESSAGES`, default **50,000**, must be ≥ 1). At 144 windows per day that is about 347 days of backlog per device. |
| Drop policy | **Drop oldest.** On each `put`, if the row count exceeds the bound, the oldest `overflow` rows by `id` are deleted in the same transaction and `meta['dropped']` is incremented. |
| Sequence | `next_seq()` reads and increments `meta['seq']` inside `BEGIN IMMEDIATE`. It starts at 0 and **survives restarts**. |
| Read and ack | `peek(limit)` returns the oldest rows. `ack(ids)` deletes them by id. |
| Thread safety | One connection (`check_same_thread=False`) guarded by a `threading.Lock` |
| Inspection | `len(buffer)` gives the pending count. `buffer.dropped` gives the drop counter. |

The drop counter is **not logged** by the agent (see K5). To read it on a device:

```bash
sqlite3 data/edge-buffer.sqlite "SELECT key, value FROM meta; SELECT COUNT(*) FROM outbox;"
```

Verified with a run against a closed port (5 windows, nothing published):
`outbox` holds 5 rows and `meta` holds `seq|5`.

### 4.7 Publisher (`edge/publisher.py`)

`StoreAndForwardPublisher(batch_size=200, ack_timeout_s=5.0, qos=1)`. `flush()` repeats
three steps while the transport is connected: `peek(200)`, publish each message
oldest-first, and `ack` the ones that were acknowledged. It **stops at the first
failure** so that order is preserved, and the failed message stays at the head of the
queue. Delivery is therefore **at-least-once**: a message can be published, lose its
PUBACK, and be sent again.

### 4.8 MQTT transport and reconnect back-off (`mqtt.py`)

`PahoTransport` (paho-mqtt 2.x):

| Setting | Value |
|---|---|
| API | `CallbackAPIVersion.VERSION2`, protocol `MQTTv311` |
| Session | `clean_session=False`, so the broker keeps QoS 1 session state (for the bridge's subscription) across reconnects |
| Client ID | Edge: the `device_id`. Bridge: `SF_BRIDGE_CLIENT_ID` (default `sf-bridge`). **IDs must be unique per broker.** |
| Keepalive | `SF_MQTT_KEEPALIVE`, default 30 s |
| Auth | `username_pw_set` if `SF_MQTT_USERNAME` is non-empty |
| TLS | `tls_set(ca_certs=SF_MQTT_CA_CERTS, tls_version=PROTOCOL_TLS_CLIENT)` if `SF_MQTT_TLS=true` |
| Auto-reconnect | `reconnect_delay_set(1, 60)` once the network loop is running. Subscriptions are re-issued in `on_connect`. |
| Publish | Returns `False` when not connected or when `rc != MQTT_ERR_SUCCESS`. For QoS 1 it waits up to `timeout` (5 s) for `is_published()`. |
| `connect()` | First call: a socket connect (an `OSError` becomes `ConnectionError`), `loop_start()`, then up to 10 s waiting for CONNACK. Later calls, while the loop runs, wait at most 1 s for paho's auto-reconnect and otherwise raise `ConnectionError`. |
| Handler safety | Exceptions in message handlers are logged and swallowed so that paho's network thread survives. |
| Refused CONNACK | `reason_code.is_failure` logs a WARNING and does not mark the transport connected. |

`ExponentialBackoff` (agent side, and the bridge's initial connect loop):

| Parameter | Default |
|---|---|
| `initial_s` | 1.0 |
| `max_s` | 60.0 |
| `multiplier` | 2.0 |
| `jitter` | 0.1 (multiplicative, uniform ±10 %) |

Delay = `min(max_s, initial_s × multiplier^attempts)` × (1 ± jitter), clamped to
[0, max_s × (1 + jitter)], so at most 66 s. Without jitter the sequence is
`1, 2, 4, 8, 16, 32, 60, 60, …` (verified). `reset()` after a successful connect sets the
attempt count back to 0.

QA fix: `2.0 ** 1024` overflows a float after roughly 1,024 attempts, which is about
17 h at the 60 s cap. The code now catches `OverflowError`; test
`test_backoff_survives_a_long_outage` runs 5,000 attempts.

`InMemoryBroker` / `InMemoryTransport` provide synchronous, in-process MQTT with
topic-filter matching (`paho.mqtt.client.topic_matches_sub`) and an `online` switch used
to simulate outages. The demo and the tests use them.

### 4.9 Shutdown

1. `SIGINT` and `SIGTERM` set a `threading.Event` (`_install_signal_handlers` in
   `cli.py`). The log shows `shutdown requested signal=SIGTERM`.
2. The loop exits, and `EdgeAgent.shutdown(drain_timeout_s=5.0)` runs once (it is
   idempotent). If the agent is connected, it keeps flushing for up to 5 s. It logs
   `edge agent stopping` with `pending_persisted` and `published`, disconnects, closes
   the SQLite buffer and closes the sensor.
3. Anything not flushed stays in SQLite and is sent on the next start.

Caveat: in **hardware** mode `read_window()` blocks in `time.sleep` for up to one window
interval, and the stop event is only checked between windows. A SIGTERM is therefore
honoured only once the current window finishes (see K7). Captured shutdown log from a
simulated run:

```
INFO    smartfactory.edge.agent: edge agent started device_id=pi-m1 topic=factory/iitj-lab/pi-m1/telemetry
WARNING smartfactory.edge.agent: connect failed; buffering device_id=pi-m1 retry_in_s=0.96 pending=1 error=mqtt connect failed: [Errno 61] Connection refused
INFO    smartfactory.edge.agent: edge agent stopping device_id=pi-m1 pending_persisted=5 published=0
```

(Command: `SF_BUFFER_PATH=<scratch>/edge.sqlite smartfactory edge run --host 127.0.0.1 --port 1 --pace 0 --max-windows 5`.
Port 1 is closed, so every connect fails and all 5 windows stay buffered.)

---

## 5. Bridge and cloud

### 5.1 Bridge pipeline (`bridge/bridge.py`)

```mermaid
flowchart TD
  IN["MQTT message (topic, payload)"] --> T{"topic matches<br/>factory/+/+/telemetry?"}
  T -- no --> DL["dead-letter + invalid++"]
  T -- yes --> SZ{"payload <= 65536 bytes?"}
  SZ -- no --> DL
  SZ -- yes --> V{"strict pydantic<br/>validation ok?"}
  V -- no --> DL
  V -- yes --> D{"device_id == topic device?"}
  D -- no --> DL
  D -- yes --> TS{"2020-01-01 <= timestamp<br/><= now + 5 min?"}
  TS -- no --> DL
  TS -- yes --> DUP{"(device_id, seq, timestamp)<br/>seen?"}
  DUP -- yes --> DROP["duplicates++ (dropped)"]
  DUP -- no --> W["sink.write(msg)"]
  W -- exception --> SE["sink_errors++ (message not stored)"]
  W -- ok --> OK["remember key (bounded 100,000)<br/>forwarded++"]
```

| Parameter (`Bridge.__init__`) | Default |
|---|---|
| `subscription` | `factory/+/+/telemetry` (env `SF_BRIDGE_SUBSCRIPTION`) |
| `dedup_window` | 100,000 keys in an `OrderedDict`; the oldest key is evicted first. At 50 machines × 144 windows per day that is about 13.9 days. **Kept in memory only and lost when the bridge restarts.** |
| `max_payload_bytes` | 65,536 |
| `max_future_skew` | 5 minutes |
| `clock` | `datetime.now(UTC)` (injectable for tests) |

`handle()` runs under a lock. `BridgeStats` has the counters `received`, `forwarded`,
`duplicates`, `invalid` and `sink_errors`. `smartfactory bridge run` logs them every
30 s (`bridge stats`) and on stop (`bridge stopped`).

Verified behaviour (scratch script): sending a topic mismatch, a bad topic, schema `2.0`,
an inconsistent window, a valid message and the same message again gives
`{'received': 6, 'forwarded': 1, 'duplicates': 1, 'invalid': 4, 'sink_errors': 0}`.

### 5.2 Sinks (`bridge/sinks.py`)

| Sink | Behaviour |
|---|---|
| `JsonlSink(path)` | Append-only JSON lines. The parent directory is created. It flushes after every line and is thread-safe. `write_raw` is used for dead-letter records. |
| `MemorySink` | A list. Used in tests. |
| `FanoutSink(*sinks)` | Writes to every sink. Exported but not used by the CLI. |
| `AzureIoTHubSink(connection_string, fallback)` | Lazily imports `azure.iot.device`. Builds `IoTHubDeviceClient.create_from_connection_string` and connects lazily on the first write. |
| `read_jsonl(path)` | Yields validated `TelemetryMessage`s from a sink file. `train` and `detect` accept `.jsonl` files through it. |

### 5.3 Azure IoT Hub forwarding

For each message, `AzureIoTHubSink.write` builds `azure.iot.device.Message(json,
content_encoding="utf-8", content_type="application/json")` with:

| Message attribute | Value |
|---|---|
| `custom_properties["schema_version"]` | `"1.0"` |
| `custom_properties["machine_id"]` | e.g. `M1` |
| `custom_properties["source_device_id"]` | e.g. `pi-m1` |
| `message_id` | `"{device_id}:{seq}"` (does not include the timestamp; see K4) |

The bridge authenticates as **one** IoT Hub device: the gateway identity. Machine
identity travels in the payload and in the application properties, so IoT Hub routing
can filter on `machine_id` or `$body.machine_id`.

On any exception from connect or send, the sink increments `failed`, sets
`_connected = False` (so the next write reconnects), logs a WARNING `iot hub send
failed`, and writes the message to the `fallback` sink. If there is no fallback, it
re-raises. In `bridge run` the fallback is always the local `JsonlSink` at
`SF_BRIDGE_SINK_PATH`. Messages that go to the fallback are **not replayed** to IoT Hub
automatically (see K3).

### 5.4 Bridge mode selection (`config.BridgeSettings.use_azure`)

| `SF_BRIDGE_MODE` | Connection string | Result |
|---|---|---|
| `offline` (or `bridge run --offline`) | any | JSONL sink only |
| `auto` (default) | variable **not set** | JSONL sink only |
| `auto` | variable set to a non-blank value | Azure sink with JSONL fallback. A blank or whitespace-only value is treated as unset (offline); before the K1 fix it crashed the bridge at startup. |
| `azure` | not set | `ValueError: mode=azure requires IOTHUB_DEVICE_CONNECTION_STRING` |
| `azure` | set | Azure sink with JSONL fallback |

The connection string is read from `IOTHUB_DEVICE_CONNECTION_STRING` or
`SF_BRIDGE_IOTHUB_CONNECTION_STRING` (both verified). It is stored as a `SecretStr`, so
it prints as `**********`.

### 5.5 Azure Function stub (`azure/function_app/`)

- Python v2 programming model (`func.FunctionApp()`), function `score_telemetry`.
- Trigger: `event_hub_message_trigger(arg_name="events",
  event_hub_name="%IOTHUB_EVENTHUB_NAME%", connection="IOTHUB_EVENTHUB_CONNECTION",
  cardinality="many", consumer_group="analytics")`. **The `analytics` consumer group
  must exist** on the hub's built-in endpoint.
- At import time it builds `StreamingDetector.from_model_dir(SF_MODEL_DIR or "models",
  k=SF_ALERT_K or 4, n=SF_ALERT_N or 6)`. It raises `FileNotFoundError` if no `*.joblib`
  files are present.
- For each batch it calls `handle_event_batch(bodies, detector)` and
  `logging.warning("maintenance alert: %s", ...)` for every alert that *starts*. The code
  comment marks this as the hook point for CMMS, Teams, email or Cosmos DB integrations.
  None of those is implemented.
- App settings it reads: `IOTHUB_EVENTHUB_CONNECTION`, `IOTHUB_EVENTHUB_NAME`,
  `SF_MODEL_DIR`, `SF_ALERT_K`, `SF_ALERT_N`. The module docstring lists only the first
  three.
- `requirements.txt` names `smartfactory-pdm`. Nothing in this repository publishes that
  package to an index. Build a wheel (`pip wheel .`) and vendor it, or reference the Git
  repository.
- `host.json`: version `2.0`, extension bundle `Microsoft.Azure.Functions.ExtensionBundle`
  `[4.*, 5.0.0)`.
- **It has not been deployed or executed.** The logic it calls is unit-tested.

### 5.6 Streaming detector (`cloud/consumer.py`)

- `StreamingDetector(detectors: dict[machine_id, AnomalyDetector], k=4, n=6)` keeps one
  `KOfNSmoother` and one `active` flag per machine **in process memory**.
- `process_batch(messages)` groups messages by machine and scores each group in one
  vectorised call. The source comment says row-by-row scoring of a 200-tree forest costs
  about 10 ms per message; this was not re-measured here. It then updates the k-of-n
  state in message order. Machines with no model, or a model with no threshold, produce
  `None` and log the warning `no model for machine`.
- A `Detection` holds `machine_id, device_id, seq, timestamp, score, threshold, anomalous
  (score > threshold), alert_active, alert_started` (rising edge).
- `handle_event_batch(bodies, detector)` validates each body. Invalid bodies are skipped
  with the warning `skipping invalid event`. It sorts the batch by
  `(machine_id, timestamp)`, scores it, logs `maintenance alert` for every
  `alert_started`, and returns those detections.
- Tests show that streaming results equal the batch `k_of_n` results, and that batch
  processing equals one-by-one processing.

---

## 6. Analytics

### 6.1 Feature transforms and model (`analytics/model.py`)

The pipeline is a scikit-learn `Pipeline` with three steps:

| Step | Detail |
|---|---|
| `log` | `FunctionTransformer(log_columns)` applies `log(max(x, 1e-9))` to `LOG_FEATURES = {vib_rms, vib_peak, vib_crest_factor, vib_kurtosis}` |
| `scale` | `StandardScaler()` |
| `iforest` | `IsolationForest(n_estimators=200, max_samples="auto", contamination="auto", random_state=0)` |

Why log-scale: Isolation Forest draws split values uniformly between a feature's minimum
and maximum. A single healthy knock with kurtosis above 100 would stretch that range,
waste splits on empty tail space and blunt sensitivity. The README says this change fixed
missed detections seen during development. That history is not reproducible from the
repository.

**Score:** `score = −pipeline.score_samples(X)`, so a higher score is more anomalous.
`predict` returns `score > threshold`. Thresholds in the 100 evaluation runs ranged from
0.604 to 0.681 (`reports/evaluation_runs.csv`).

### 6.2 Hyperparameters (`DetectorConfig`)

| Field | Default | CLI override |
|---|---|---|
| `n_estimators` | 200 | none |
| `max_samples` | `"auto"` (scikit-learn: min(256, n)) | none |
| `calibration_fraction` | 0.3 | none |
| `threshold_quantile` | 0.99 | `--threshold-quantile` (`train`, `evaluate`) |
| `random_state` | 0 | none |
| `features` | `FEATURE_NAMES` (7) | none |

### 6.3 Training window and threshold calibration

- Training uses **only the healthy commissioning period** of each machine, so no failure
  labels are needed. The default is the first **7 days** (`--train-days`), or 1,008
  windows at 10-minute spacing.
- The split is chronological: the first 70 % fits the pipeline and the last 30 %
  calibrates. With 1,008 windows that is 706 fit and 302 calibration (verified with
  `smartfactory train`).
- **Threshold** = the 99th percentile (`np.quantile`) of scores on the *held-out*
  calibration slice. Each healthy window therefore has about a 1 % chance of being
  flagged.
- Guards: `calibration_fraction` must be in (0, 1), and at least 50 fit and 20
  calibration windows are needed. Otherwise `ValueError("need more healthy windows to train ...")`.
- Persistence: `joblib` dict with `format_version=1`, `sklearn_version`, `machine_id`,
  `config`, `pipeline`, `threshold`, `trained_at` (UTC ISO), `n_train` and
  `n_calibration`. `load` rejects any other `format_version`. The scikit-learn version is
  stored but **not checked** on load.

### 6.4 k-of-n smoothing (`analytics/alerts.py`)

- `k_of_n(flags, k, n)`: output[i] is True when at least k of `flags[max(0, i−n+1)..i]`
  are True. It is implemented with a cumulative sum. It requires `1 ≤ k ≤ n`.
- `KOfNSmoother(k, n)` is the streaming equivalent, with `deque(maxlen=n)`.
- Defaults: **k = 4, n = 6**, so at least 4 anomalous windows in the last hour.
- `alert_events(alerts, timestamps)` groups consecutive True values into
  `AlertEvent(start, end, n_windows)`. The start is the first alerting window.
- There is no hysteresis. An alert can toggle on and off, as the `detect` output in
  section 9.3 shows with 7 separate events.
- Back-of-envelope figure (an approximation, not from the code): if per-window flags
  were independent with p = 0.01, the chance that a given window meets 4-of-6 would be
  about 1.5 × 10⁻⁷. Real flags are autocorrelated, which is why 1 false alarm still
  occurred in 744.6 machine-days.

### 6.5 Lead time, detection and false-alarm definitions (`analytics/leadtime.py`)

Given alert events, `eval_start` (end of training), `fault_onset` and `failure_time`
(it requires `eval_start ≤ fault_onset ≤ failure_time`):

| Term | Definition in code |
|---|---|
| **Detection** | Some alert event has `fault_onset ≤ start ≤ failure_time` |
| **Lead time (h)** | `(failure_time − earliest such start) / 3600 s` |
| **Missed detection** | No event starts in [onset, failure] |
| **False alarm** | An event with `eval_start ≤ start < fault_onset`. An event that begins before onset and is still active at onset counts as a false alarm, **not** a detection (test `test_event_straddling_onset_is_false_alarm_not_detection`). |
| **Healthy days evaluated** | `(fault_onset − eval_start)` in days |
| **False-alarm rate** | total false alarms / total healthy machine-days evaluated. The ROI consumes it unrounded (0.001343). QA fix: it used to be rounded to 4 dp (0.0013), a 3 % error. |

`smartfactory detect` applies the same "start must be in [onset, failure]" rule (QA fix:
it used to count alerts after failure, which gave negative lead times). It does **not**
exclude the training period and does not report false alarms.

### 6.6 Evaluation procedure (`simulation/evaluate.py`)

For each `(machine_index, seed)` with `seed = seed_offset (1000) + s`:
1. Simulate the run and compute features for every window (`feature_frame`).
2. `eval_start = start + train_days`. If that is not before onset, `ValueError` is raised.
3. Fit the detector on windows before `eval_start`, then score **all** windows and flag
   `score > threshold`.
4. Main detector: `k_of_n(flags, k, n)`. Baseline A: raw flags (no smoothing).
   Baseline B: `vib_rms > mean + 3σ` of the training RMS, with the same k-of-n.
5. Restrict events to windows at or after `eval_start` and apply `evaluate_run`.
6. Record `degradation_at_detection` (the ground-truth d at the first detection).

`evaluate()` runs the tasks in a `ProcessPoolExecutor` with `jobs = min(4, cpu_count)`
by default (`--jobs` overrides). It writes `evaluation_runs.csv`,
`evaluation_summary.json` and `evaluation.md`. Statistics are rounded to 2 dp, except
`false_alarms_per_machine_day` (6 dp).

---

## 7. Hardware guide (Raspberry Pi)

> **Status:** the drivers are unit-tested against fakes only. No real-hardware run is
> recorded in this repository. Treat this section as a commissioning guide and validate
> it on your own device.

### 7.1 Bill of materials per machine (from README and `roi_assumptions.toml`)

| Item | ROI assumption (USD) |
|---|---|
| Raspberry Pi 4 (2 GB or more), PSU, industrial SD card, DIN case | 95 |
| ADXL345 breakout with stud or epoxy mount | 40 |
| DS18B20 waterproof probe | 8 |
| IP65 enclosure, glands, shielded cable | 70 |
| Installation and commissioning labour | 120 |
| 4.7 kΩ resistor (1-Wire pull-up) | not costed |

### 7.2 Wiring

| Sensor pin | Pi header pin | Notes |
|---|---|---|
| ADXL345 VCC | Pin 1 (3V3) | **Do not use 5 V** |
| ADXL345 GND | Pin 6 (GND) | |
| ADXL345 SDA | Pin 3 (GPIO2 / SDA1) | I2C bus 1 (`SF_I2C_BUS=1`) |
| ADXL345 SCL | Pin 5 (GPIO3 / SCL1) | |
| ADXL345 SDO | GND | Selects address `0x53` (the driver's `ADXL345_ADDRESS`) |
| ADXL345 CS | 3V3 | Selects I2C mode |
| DS18B20 VDD (red) | Pin 1 (3V3) | Pin 17 is also 3V3 if you want separate supply pins |
| DS18B20 GND (black) | Pin 9 (GND) | |
| DS18B20 DATA (yellow) | Pin 7 (GPIO4) | 4.7 kΩ pull-up from DATA to 3V3. `gpiopin=4` in the overlay. |

```mermaid
flowchart LR
  subgraph PI["Raspberry Pi 40-pin header"]
    P1["Pin 1 3V3"]
    P3["Pin 3 GPIO2 SDA1"]
    P5["Pin 5 GPIO3 SCL1"]
    P6["Pin 6 GND"]
    P7["Pin 7 GPIO4"]
    P9["Pin 9 GND"]
  end
  subgraph ADXL["ADXL345 (I2C 0x53)"]
    AV[VCC] --- P1
    AG[GND] --- P6
    AS[SDA] --- P3
    AC[SCL] --- P5
    ASDO["SDO to GND"]
    ACS["CS to 3V3"]
  end
  subgraph DS["DS18B20"]
    DV["VDD red"] --- P1
    DG["GND black"] --- P9
    DD["DATA yellow"] --- P7
    R["4.7k pull-up DATA to 3V3"]
  end
```

### 7.3 OS configuration (Raspberry Pi OS; the commands are from the README)

```bash
sudo raspi-config nonint do_i2c 0                                       # enable I2C
echo "dtoverlay=w1-gpio,gpiopin=4" | sudo tee -a /boot/firmware/config.txt
echo "dtparam=i2c_arm_baudrate=400000" | sudo tee -a /boot/firmware/config.txt
sudo reboot
i2cdetect -y 1                       # expect 53 (install i2c-tools if missing)
ls /sys/bus/w1/devices/              # expect 28-xxxxxxxxxxxx
```

`/boot/firmware/config.txt` is the path on current Raspberry Pi OS. Older releases use
`/boot/config.txt`.

### 7.4 Mounting (README guidance)

Stud-mount or epoxy the accelerometer on the bearing housing, with the measurement axis
radial to the shaft. The default axis is `z` (`SF_ADXL345_AXIS`). Magnets and
double-sided tape attenuate high frequencies. Put the DS18B20 against the housing with
thermal paste and insulate it from ambient air.

### 7.5 Realistic sample rates

- Configured output data rates allowed by the driver: 100, 200, 400, 800, 1600 or 3200 Hz.
- The driver reads **one sample per I2C transaction** from Python. The driver's own
  docstring estimates that this sustains about **800–1600 Hz** at 400 kHz I2C. That is an
  estimate, not measured in this repository.
- At 3200 Hz the driver applies no pacing sleep (see 4.2), so the *effective* rate is
  whatever the I2C bus and Python achieve. The message still reports the **configured**
  `sample_rate_hz` (3200) and `window_seconds = 1024/3200 = 0.32`, which may not match
  reality (see K6).
- For the full bandwidth, use the ADXL345 FIFO (stream mode) or SPI. Neither is
  implemented.
- Measure the effective rate on your device with the real driver API:

```python
import time
from smartfactory.sensors.hardware import ADXL345

acc = ADXL345(bus_number=1, rate_hz=3200, axis="z")
t0 = time.perf_counter()
acc.read_burst(1024)
dt = time.perf_counter() - t0
print(f"effective rate ≈ {1024 / dt:.0f} Hz")
acc.close()
```

If the effective rate is well below the configured rate, set `SF_ADXL345_RATE_HZ` to the
nearest supported value at or below it. Train each machine's detector only on data from
the same hardware and settings.

### 7.6 Install and first run on the Pi

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[pi]"      # adds smbus2
SF_SENSOR_MODE=hardware SF_DEVICE_ID=pi-m1 SF_MACHINE_ID=M1 SF_MQTT_HOST=<broker> \
  .venv/bin/smartfactory edge run
```

In hardware mode the agent uses `pace = 0`, because the sensor blocks for one interval
per window. `sim` ground truth is not attached.

### 7.7 Running as a systemd service (EXAMPLE, not shipped in the repo)

The README recommends systemd with `Restart=always`. The repository has no unit file. The
example below is a suggestion; adapt the paths and user.

`/etc/smartfactory/edge.env` (mode 0600):

```ini
SF_SENSOR_MODE=hardware
SF_SITE=iitj-lab
SF_DEVICE_ID=pi-m1
SF_MACHINE_ID=M1
SF_MQTT_HOST=192.168.1.10
SF_MQTT_PORT=1883
SF_BUFFER_PATH=/var/lib/smartfactory/edge-buffer.sqlite
SF_BUFFER_MAX_MESSAGES=50000
SF_I2C_BUS=1
SF_ADXL345_RATE_HZ=1600
SF_ADXL345_AXIS=z
```

`/etc/systemd/system/smartfactory-edge.service`:

```ini
# EXAMPLE unit file - not part of the repository. Review before use.
[Unit]
Description=Smart Factory PdM edge agent
Wants=network-online.target time-sync.target
After=network-online.target time-sync.target

[Service]
Type=simple
User=pi
SupplementaryGroups=i2c
WorkingDirectory=/opt/smartfactory-pdm
EnvironmentFile=/etc/smartfactory/edge.env
StateDirectory=smartfactory
ExecStart=/opt/smartfactory-pdm/.venv/bin/smartfactory --log-format json edge run
Restart=always
RestartSec=5
KillSignal=SIGTERM
# In hardware mode SIGTERM is honoured after the current window (up to ~10 min);
# the buffer is already persisted, so a shorter timeout only loses the in-flight window.
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now smartfactory-edge
journalctl -u smartfactory-edge -f      # JSON log lines
```

Why `time-sync.target`: the bridge dead-letters timestamps before 2020 or more than
5 minutes in the future, and the Pi has no RTC.

---

## 8. Setup and configuration

### 8.1 Prerequisites

| Need | Version and notes |
|---|---|
| Python | `>= 3.11` (`requires-python`). CI tests 3.11 and 3.12. Verified here on 3.12.14. |
| uv | Used by the Makefile and CI (`astral-sh/setup-uv@v5`) |
| Docker and Compose | Only for `make up` / `docker compose`; not run in this verification |
| Azure subscription, Azure CLI | Only for the IoT Hub and Function path |
| Raspberry Pi with I2C and 1-Wire | Only for hardware mode |

Runtime dependencies (`pyproject.toml`): `numpy>=1.26`, `pandas>=2.1`,
`scikit-learn>=1.4`, `paho-mqtt>=2.0,<3`, `azure-iot-device>=2.15.0rc1`,
`pydantic>=2.6,<3`, `pydantic-settings>=2.2`, `joblib>=1.3`. Extras: `pi = [smbus2>=0.4]`,
`dev = [pytest>=8, pytest-cov>=5, ruff>=0.6]`.

`azure-iot-device` is pinned to the release candidate `2.15.0rc1`, the first release that
accepts paho-mqtt 2.x. Naming the rc explicitly lets pip and uv pick it without `--pre`.

Versions installed in the verified `.venv`: numpy 2.5.5, pandas 3.1.2, scikit-learn
1.9.1, paho-mqtt 2.2.0, azure-iot-device 2.15.0rc1, pydantic 2.14.4, pydantic-settings
2.16.4, joblib 1.6.0, pytest 9.2.0, ruff 0.17.6.

### 8.2 Install

```bash
uv venv --python 3.12 .venv                               # = make venv
uv pip install --python .venv/bin/python -e ".[dev]"      # = make install; add ,pi on a Pi
cp .env.example .env                                      # placeholders only; blank connection string = offline
```

### 8.3 Environment variables (complete list from `config.py` and `function_app.py`)

Settings are loaded from the process environment and from a `.env` file in the **current
working directory**. Process variables take precedence. Unknown variables are ignored
(`extra="ignore"`). Booleans accept `true`/`false`.

**MQTT (edge and bridge), prefix `SF_MQTT_`**

| Variable | Default | Purpose |
|---|---|---|
| `SF_MQTT_HOST` | `localhost` | Broker host. `edge run --host` and `bridge run --host` override it. |
| `SF_MQTT_PORT` | `1883` | Broker port. `edge run --port` overrides it. The bridge has no `--port` flag. |
| `SF_MQTT_USERNAME` | unset | Username. Used only if non-empty. |
| `SF_MQTT_PASSWORD` | unset | Password (`SecretStr`, never printed) |
| `SF_MQTT_TLS` | `false` | Enable TLS (`PROTOCOL_TLS_CLIENT`) |
| `SF_MQTT_CA_CERTS` | unset | CA bundle path for TLS |
| `SF_MQTT_KEEPALIVE` | `30` | MQTT keepalive, in seconds |

**Edge agent, prefix `SF_`**

| Variable | Default | Purpose |
|---|---|---|
| `SF_SITE` | `iitj-lab` | `{site}` in the topic |
| `SF_DEVICE_ID` | `pi-m1` | Device ID, MQTT client ID and topic segment (`--device-id`) |
| `SF_MACHINE_ID` | `M1` | Machine ID in the message; models are keyed by it (`--machine-id`) |
| `SF_SENSOR_MODE` | `simulated` | `simulated` or `hardware` (`--sensor`) |
| `SF_BUFFER_PATH` | `data/edge-buffer.sqlite` | SQLite outbox path (relative to the working directory) |
| `SF_BUFFER_MAX_MESSAGES` | `50000` | Buffer bound, at least 1 |
| `SF_SIM_SEED` | `0` | Simulator seed (`--seed`) |
| `SF_SIM_MACHINE_INDEX` | `0` | Preset index: even = pump, odd = blower (`--machine-index`) |
| `SF_SIM_PACE_S` | `0.5` | Wall-clock seconds per simulated window (`--pace`) |
| `SF_SIM_HEALTHY_DAYS` | unset (drawn from 10–18) | Fixed healthy period. `0` is treated as unset. |
| `SF_SIM_DEGRADATION_DAYS` | unset (drawn from 4–8) | Fixed degradation period. `0` is treated as unset. |
| `SF_I2C_BUS` | `1` | I2C bus number (hardware) |
| `SF_ADXL345_RATE_HZ` | `3200` | One of 100, 200, 400, 800, 1600, 3200 (hardware) |
| `SF_ADXL345_AXIS` | `z` | `x`, `y` or `z` (hardware) |
| `SF_SAMPLES_PER_WINDOW` | `1024` | Burst length (**hardware only**; the simulator uses its own config) |
| `SF_WINDOW_INTERVAL_S` | `600.0` | Window interval (**hardware only**) |
| `SF_TEMPERATURE_INTERVAL_S` | `60.0` | Temperature sampling interval (**hardware only**) |

**Bridge, prefix `SF_BRIDGE_`**

| Variable | Default | Purpose |
|---|---|---|
| `SF_BRIDGE_CLIENT_ID` | `sf-bridge` | MQTT client ID |
| `SF_BRIDGE_SUBSCRIPTION` | `factory/+/+/telemetry` | Topic filter |
| `SF_BRIDGE_SINK_PATH` | `data/bridge/telemetry.jsonl` | Offline sink and Azure fallback |
| `SF_BRIDGE_DEAD_LETTER_PATH` | `data/bridge/dead-letter.jsonl` | Rejected messages |
| `SF_BRIDGE_MODE` | `auto` | `auto`, `offline` or `azure` (see 5.4) |
| `IOTHUB_DEVICE_CONNECTION_STRING` (alias `SF_BRIDGE_IOTHUB_CONNECTION_STRING`) | unset | Device connection string of the **bridge** identity: `HostName=<hub>.azure-devices.net;DeviceId=<bridge-id>;SharedAccessKey=<key>`. Leave it unset or blank for offline use (blank is treated as unset since the K1 fix). |

**Azure Function app settings** (`function_app.py`)

| Setting | Default | Purpose |
|---|---|---|
| `IOTHUB_EVENTHUB_CONNECTION` | none (required) | Event Hub-compatible connection string of the hub |
| `IOTHUB_EVENTHUB_NAME` | none (required) | Event Hub-compatible name |
| `SF_MODEL_DIR` | `models` | Directory containing `*.joblib` |
| `SF_ALERT_K` | `4` | k |
| `SF_ALERT_N` | `6` | n |

**Docker image environment** (`Dockerfile`): `PYTHONDONTWRITEBYTECODE=1`,
`PYTHONUNBUFFERED=1`, `PIP_NO_CACHE_DIR=1`, `PIP_DISABLE_PIP_VERSION_CHECK=1`.

### 8.4 `config/roi_assumptions.toml`, every assumption

The file itself says: *every number here is an assumption, not a measurement.*

| Section | Key | Value | Comment in file |
|---|---|---|---|
| top | `currency` | `"USD"` | |
| top | `n_machines` | 50 | |
| top | `horizon_years` | 5 | |
| top | `discount_rate` | 0.10 | annual, for NPV |
| `capex_per_machine` | `raspberry_pi_kit` | 95.0 | Pi 4 (2 GB), PSU, industrial SD card, DIN case |
| | `accelerometer` | 40.0 | ADXL345 breakout with stud or epoxy mount (lab grade) |
| | `temperature_sensor` | 8.0 | DS18B20 waterproof probe |
| | `enclosure_cabling` | 70.0 | IP65 enclosure, glands, shielded cable |
| | `installation_labour` | 120.0 | electrician and commissioning time |
| `capex_one_off` | `network_gateway` | 1500.0 | PoE switch, Wi-Fi AP or gateway PC for the bridge |
| | `integration_engineering` | 15000.0 | model set-up, dashboards, CMMS hook, training |
| `opex_annual` | `iot_hub_units` | 1 | 50 machines × 144 msgs/day = 7,200/day, far below 400k/day per S1 unit |
| | `iot_hub_unit_monthly` | 25.0 | IoT Hub S1 list price per unit per month |
| | `other_cloud_monthly` | 60.0 | Functions, storage, Log Analytics (estimate) |
| | `support_and_maintenance` | 4000.0 | per year: sensor replacement, model upkeep |
| `failures` | `unplanned_failures_per_machine_year` | 0.5 | |
| | `detectable_fraction` | 0.6 | share of failures with a vibration or thermal precursor |
| | `actionable_fraction` | 0.8 | share of detected faults acted on in time |
| | `unplanned_downtime_hours` | 16.0 | |
| | `planned_repair_downtime_hours` | 4.0 | |
| | `downtime_cost_per_hour` | 500.0 | lost contribution margin per machine-hour |
| | `unplanned_repair_cost` | 3000.0 | parts, emergency labour, collateral damage |
| | `planned_repair_cost` | 1200.0 | |
| `detection` | `detection_rate` | 0.9 | used only without an evaluation file |
| | `false_alarms_per_machine_day` | 0.01 | used only without an evaluation file |
| | `cost_per_false_alarm` | 120.0 | technician inspection time |

Validation (`roi.py`): `extra="forbid"` everywhere. Amounts must be ≥ 0, fractions in
[0, 1], `n_machines ≥ 1`, `1 ≤ horizon_years ≤ 30`, `0 ≤ discount_rate < 1` and
`iot_hub_units ≥ 1`.

### 8.5 Provisioning Azure IoT Hub and wiring the connection string

> Not executed in this verification. The commands use the Azure CLI with the `azure-iot`
> extension. Check them against current Azure documentation before use.

```bash
az login
az extension add --name azure-iot
RG=rg-smartfactory; HUB=<globally-unique-hub-name>; LOC=centralindia

# 1. Resource group and hub (1 x S1, the ROI's assumption)
az group create --name $RG --location $LOC
az iot hub create --resource-group $RG --name $HUB --sku S1 --unit 1

# 2. One device identity for the BRIDGE (the gateway), not one per Pi
az iot hub device-identity create --hub-name $HUB --device-id sf-bridge

# 3. Its connection string
az iot hub device-identity connection-string show --hub-name $HUB --device-id sf-bridge

# 4. Consumer group expected by the Function trigger
az iot hub consumer-group create --hub-name $HUB --name analytics

# 5. Event Hub-compatible endpoint for the Function app settings
az iot hub connection-string show --hub-name $HUB --default-eventhub
az iot hub show --name $HUB --query properties.eventHubEndpoints.events.path -o tsv
```

Wire it in:
- **Local CLI:** `export IOTHUB_DEVICE_CONNECTION_STRING='HostName=...;DeviceId=sf-bridge;SharedAccessKey=...'`,
  or put it in `.env`. Then run `smartfactory bridge run`. The log should show
  `forwarding to Azure IoT Hub (local JSONL fallback)`.
- **docker-compose:** set it in the `.env` next to `docker-compose.yml`. Compose
  substitutes `${IOTHUB_DEVICE_CONNECTION_STRING:-}` into the bridge service.
- **Function app:** set `IOTHUB_EVENTHUB_CONNECTION` (from step 5),
  `IOTHUB_EVENTHUB_NAME` (the `events.path` value), `SF_MODEL_DIR`, and optionally
  `SF_ALERT_K` and `SF_ALERT_N`. Deploy the contents of `azure/function_app/` together
  with the trained `models/*.joblib` and the `smartfactory-pdm` package (see 5.5).
- **Routing:** messages carry `content_type=application/json` and
  `content_encoding=utf-8`, so IoT Hub routing queries can use `$body.machine_id` or the
  application property `machine_id`.
- Monitor sends with `az iot hub monitor-events --hub-name $HUB` (azure-iot extension).

Never commit a real `.env`. `.gitignore` excludes `.env` and `.env.*` (except
`.env.example`).

---

## 9. Running: Make targets, CLI, Docker, end-to-end demo

### 9.1 Make targets (`Makefile`, `PY ?= .venv/bin/python`, `BIN := .venv/bin`)

| Target | Command(s) | Notes |
|---|---|---|
| `venv` | `uv venv --python 3.12 .venv` | |
| `install` | `venv`, then `uv pip install --python $(PY) -e ".[dev]"` | |
| `lint` | `ruff check .` and `ruff format --check .` | Verified: `All checks passed!`, `52 files already formatted` |
| `format` | `ruff check --fix .` and `ruff format .` | **Modifies files** |
| `test` | `$(PY) -m pytest` | Verified: `110 passed` |
| `cov` | `pytest --cov=smartfactory --cov-report=term-missing` | Total coverage 92 % (section 11) |
| `evaluate` | `smartfactory evaluate --seeds 50 --machines 2 --out reports` | About 21 s wall time here (4 processes) |
| `roi` | `smartfactory roi --config config/roi_assumptions.toml --evaluation reports/evaluation_summary.json --out reports/roi.md` | Also writes `reports/roi.json` |
| `demo` | `smartfactory --log-level ERROR demo --out reports/demo` | About 4.4 s here |
| `reports` | `evaluate roi demo` | Regenerates every committed report |
| `up` / `down` | `docker compose up --build` / `docker compose down` | Not run here |
| `clean` | `rm -rf .pytest_cache .ruff_cache data models reports/demo/*.sqlite* htmlcov .coverage` | |

### 9.2 Global CLI options (captured `smartfactory --help`)

```
usage: smartfactory [-h] [--log-level LOG_LEVEL] [--log-format {json,text}]
                    {simulate,train,detect,evaluate,roi,demo,edge,bridge} ...

positional arguments:
  {simulate,train,detect,evaluate,roi,demo,edge,bridge}
    simulate            simulate one run to failure -> features CSV
    train               train per-machine Isolation Forest on healthy data
    detect              score features with a trained model
    evaluate            Monte-Carlo evaluation over seeded runs
    roi                 business-case model -> markdown report
    demo                in-process edge -> MQTT -> bridge -> sink -> detector
    edge                edge agent
    bridge              MQTT -> IoT Hub bridge

options:
  -h, --help            show this help message and exit
  --log-level LOG_LEVEL
  --log-format {json,text}
```

`--log-level` defaults to `INFO` and `--log-format` to `text`. The Docker image always
uses `--log-format json`. Global options go **before** the subcommand. `python -m
smartfactory` is equivalent.

### 9.3 Commands, options and captured output

#### `simulate`

| Option | Default | Meaning |
|---|---|---|
| `--machine-index` | 0 | preset index (0 = M1 pump, 1 = M2 blower, …) |
| `--seed` | 0 | |
| `--healthy-days` | drawn 10–18 | |
| `--degradation-days` | drawn 4–8 | |
| `--out` | `data/{machine_id}-seed{seed}.csv` | CSV of features plus `degradation`, `fault_active`, `fault_onset`, `failure_time` |

```text
$ smartfactory simulate --machine-index 0 --seed 1 --out $OUT/data/m1.csv
{
  "out": "$OUT/data/m1.csv",
  "machine_id": "M1",
  "windows": 3393,
  "fault_onset": "2025-01-22 21:54:59.116899+00:00",
  "failure_time": "2025-01-29 13:21:19.476141+00:00",
  "data": "simulated"
}
```
(`$OUT` stands for the scratch directory used for verification.)

#### `train`

| Option | Default | Meaning |
|---|---|---|
| `--features` | required | `simulate` CSV, or a bridge `.jsonl` sink |
| `--machine-id` | all machines in the file | |
| `--train-days` | 7.0 | healthy period from each machine's first timestamp |
| `--threshold-quantile` | 0.99 | |
| `--model-dir` | `models` | writes `{machine_id}.joblib` |

```text
$ smartfactory train --features $OUT/data/m1.csv --model-dir $OUT/models
[
  {
    "machine_id": "M1",
    "model": "$OUT/models/M1.joblib",
    "threshold": 0.6295489045664816,
    "n_train": 706,
    "n_calibration": 302
  }
]
```

#### `detect`

| Option | Default | Meaning |
|---|---|---|
| `--features` | required | CSV or JSONL |
| `--model` | required | `.joblib` from `train` |
| `--k`, `--n` | 4, 6 | smoothing |
| `--out` | none | if set, writes a per-window CSV with `score`, `anomalous`, `alert` |

```text
$ smartfactory detect --features $OUT/data/m1.csv --model $OUT/models/M1.joblib --out $OUT/data/m1_scores.csv
{
  "machine_id": "M1",
  "threshold": 0.6295489045664816,
  "windows": 3393,
  "anomalous_windows": 513,
  "alert_events": [
    {"start": "2025-01-25 22:40:00+00:00", "end": "2025-01-25 23:20:00+00:00", "windows": 5},
    {"start": "2025-01-26 01:50:00+00:00", "end": "2025-01-26 02:00:00+00:00", "windows": 2},
    {"start": "2025-01-26 03:50:00+00:00", "end": "2025-01-26 04:00:00+00:00", "windows": 2},
    {"start": "2025-01-26 04:30:00+00:00", "end": "2025-01-26 04:30:00+00:00", "windows": 1},
    {"start": "2025-01-26 05:10:00+00:00", "end": "2025-01-26 06:10:00+00:00", "windows": 7},
    {"start": "2025-01-26 06:40:00+00:00", "end": "2025-01-26 08:40:00+00:00", "windows": 13},
    {"start": "2025-01-26 09:20:00+00:00", "end": "2025-01-29 13:20:00+00:00", "windows": 457}
  ],
  "simulated_fault_onset": "2025-01-22 21:54:59.116899+00:00",
  "simulated_failure": "2025-01-29 13:21:19.476141+00:00",
  "lead_time_h": 86.6887433725,
  "scores_csv": "$OUT/data/m1_scores.csv"
}
```
(The alert events are reformatted onto one line each; the values are unchanged.) The
first sustained alert arrives 86.7 h before the simulated failure. The early events
show the on/off toggling that comes from having no hysteresis. If there are no rows for
the model's machine, `detect` prints `no rows for machine <id>` and exits with 1.

#### `evaluate`

| Option | Default |
|---|---|
| `--seeds` | 50 |
| `--machines` | 2 |
| `--train-days` | 7.0 |
| `--k`, `--n` | 4, 6 |
| `--threshold-quantile` | 0.99 |
| `--jobs` | `min(4, cpu_count)` |
| `--out` | `reports` |

Captured stdout of `smartfactory evaluate --seeds 50 --machines 2 --out $OUT/rep`
(stderr shows progress every 10 runs, then
`reports written to $OUT/rep/ (evaluation.md, evaluation_summary.json, evaluation_runs.csv) -- SIMULATED data`):

```json
{
  "iforest_k_of_n": {"runs": 100, "detected": 100, "missed": 0, "detection_rate": 1.0,
    "lead_time_h": {"mean": 68.15, "median": 67.35, "p10": 45.61, "p90": 89.32, "min": 35.86, "max": 143.65},
    "false_alarms": 1, "false_alarms_per_machine_day": 0.001343},
  "iforest_raw": {"runs": 100, "detected": 100, "missed": 0, "detection_rate": 1.0,
    "lead_time_h": {"mean": 123.86, "median": 125.83, "p10": 82.36, "p90": 164.77, "min": 55.81, "max": 187.79},
    "false_alarms": 607, "false_alarms_per_machine_day": 0.81518},
  "rms_3sigma_k_of_n": {"runs": 100, "detected": 100, "missed": 0, "detection_rate": 1.0,
    "lead_time_h": {"mean": 34.94, "median": 34.56, "p10": 22.56, "p90": 46.93, "min": 15.69, "max": 54.65},
    "false_alarms": 0, "false_alarms_per_machine_day": 0.0},
  "healthy_machine_days_evaluated": 744.6
}
```
(The JSON is compacted; the values are unchanged.) The summary JSON and the markdown are
**identical** to the committed `reports/` files.

#### `roi`

| Option | Default |
|---|---|
| `--config` | `config/roi_assumptions.toml` |
| `--evaluation` | `reports/evaluation_summary.json`. If the path does not exist, a warning is logged and the `[detection]` defaults from the config are used. |
| `--out` | `reports/roi.md`, and also writes `roi.json` next to it |

```text
$ smartfactory roi --config config/roi_assumptions.toml --evaluation reports/evaluation_summary.json --out $OUT/rep/roi.md
{
  "capex": 33150.0,
  "opex_annual": 5020.0,
  "failures_per_year": 25.0,
  "prevented_failures_per_year": 12.0,
  "avoided_downtime_cost": 72000.0,
  "avoided_repair_cost": 21600.0,
  "false_alarm_cost": 2941.17,
  "gross_annual_benefit": 93600.0,
  "net_annual_savings": 85638.83,
  "payback_months": 4.645089149396366,
  "npv": 291488.5437116192,
  "roi_over_horizon": 11.916867269984918
}
```

With config defaults (`--evaluation none`, as the CI docker smoke test runs it): the log
shows `WARNING smartfactory.cli: evaluation file not found; using config defaults path=none`.
Results: prevented 10.8 per year, false-alarm cost USD 21,900, net USD 57,320, **payback
6.94 months**, NPV USD 184,138.

#### `demo`

| Option | Default |
|---|---|
| `--out` | `reports/demo` |
| `--machines` | 2 |
| `--seed` | 7 |

The exit code is 0 if the run was lossless and 1 otherwise. See 9.5 for the output.

#### `edge run`

| Option | Overrides |
|---|---|
| `--device-id` | `SF_DEVICE_ID` |
| `--machine-id` | `SF_MACHINE_ID` |
| `--machine-index` | `SF_SIM_MACHINE_INDEX` |
| `--seed` | `SF_SIM_SEED` |
| `--sensor {simulated,hardware}` | `SF_SENSOR_MODE` |
| `--pace` | `SF_SIM_PACE_S` (seconds per simulated window) |
| `--max-windows` | none (stop after N windows) |
| `--host` | `SF_MQTT_HOST` |
| `--port` | `SF_MQTT_PORT` |

In simulated mode the simulator uses `preset_config(SF_SIM_MACHINE_INDEX, SF_SIM_SEED)`
with `machine_id` overridden to `SF_MACHINE_ID`. Changing `machine_id` changes the
CRC32-derived RNG key and therefore the data. The agent exits with 0 when the simulated
run reaches failure.

JSON log sample (`--log-format json`, captured):

```json
{"ts": "2026-12-03T12:21:22.952969+00:00", "level": "INFO", "logger": "smartfactory.edge.agent", "msg": "edge agent started", "device_id": "pi-m1", "topic": "factory/iitj-lab/pi-m1/telemetry"}
{"ts": "2026-12-03T12:21:22.961280+00:00", "level": "WARNING", "logger": "smartfactory.edge.agent", "msg": "connect failed; buffering", "device_id": "pi-m1", "retry_in_s": 1.06, "pending": 1, "error": "mqtt connect failed: [Errno 61] Connection refused"}
{"ts": "2026-12-03T12:21:22.961351+00:00", "level": "INFO", "logger": "smartfactory.edge.agent", "msg": "edge agent stopping", "device_id": "pi-m1", "pending_persisted": 1, "published": 0}
```

#### `bridge run`

| Option | Meaning |
|---|---|
| `--offline` | Force `mode=offline` (never use Azure) |
| `--host` | Overrides `SF_MQTT_HOST`. There is no `--port`; use `SF_MQTT_PORT`. |

The bridge subscribes first, then retries `connect()` with `ExponentialBackoff` until it
connects or receives a signal. It logs `bridge stats` every 30 s. Captured with no broker
(`SF_MQTT_PORT=1`, SIGTERM after 4 s):

```
INFO    smartfactory.cli: offline mode: forwarding to local sink path=<scratch>/b/t.jsonl
INFO    smartfactory.bridge.bridge: bridge subscribed subscription=factory/+/+/telemetry
WARNING smartfactory.cli: broker unavailable retry_in_s=0.9 error=mqtt connect failed: [Errno 61] Connection refused
WARNING smartfactory.cli: broker unavailable retry_in_s=2.1 error=mqtt connect failed: [Errno 61] Connection refused
WARNING smartfactory.cli: broker unavailable retry_in_s=4.1 error=mqtt connect failed: [Errno 61] Connection refused
INFO    smartfactory.cli: shutdown requested signal=SIGTERM
INFO    smartfactory.cli: bridge stopped received=0 forwarded=0 duplicates=0 invalid=0 sink_errors=0
```

### 9.4 Docker compose stack (not run in this verification)

Services in `docker-compose.yml`:

| Service | Image / command | Key environment | Volume |
|---|---|---|---|
| `broker` | `eclipse-mosquitto:2`, port `1883:1883` | `mosquitto.conf` mounted read-only | `broker-data:/mosquitto/data` |
| `edge-m1` | build `.`, `edge run`, `restart: unless-stopped` | `SF_MQTT_HOST=broker`, `SF_SITE=iitj-lab`, `SF_SENSOR_MODE=simulated`, `SF_SIM_PACE_S=0.2`, `SF_BUFFER_PATH=/app/data/edge-buffer.sqlite`, `SF_DEVICE_ID=pi-m1`, `SF_MACHINE_ID=M1`, `SF_SIM_MACHINE_INDEX=0`, `SF_SIM_SEED=1` | `edge-m1-data:/app/data` |
| `edge-m2` | same | `pi-m2`, `M2`, index `1`, seed `2` | `edge-m2-data:/app/data` |
| `bridge` | build `.`, `bridge run`, `restart: unless-stopped` | `SF_MQTT_HOST=broker`, `SF_BRIDGE_SINK_PATH=/app/data/telemetry.jsonl`, `SF_BRIDGE_DEAD_LETTER_PATH=/app/data/dead-letter.jsonl`, `IOTHUB_DEVICE_CONNECTION_STRING=${IOTHUB_DEVICE_CONNECTION_STRING:-}` | `bridge-data:/app/data` |

The image is `python:3.12-slim`. It runs `pip install .` and then as the non-root user
`app` (uid 10001). `STOPSIGNAL SIGTERM`. `ENTRYPOINT ["smartfactory", "--log-format",
"json"]`, `CMD ["--help"]`.

Workflow from the README:

```bash
docker compose up --build          # Mosquitto + edge-m1 + edge-m2 + bridge
docker compose stop broker         # outage: edges buffer to SQLite and back off
docker compose start broker        # edges reconnect and flush in order
docker compose exec bridge tail -n 2 /app/data/telemetry.jsonl
```

> **Note (K1, fixed):** Compose always passes `IOTHUB_DEVICE_CONNECTION_STRING` to the
> bridge, as an empty string when it is not set. Before the fix the settings code treated
> that as "set" and the bridge crashed with `ValueError: Invalid Connection String`. A blank
> value is now treated as unset, so the bridge runs offline. (Docker itself was still not run.)
>
> Also note (from the code; not observed): each simulated edge container **exits** when
> its run reaches failure (about 3,000+ windows × 0.2 s, i.e. roughly 10+ minutes). Then
> `restart: unless-stopped` starts it again. The new run replays the same simulated
> timeline from 2025-01-06 with **new `seq` numbers** (because `seq` is persisted in the
> volume), so the bridge forwards the windows again and the sink holds repeated
> timestamps.

### 9.5 End-to-end demo (`smartfactory demo`, fully in-process)

What `run_demo` does (defaults: 2 machines, seed 7, 10 healthy days plus 6 degradation
days, outage from day 3.0 to 3.5, 7 training days, k=4, n=6):

1. It creates an `InMemoryBroker`, a bridge with a `JsonlSink(telemetry.jsonl)` and a
   dead-letter sink.
2. Two `EdgeAgent`s (`pi-m1` pump, `pi-m2` blower) get file-backed SQLite buffers and
   `ExponentialBackoff(initial_s=60, max_s=1800, jitter=0)`, measured in **simulated
   seconds** so that the demo runs instantly.
3. It interleaves windows. The broker goes offline for simulated days 3.0 to 3.5
   (12 hours), so the agents buffer and back off.
4. After the last window it flushes, shuts down, and closes the bridge.
5. It trains one detector per machine on the first 7 days of the sink, and saves
   `models/M1.joblib` and `models/M2.joblib`.
6. It streams every message in timestamp order through `StreamingDetector.process_batch`
   in batches of 256 (mimicking Function batches). It records alert starts after the
   training period, the first detection after onset, the lead time, and false alarms
   (starts before onset).

Captured `demo_summary.json`, identical to `reports/demo/demo_summary.json`:

| Item | Value |
|---|---|
| Windows generated | 4,610 (2 × 2,305) |
| Outage | days 3.0 to 3.5 |
| Max edge backlog | 72 messages (12 h × 6 windows per hour) |
| Edge `connect_failures` | 27 per device |
| Dropped / pending | 0 / 0 |
| Bridge | received 4,610, forwarded 4,610, duplicates 0, invalid 0, sink_errors 0 |
| Sink records | 4,610, **lossless: true** |
| M1 | onset 2025-01-16, failure 2025-01-22, first detection 2025-01-19T00:10Z, **lead 71.8 h**, 5 alert starts, 0 false alarms |
| M2 | first detection 2025-01-19T00:00Z, **lead 72.0 h**, 6 alert starts, 0 false alarms |

Files written to the output directory: `telemetry.jsonl` (about 2.6 MB),
`dead-letter.jsonl` (empty), `buffer-pi-m1.sqlite`, `buffer-pi-m2.sqlite`,
`demo_summary.json`, `models/M1.joblib`, `models/M2.joblib`. `.gitignore` excludes
everything under `reports/demo/` except `demo_summary.json`, so the public repository
contains only the summary.

### 9.6 A full local walkthrough (no broker, no Azure)

```bash
make install
make test                      # 110 passed
make evaluate roi              # regenerates reports/evaluation.* and reports/roi.*
make demo                      # reports/demo/demo_summary.json
.venv/bin/smartfactory simulate --machine-index 1 --seed 3 --out data/m2.csv
.venv/bin/smartfactory train --features data/m2.csv --model-dir models
.venv/bin/smartfactory detect --features data/m2.csv --model models/M2.joblib
.venv/bin/smartfactory train --features reports/demo/telemetry.jsonl --model-dir models   # from a bridge sink
```

---

## 10. Evaluation methodology and results

> **All results in this section are from SIMULATED data.** They show how the pipeline
> behaves on a clean, single-fault-mode synthetic bearing model with statistically
> stationary healthy periods. They are **not** field performance and **not** the IIT
> Jodhpur lab pilot's data.

### 10.1 Setup (`reports/evaluation_summary.json → config`)

| Item | Value |
|---|---|
| Runs | 100 = 2 machines (M1 pump, M2 blower) × 50 seeds (1000–1049) |
| Window | 10 minutes, 1024 samples at 3200 Hz |
| Healthy period | uniform 10–18 days; degradation uniform 4–8 days (observed 4.04–7.99 days) |
| Training | first 7 days per run (Isolation Forest fit on 70 %, threshold calibrated on 30 % at q = 0.99) |
| Alert rule | score above threshold in ≥ 4 of the last 6 windows |
| Healthy machine-days evaluated (for false alarms) | 744.6 |
| Detector | `n_estimators=200, max_samples="auto", calibration_fraction=0.3, threshold_quantile=0.99, random_state=0` |
| Reproducible | yes: a re-run produced identical `evaluation_summary.json` and `evaluation.md` |

### 10.2 Headline and baselines (same 100 runs)

| Detector | Detection rate | Missed | Median lead (h) | Mean lead (h) | p10–p90 lead (h) | Min–max lead (h) | False alarms (total) | FA / machine-day |
|---|---|---|---|---|---|---|---|---|
| **Isolation Forest, 4-of-6** | **100 %** | 0 | **67.35** | 68.15 | 45.61–89.32 | 35.86–143.65 | **1** | **0.001343** |
| Isolation Forest, no smoothing | 100 %* | 0 | 125.83* | 123.86 | 82.36–164.77 | 55.81–187.79 | 607 | 0.81518 |
| RMS > mean + 3σ, 4-of-6 | 100 % | 0 | 34.56 | 34.94 | 22.56–46.93 | 15.69–54.65 | 0 | 0.0 |

\* Without smoothing, chance single-window flags that land after onset count as
"detections", which inflates both detection and lead time. Its false-alarm rate (about
0.8 per machine per day) is the number that matters. The RMS limit raises no false
alarms but warns about half as early, because RMS only rises once the defect is well
developed.

### 10.3 Per machine (Isolation Forest, 4-of-6)

| Machine | Runs | Detection | Median lead (h) | Mean | p10–p90 | Min–max | FA / machine-day |
|---|---|---|---|---|---|---|---|
| M1 (pump, 1485 rpm) | 50 | 100 % | 73.01 | 74.09 | 54.59–90.56 | 45.62–143.65 | 0.002688 (the single false alarm: seed 1001) |
| M2 (blower, 2950 rpm) | 50 | 100 % | 62.67 | 62.21 | 41.57–80.41 | 35.86–106.85 | 0.0 |

RMS baseline median lead per machine (from `evaluation_runs.csv`): M1 39.7 h, M2 29.9 h.

### 10.4 Lead time from other angles (computed from `reports/evaluation_runs.csv`)

| Quantity | Value |
|---|---|
| Degradation index at first sustained alert | median 0.15, p10 0.10, p90 0.22, min 0.03, max 0.30 |
| d = 0.15 corresponds to τ (fraction of the degradation period elapsed) | ≈ 0.55, from τ = ln(1 + 0.15·(e⁴ − 1))/4 |
| Median lead / degradation duration | 0.45 |
| Runs with lead ≥ 48 h | 86 / 100 |
| Runs with lead < 48 h | 14 / 100 |
| Per-run thresholds | 0.604–0.681 |

What this means: lead time **scales with the simulator's assumed 4–8-day degradation
window**. The detector fires at roughly the midpoint of degradation. If real bearings
degrade over a different horizon, lead times change proportionally.

### 10.5 Demo results (single seeded scenario)

See 9.5. The first sustained alert came 71.8 h (M1) and 72.0 h (M2) before failure, with
no false alarms, lossless delivery through a 12-hour outage, and a peak backlog of 72.

### 10.6 ROI results (`reports/roi.md`, `reports/roi.json`)

Formulas (`roi.py`):

```
capex              = n_machines * sum(capex_per_machine) + sum(capex_one_off)
opex               = 12*(iot_hub_units*iot_hub_unit_monthly + other_cloud_monthly) + support_and_maintenance
failures           = n_machines * unplanned_failures_per_machine_year
prevented          = failures * detection_rate * detectable_fraction * actionable_fraction
avoided_downtime   = prevented * max(0, unplanned_h - planned_h) * downtime_cost_per_hour
avoided_repair     = prevented * (unplanned_repair_cost - planned_repair_cost)
false_alarm_cost   = FA_per_machine_day * n_machines * 365 * cost_per_false_alarm
net_annual         = avoided_downtime + avoided_repair - false_alarm_cost - opex
payback_months     = capex / (net_annual/12)      (None -> "never" if net <= 0)
NPV                = -capex + sum_{y=1..H} net_annual/(1+r)^y
roi_over_horizon   = (net_annual*H - capex)/capex (undiscounted)
```

Worked through with the committed inputs (default assumptions, simulated detection rate
1.0 and FA 0.001343 per day):

| Line | Calculation | Value (USD) |
|---|---|---|
| Capex | 50 × 333 + 16,500 | 33,150 |
| Opex | 12 × (25 + 60) + 4,000 | 5,020 / yr |
| Failures | 50 × 0.5 | 25.0 / yr |
| Prevented | 25 × 1.0 × 0.6 × 0.8 | 12.0 / yr |
| Avoided downtime | 12 × (16 − 4) × 500 | 72,000 |
| Avoided repair | 12 × (3,000 − 1,200) | 21,600 |
| False-alarm cost | 0.001343 × 50 × 365 × 120 | 2,941 |
| **Net annual savings** | 93,600 − 2,941 − 5,020 | **85,639** |
| **Payback** | 33,150 / (85,639/12) | **4.6 months** |
| NPV (5 y, 10 %) | | 291,489 |
| ROI over horizon (undiscounted) | | 11.9× |

**Sensitivity: payback months** (`reports/roi.md`; simulated detection, all other
assumptions at default). Rows are downtime cost per hour; columns are unplanned failures
per machine-year.

| Downtime cost/h | 0.1/yr | 0.25/yr | 0.5/yr | 1/yr |
|---|---|---|---|---|
| USD 100 | never | 39.6 | 14.2 | 6.2 |
| USD 250 | 111.8 | 19.1 | 8.0 | 3.7 |
| USD 500 | 37.0 | 10.2 | **4.6** | 2.2 |
| USD 1,000 | 15.8 | 5.3 | 2.5 | 1.2 |

The same grid with **config-default detection** (detection rate 0.9, 0.01 FA per
machine-day; `roi --evaluation none`, captured):

| Downtime cost/h | 0.1/yr | 0.25/yr | 0.5/yr | 1/yr |
|---|---|---|---|---|
| USD 100 | never | never | 72.6 | 10.5 |
| USD 250 | never | never | 16.0 | 5.2 |
| USD 500 | never | 26.2 | 6.9 | 2.8 |
| USD 1,000 | 137.7 | 8.4 | 3.3 | 1.5 |

### 10.7 Caveats (read these before quoting any number)

1. **Simulator, not field data.** There is one fault mode (outer-race), one sensor axis,
   clean impulses, stationary healthy behaviour, no sensor faults, no process changes
   and no maintenance interventions. Expect lower detection and more false alarms on
   real machines.
2. **Lead time is set by the simulator's degradation-duration assumption** (4–8 days).
3. **The false-alarm estimate is based on 1 event.** With so few events the uncertainty
   is very large, so "1 in 744.6 machine-days" is a point estimate only.
4. **100 % detection is a property of a fully detectable simulated fault.** The ROI
   multiplies it by `detectable_fraction = 0.6`, but every input is still an assumption.
5. **ROI is a model.** Payback ranges from "never" to 1.2 months across the sensitivity
   grid. Switching from simulated detection to the config's more conservative detection
   inputs moves the base case from 4.6 to 6.9 months.
6. `max_samples="auto"` means each tree sees at most 256 of the 706 training windows.

---

## 11. Testing and QA

### 11.1 How to run

```bash
.venv/bin/python -m pytest                                    # make test  -> 110 passed
.venv/bin/python -m pytest --cov=smartfactory --cov-report=term-missing   # make cov
.venv/bin/ruff check . && .venv/bin/ruff format --check .     # make lint
```

Pytest configuration: `testpaths = ["tests"]`, `addopts = "-q"`, and the filter
`error::pytest.PytestUnraisableExceptionWarning`, so unraisable exceptions (for example
from un-closed resources) fail the run. An autouse fixture disables logging below
WARNING during tests. No broker, Azure account or Pi is needed.

Ruff: line length 100, target `py311`, rule sets `E F W I B UP N SIM RUF C4 PT`.
`RUF001-003`, `N803` and `N806` are ignored (sklearn-style `X`). Tests also ignore
`N802`, `PT011` and `PT018`.

### 11.2 Test inventory (110 tests in 17 files; +2 K1 regression tests in `test_config_logging.py`)

| File | Tests | What it covers |
|---|---|---|
| `test_alerts.py` | 6 | k-of-n examples, single outliers suppressed, streaming equals vectorised, invalid k/n (parametrised), event grouping |
| `test_bridge.py` | 7 | Offline sink, dead-letter including topic mismatch, duplicates dropped, bounded dedup window, sink error counted, Azure sink properties and `message_id`, Azure fallback |
| `test_buffer.py` | 4 | FIFO peek/ack, drop-oldest with counter, persistence across restart (including `seq`), invalid bound |
| `test_config_logging.py` | 4 | Settings from env, secrets not in repr, bridge mode rules, JSON formatter extras, idempotent logging setup |
| `test_consumer.py` | 4 | Streaming equals batch k-of-n, batch equals single, invalid or unknown-machine events skipped, empty model dir raises |
| `test_end_to_end.py` | 3 | Demo lossless and detects (lead ≤ 96 h, backlog > 50); CLI `simulate → train → detect → roi`; `train` from a bridge JSONL |
| `test_evaluate.py` | 3 | Single-run metrics consistent, reports written, deterministic |
| `test_features.py` | 10 | Sine-wave closed forms, match against scipy, Gaussian kurtosis ≈ 3 and impulses raise it, constant signal, invalid input (parametrised), temperature slope per hour, single sample |
| `test_hardware.py` | 5 | ADXL345 register writes and decode with a fake bus, bad DEVID and parameters, DS18B20 parse (CRC, negative values, 85 °C), sysfs discovery, `HardwareSensor` window (sleep count) |
| `test_leadtime.py` | 5 | Lead time, detection with false alarm, missed detection, event straddling onset counts as a false alarm, invalid timeline |
| `test_model.py` | 4 | Separates faults, threshold equals the calibration quantile, deterministic and persisted, errors |
| `test_mqtt_paho.py` | 6 | Fake paho client: QoS 1 waits for ack, publish failures, subscribe dispatch and re-subscribe on reconnect, handler exceptions swallowed, connect error, refused CONNACK |
| `test_qa_robustness.py` | 16 | QA regressions (11.3) |
| `test_roi.py` | 6 | Hand-computed case, false alarms can kill payback, more detection pays back faster, default config renders, evaluation override, validation |
| `test_schema.py` | 12 | Round-trip, 8 invalid-document cases, NaN and missing feature, topics, dedup key |
| `test_simulator.py` | 7 | Same seed bit-identical, seeded random timeline, streaming equals random access, monotone degradation curve, failure versus healthy, truth metadata and bounds, presets and validation |
| `test_store_and_forward.py` | 6 | Offline buffering then in-order flush, reconnect respects back-off, bounded buffer in a long outage, run to exhaustion and shutdown, publisher stops at the first failure, back-off sequence and jitter |

Coverage (measured): **92 % total**. Notable modules: `cli.py` 66 %, `bridge/sinks.py`
90 %, `mqtt.py` 92 %, `sensors/hardware.py` 93 %. Many core modules (alerts, bridge,
consumer, config, demo, features, roi) are at 100 %. `__main__.py` is 0 %, and
`azure/function_app/` is not measured.

### 11.3 QA bugs fixed (`tests/test_qa_robustness.py`)

| # | Bug | Fix in code | Regression test(s) |
|---|---|---|---|
| 1 | **Back-off overflow**: `2.0 ** 1024` raised `OverflowError` after about 17 h of outage at the 60 s cap, crashing the agent | `ExponentialBackoff.next_delay` catches `OverflowError` and uses `inf`, which is then capped | `test_backoff_survives_a_long_outage` (5,000 attempts, all ≤ 66 s) |
| 2 | **Dedup on seq reset**: a re-flashed Pi restarting at `seq=0` had its new data dropped as duplicates | `dedup_key = (device_id, seq, timestamp)` | `test_bridge_does_not_drop_new_data_after_device_seq_reset` |
| 3 | **Lax pydantic coercion**: `true` became `seq=1`, `"7"` was accepted, `1024.0` was accepted as an int, epoch `0` became 1970, `"0.5"` was accepted as a float | `strict=True` on all schema models | `test_schema_rejects_wrong_json_types` (5 cases), `test_schema_still_accepts_integer_json_for_float_fields` |
| 4 | **Missing timestamp and size checks**: future, pre-2020 and oversized payloads were accepted | `MIN_TIMESTAMP` (2020-01-01), `max_future_skew` 5 min, `max_payload_bytes` 64 KiB in `Bridge.handle` | `test_bridge_dead_letters_implausible_timestamps` (3 cases), `test_bridge_accepts_old_buffered_data_and_small_clock_skew`, `test_bridge_dead_letters_oversized_payload` |
| 5 | **One bad window killed the agent** (for example a NaN from an I2C glitch) | `EdgeAgent.step` catches `ValueError` (including pydantic), counts `invalid_windows`, and continues | `test_edge_agent_skips_an_invalid_window_instead_of_crashing` |
| 6 | **False-alarm rounding**: the rate was rounded to 4 dp (0.0013 instead of 0.001343, a 3 % error fed into the ROI) | `summarize` rounds `false_alarms_per_machine_day` to 6 dp | `test_false_alarm_rate_is_not_rounded_to_four_decimals` |
| 7 | **`detect` counted post-failure alerts**, which could give negative lead times | `cmd_detect` only counts starts with `onset ≤ start ≤ failure` | `test_cli_detect_ignores_alerts_after_failure` |

That makes 16 test cases in total (3 + 5 + 1 + 3 + 1 + 1 + 1 + 1 after parametrisation).

### 11.4 CI (`.github/workflows/ci.yml`)

Triggers: push to `main` and every pull request. Permissions: `contents: read`.

| Job | Runner | Steps |
|---|---|---|
| `lint-test` (matrix Python 3.11 and 3.12, `fail-fast: false`) | ubuntu-latest | checkout@v4; setup-uv@v5; setup-python@v5; `uv venv` and `uv pip install -e ".[dev]"`; `ruff check .`; `ruff format --check .`; `pytest --cov=smartfactory --cov-report=term`; smoke run `smartfactory evaluate --seeds 3 --machines 2 --out /tmp/reports` and `smartfactory roi --evaluation /tmp/reports/evaluation_summary.json --out /tmp/reports/roi.md` |
| `docker` | ubuntu-latest | `docker build -t smartfactory-pdm:ci .`, then `docker run --rm smartfactory-pdm:ci roi --evaluation none --out /tmp/roi.md` |

CI does not start Mosquitto, run the compose stack, or touch Azure.

---

## 12. Operations runbook

### 12.1 What to monitor

| Signal | Source | Healthy | Investigate when |
|---|---|---|---|
| Edge pending backlog | `pending` in `connect failed; buffering` and `connected; draining buffer` logs; `SELECT COUNT(*) FROM outbox` | 0–1 | growing steadily |
| Edge drops | `SELECT value FROM meta WHERE key='dropped'` (not logged) | 0 | > 0, meaning data loss beyond the bound |
| Edge connect failures | WARNING `connect failed; buffering` with `retry_in_s` | rare | continuous |
| Invalid windows | WARNING `skipping invalid window` | none | recurring, which points to a sensor or wiring fault |
| Bridge counters | INFO `bridge stats` every 30 s: `received forwarded duplicates invalid sink_errors` | `forwarded ≈ received`, `invalid = 0`, `sink_errors = 0` | any `sink_errors`; rising `invalid` |
| Dead-letter file | `SF_BRIDGE_DEAD_LETTER_PATH` | empty | any line; read its `error` field |
| Azure send failures | WARNING `iot hub send failed` with `id=device:seq` | none | any (the data went to the JSONL fallback) |
| Message cadence | 1 message per device per window (144 per day at 600 s; slightly more in hardware mode, see 4.2) | steady | gaps |
| Alerts | WARNING `maintenance alert` (consumer) / `maintenance alert: {...}` (Function) | | each one is an inspection ticket |
| Broker | Mosquitto stdout (`log_dest stdout`) | | |

Log format: use `--log-format json` in production. Each `extra` key becomes a top-level
JSON field. The keys are `ts, level, logger, msg`, and `exc` when there is an exception.
Logs from the `azure`, `paho` and `urllib3` libraries are raised to WARNING.

### 12.2 Troubleshooting (symptom, cause, fix)

| Symptom | Likely cause | Fix |
|---|---|---|
| `bridge run` exits at once with `ValueError: Invalid Connection String - Unable to parse` | `IOTHUB_DEVICE_CONNECTION_STRING` holds a malformed (non-blank) value. Blank values no longer trigger this (K1 fixed) | Use `bridge run --offline`, set `SF_BRIDGE_MODE=offline`, delete the empty line from `.env`, or supply a real string |
| `ValueError: mode=azure requires IOTHUB_DEVICE_CONNECTION_STRING` | `SF_BRIDGE_MODE=azure` without a string | Set the string or change the mode |
| Edge logs `connect failed; buffering ... Connection refused` repeatedly | Broker down or unreachable, or wrong `SF_MQTT_HOST`/`PORT` | Fix connectivity. Data is buffered; the retry interval caps at about 60–66 s. |
| Connects, then `mqtt connect refused` | Broker rejected CONNECT (authentication or ACL) | Check `SF_MQTT_USERNAME`/`PASSWORD` and the broker ACLs |
| Two devices keep disconnecting each other | Duplicate MQTT client IDs (the edge uses `device_id`) | Give every Pi a unique `SF_DEVICE_ID` |
| Dead-letter `device_id does not match topic` | `SF_DEVICE_ID` differs from the topic, e.g. a custom publisher | Align them; the topic is derived from `SF_DEVICE_ID` |
| Dead-letter `timestamp before 2020 (device clock not set?)` | The Pi clock is not synchronised (no RTC) | Enable NTP and wait for `time-sync.target` |
| Dead-letter `timestamp in the future` | Pi clock more than 5 minutes ahead of the bridge | Synchronise clocks on both sides |
| Dead-letter `payload larger than 65536 bytes` | A non-conforming publisher | Fix the publisher |
| Dead-letter with pydantic text, `window_seconds must equal n_samples / sample_rate_hz` | Inconsistent metadata | Fix the publisher; the edge agent always computes it consistently |
| Dead-letter pydantic `schema_version Input should be '1.0'` | Newer or older producer | Upgrade the bridge or the producer together |
| `skipping invalid window` with `non-finite samples` or a temperature range error | I2C glitch, a sensor fault, or a disconnected probe | Check the wiring. The DS18B20 reports `85 C` (power-on) or a CRC failure, and `RuntimeError: DS18B20 read failed` after 3 tries. |
| Agent crashes at start: `unexpected ADXL345 DEVID` | Wrong address or wiring, or not an ADXL345 | `i2cdetect -y 1` should show `53`; check SDO and CS |
| `no DS18B20 found; enable 1-Wire ...` | Overlay missing or wiring wrong | Add `dtoverlay=w1-gpio,gpiopin=4`, reboot, check the 4.7 kΩ pull-up |
| `smbus2 is required for the ADXL345 driver` | Missing `[pi]` extra | `uv pip install -e ".[pi]"` |
| `rate_hz must be one of [...]` | Unsupported `SF_ADXL345_RATE_HZ` | Use 100, 200, 400, 800, 1600 or 3200 |
| `bridge stats` shows `sink_errors > 0` | Disk full, permissions, or Azure failing **and** the fallback failing too | Fix storage. Those messages are lost (K2). |
| Bridge `duplicates` climbing | QoS 1 redeliveries (normal in small numbers), or a replayed simulation | Normal unless it is large; see 9.4 for the simulated-container replay |
| Function fails at start with `FileNotFoundError: no *.joblib models in ...` | Models not deployed, or wrong `SF_MODEL_DIR` | Deploy `models/` and set `SF_MODEL_DIR` |
| Function logs `no model for machine` | A new machine without a model | Train on its commissioning data and deploy the model |
| `ValueError: unsupported model format` | joblib from a different `MODEL_FORMAT_VERSION` | Retrain with the current code |
| `need more healthy windows to train` | Fewer than 71 healthy windows (at least 50 fit and 20 calibration windows are required) | Collect more commissioning data or increase `--train-days` |
| `train_days must be shorter than the healthy period` (evaluate) | `--train-days` ≥ the simulated healthy period (at least 10 days) | Use a smaller `--train-days` |
| `demo` exits with code 1 | `lossless` was false | Inspect `demo_summary.json` (edge `dropped` and `pending`, bridge stats) |
| Bridge offline for a long time, then gaps | Mosquitto `max_queued_messages 10000` per persistent client was exceeded | Keep the bridge up, raise the limit, or run a second bridge instance with a different client ID |

### 12.3 Recovery behaviours to know

- **Broker outage:** the edge keeps sampling, buffers up to 50,000 messages, backs off
  for at most about 66 s, and flushes oldest-first after it reconnects. The demo verified
  this losslessly for a 12 h outage.
- **Bridge outage:** the bridge's session is persistent (`clean_session=False`, a fixed
  client ID), and Mosquitto has `persistence true`, so the broker queues QoS 1 messages
  for it, up to `max_queued_messages 10000`.
- **Bridge restart:** the dedup memory is lost, so redeliveries that arrive just after a
  restart can be forwarded twice. Downstream consumers must tolerate duplicates, for
  example by deduplicating on `(device_id, seq, timestamp)`.
- **Azure outage:** messages go to the local JSONL fallback. There is **no automatic
  replay**. Re-send them with your own tooling (`read_jsonl` together with
  `AzureIoTHubSink`).
- **Pi re-flash or lost SQLite file:** `seq` restarts at 0. The bridge still accepts the
  data thanks to the timestamp in the key, but the IoT Hub `message_id` values
  (`device:seq`) repeat (K4).

### 12.4 Scaling

| Concern | Current state | Path |
|---|---|---|
| Message volume | 144 messages per machine per day; 50 machines give 7,200 per day. The config comment puts one S1 unit at 400k per day. | One S1 unit is ample, per the config's assumption |
| Bridge | Single process; `handle` runs under a lock | Shard by site with separate client IDs or shared subscriptions; keep a dedup store outside the process (for example Redis) |
| k-of-n state | `StreamingDetector._smoothers` lives in process memory, per Function instance | **Durable Entities** (one entity per machine holding the last n flags and the active flag), Redis, or **Azure Stream Analytics** windowing (for example a count of anomalous windows over a hopping or sliding 60-minute window per `machine_id`). The README and the consumer docstring both name these options; none is implemented. |
| Event ordering | Sorting happens within each batch only; partitions are not coordinated | Partition by `machine_id` (the bridge sends as one device, so set routing or partition keys accordingly) or use per-machine sequencing in the state store |
| Models | One joblib per machine, loaded at Function start | Store models in Blob Storage or a registry with versioning |

### 12.5 Retraining after maintenance

The repository has **no** retraining automation or drift handling. A detector is tied to
the healthy behaviour of the bearing it was trained on, so you must retrain after a
bearing replacement or any major mechanical change. A procedure that uses only existing
commands:

1. Record the maintenance timestamp for the machine.
2. Let the machine run healthy for the commissioning period (default 7 days, 1,008
   windows; the code's absolute minimum is 71 windows, but use a full week so the data covers
   shifts and the weekly cycle).
3. Extract the post-maintenance data from the sink into its own file, starting at the
   maintenance time. `train` uses each machine's **first** timestamp in the file as the
   start of the training window.
4. `smartfactory train --features post_maint.jsonl --machine-id M1 --train-days 7 --model-dir models_new`
5. Check `threshold`, `n_train` and `n_calibration` against the previous model. Back-test
   with `smartfactory detect` on the post-maintenance data to make sure there are no
   sustained alerts.
6. Deploy `models_new/M1.joblib` to `SF_MODEL_DIR` and restart the Function so it reloads
   models. Reset that machine's k-of-n state; a restart does this because the state is in
   memory.
7. Suppress or annotate alerts during the commissioning period.

---

## 13. Security, limitations, known issues, roadmap

### 13.1 Security posture

| Area | Current | Recommendation for a plant |
|---|---|---|
| Broker authentication | `allow_anonymous true` on plain TCP 1883 (`mosquitto.conf`) | TLS on 8883 (cafile, certfile, keyfile), `password_file`, per-device ACLs restricting each device to `factory/<site>/<device>/telemetry`. The config file's own comment says the same. |
| Edge TLS | Supported (`SF_MQTT_TLS`, `SF_MQTT_CA_CERTS`). No client-certificate option. | Add client certificates if mutual TLS is needed |
| Secrets | `SecretStr` for the MQTT password and the IoT Hub string; never in logs or reprs (tested) | Keep them in `EnvironmentFile` (0600) or Key Vault, not `.env` in the repository (`.env` is gitignored) |
| IoT Hub identity | One SAS key device (the bridge) | Store the key securely; rotate; consider X.509; per-device identities if the edge talks to the hub directly |
| Container | Non-root user (uid 10001); slim base image | Pin the image digest; scan images |
| Input validation | Strict schema, size limit, topic and device consistency, timestamp plausibility | A device can still impersonate another device on its own topic if ACLs are missing |
| Dead-letter contents | Up to 4 KiB of the raw payload | Treat it as potentially sensitive operational data |
| Model files | `joblib` (pickle) loading | Load only trusted model files; joblib executes code on load |

### 13.2 Limitations (as stated in the README and confirmed in code)

- **Simulated data only** for all metrics.
- Not tested against a real broker or a real IoT Hub. The paho path uses fake clients,
  the Docker stack was not run, and the Function was not deployed.
- `azure-iot-device` 2.15 is a release candidate.
- k-of-n state is in process memory.
- No alert hysteresis; the evaluation counts only the first sustained alert after onset.
- No drift handling or retraining after maintenance.
- The local Mosquitto allows anonymous access.

### 13.3 Known issues found during this playbook pass (unfixed)

The repository contains no QA report of items that QA left open. The list below comes
from reading and exercising the code. Items marked **verified** were reproduced with
commands.

| ID | Issue | Impact | Evidence | Suggested fix |
|---|---|---|---|---|
| K1 | An **empty** `IOTHUB_DEVICE_CONNECTION_STRING` counts as configured in `auto` mode, so the bridge crashes at startup with `ValueError: Invalid Connection String` | `cp .env.example .env` followed by `bridge run`, or the compose `bridge` service with no string, crash or crash-loop. This contradicts the README's "offline unless set". | **FIXED 2026-12-03**: `field_validator` in `BridgeSettings` maps blank to `None`; regression test `test_blank_connection_string_stays_offline` | — |
| K2 | A sink write error drops the message (counted in `sink_errors` only). The broker has already acknowledged it, so it is never redelivered. | Data loss when the disk is full or the JSONL write fails (including when the Azure fallback also fails) | code (`Bridge.handle`) | Dead-letter or spool on sink failure; raise an alert on `sink_errors` |
| K3 | The Azure fallback JSONL is never replayed to IoT Hub | Cloud-side gaps after an Azure outage | code (`AzureIoTHubSink`) | Add a replay job |
| K4 | The IoT Hub `message_id` is `device_id:seq` (no timestamp), unlike the bridge dedup key | Downstream deduplication on `message_id` would drop real data after a seq reset | code and test `test_azure_sink_sends_with_properties` | Include the timestamp, or use a UUID with the key as a property |
| K5 | The buffer `dropped` counter and the agent's `invalid_windows` and `connect_failures` are not logged or exported periodically | Silent data loss during very long outages | code (only the demo reports them) | Log them in the agent; expose metrics |
| K6 | Hardware timing: the window cadence is about 540 s plus read time (not 600 s); the reported `sample_rate_hz`/`window_seconds` are the *configured* values; at 3200 Hz the reads are not paced | Metadata can misstate the effective sample rate; the cadence drifts | code (`HardwareSensor.read_window`, `ADXL345.read_burst`); test asserts 4 sleeps for 5 temperatures | Schedule against a monotonic clock; measure the effective rate; use the FIFO or SPI |
| K7 | In hardware mode SIGTERM waits for the current window (blocking `time.sleep`) | Slow stop; systemd may SIGKILL after `TimeoutStopSec` (the buffer is safe) | code | Use `stop_event.wait` inside `HardwareSensor` |
| K8 | Simulated edge containers exit at simulated failure and are restarted by compose, replaying the timeline with new `seq` numbers | Duplicate timestamps in the sink during long compose runs | code and compose (`restart: unless-stopped`); not observed | Loop or stop deliberately; dedupe on `(device_id, timestamp)` downstream |
| K9 | Bridge dedup memory (100k keys) is lost on restart | Possible duplicates after a bridge restart | code | Persist the dedup state, or deduplicate downstream |
| K10 | `smartfactory detect` does not exclude the training period or report false alarms | Its output can list training-period events | code (`cmd_detect`) | Add `--train-days` and false-alarm accounting |
| K11 | The Function stub's `requirements.txt` references `smartfactory-pdm`, which is not published, and the docstring omits `SF_ALERT_K` and `SF_ALERT_N` | Deployment friction | code | Vendor the wheel; update the docstring |
| K12 | The scikit-learn version is stored in the model but not checked on load | Version skew can silently change scoring | code (`AnomalyDetector.load`) | Warn or fail on a mismatch |
| K13 | The DS18B20 parser rejects any exact 85.000 °C reading as the power-on value | A genuine 85 °C reading is treated as an error (an edge case) | code | Re-read the sensor once before rejecting an 85 °C value |
| K14 | SQLite `synchronous=NORMAL` in WAL mode | On power loss the most recent committed rows can be lost; the database stays consistent | code | Use `FULL` if every window matters more than SD-card wear |
| K15 | Cosmetic: the type hint `Bridge._seen: OrderedDict[tuple[str, int], None]` does not match the 3-tuple key | none | code | Fix the annotation |

### 13.4 Phased roadmap to a real plant rollout (proposal)

```mermaid
flowchart LR
  P0["Phase 0<br/>Fix K1, K2, K5<br/>Harden broker (TLS, ACL)"] --> P1["Phase 1: Lab re-validation<br/>2 machines, real Pi + broker + IoT Hub<br/>measure effective sample rate"]
  P1 --> P2["Phase 2: Shadow pilot<br/>5-10 machines, alerts logged not acted on<br/>collect maintenance labels"]
  P2 --> P3["Phase 3: Production pilot<br/>Durable state, CMMS hook,<br/>retraining SOP, dashboards"]
  P3 --> P4["Phase 4: Plant rollout<br/>50 machines, ROI re-baselined<br/>on measured data"]
```

| Phase | Goal | Exit criteria |
|---|---|---|
| 0. Hardening | Fix K1, K2, K4 and K5; enable TLS, passwords and ACLs; publish a wheel for the Function | CI green; compose stack runs offline without a connection string |
| 1. Lab re-validation | Run the real stack on 2 machines; measure the effective ADXL345 rate; run the bridge into IoT Hub and the Function | 2+ weeks of telemetry with no `sink_errors`; latency and loss measured |
| 2. Shadow pilot | 5–10 machines; alerts logged but not dispatched; record every maintenance event and failure | Measured false alarms per machine-day and detection against real events; threshold, k and n tuned |
| 3. Production pilot | Durable Entities or Stream Analytics for k-of-n; CMMS or Teams integration; retraining runbook (12.5); hysteresis | Alerts reviewed by maintenance; mean time to acknowledge tracked |
| 4. Rollout | 50 machines; capacity check (S1 units); re-run `smartfactory roi` with measured failure rates, downtime cost and FA rate | A payback figure based on plant data, not on simulation |

---

## 14. Resume to repository mapping and interview prep

### 14.1 Claim by claim

| Resume claim | Where it lives in code | What the repository honestly supports |
|---|---|---|
| Raspberry Pi sensor nodes with vibration and temperature sensing | `sensors/hardware.py` (ADXL345 I2C, DS18B20 1-Wire), `edge/agent.py`, `features.py` | Drivers and the edge agent exist and are unit-tested with fakes. No real-hardware run is recorded in the repository. |
| MQTT streaming with store-and-forward | `mqtt.py` (paho QoS 1), `edge/buffer.py`, `edge/publisher.py` | Implemented. Lossless through a 12 h simulated outage in the demo (4,610/4,610). Paho is tested only against a fake client. |
| Azure IoT Hub integration | `bridge/sinks.py::AzureIoTHubSink`, `azure/function_app/` | Implemented against the SDK; tested with a fake client. **Not exercised against a real hub.** The Function was never deployed. |
| Isolation Forest anomaly detection | `analytics/model.py`, `analytics/alerts.py` | Implemented, with per-machine calibration and 4-of-6 smoothing |
| "Faults flagged ~48 h ahead on 2 lab machines at IIT Jodhpur" | `simulation/evaluate.py`, `reports/evaluation.md` | **Not reproducible from this repository.** It holds no lab data. On **simulated** data the median lead is 67.35 h, p10 45.61 h, minimum 35.86 h, and 86 of 100 runs are at or above 48 h. The README itself labels the 48 h figure as the pilot's own number, "not something this repository reproduces". |
| "< 12-month payback for 50 machines" | `roi.py`, `config/roi_assumptions.toml`, `reports/roi.md` | It is a **model**. With the assumptions and simulated detection, payback is 4.6 months; with the config-default detection, 6.9 months. Across the sensitivity grid it ranges from "never" to 1.2 months, and it exceeds 12 months when downtime costs USD 100–250 per hour or failures are ≤ 0.25 per machine-year. |
| 2 machines | `preset_config` (pump M1, blower M2), the demo and the compose stack use 2 | Two simulated machine profiles that stand in for the lab pair |

**Suggested honest phrasing:**
> "Built an edge-to-cloud predictive-maintenance pipeline (Raspberry Pi, MQTT with
> SQLite store-and-forward, Azure IoT Hub, per-machine Isolation Forest). In a seeded
> 100-run bearing run-to-failure simulation it detected every fault, with a 67 h median
> lead time and 1 false alarm in 745 machine-days. A parametrised ROI model gives a
> payback of under 12 months for a 50-machine plant under stated assumptions."

Mention the ~48 h lab figure only if you can back it with the pilot's own records, and
say that it came from the pilot, not from this codebase.

### 14.2 Likely interview questions with answers grounded in the code

1. **Why compute features on the edge instead of streaming raw vibration?**
   A 1,024-sample burst becomes 7 numbers. A message is about 412 bytes (about 555 with
   simulator truth). 50 machines produce 7,200 messages per day, which fits one IoT Hub
   S1 unit with a lot of room. The trade-off is that raw spectra are not available in
   the cloud for diagnosis.

2. **How do you guarantee no data loss during a network outage?**
   Write-ahead SQLite outbox: each message is persisted before publishing and deleted
   only after the PUBACK (`StoreAndForwardPublisher`). The buffer is bounded at 50,000
   and drops the oldest first, with a counter. `seq` is persisted. The demo stayed
   lossless through a 12 h outage. It is not loss-free in every case: drops beyond the
   bound, sink errors on the bridge (K2) and SQLite `synchronous=NORMAL` on power loss
   are all ways to lose data.

3. **QoS 1 delivers at least once. How are duplicates handled?**
   The bridge deduplicates on `(device_id, seq, timestamp)` with an LRU of 100k keys.
   The timestamp is included so that a re-flashed Pi whose `seq` resets is not dropped
   (QA fix 2). The weakness is that the dedup memory is in-process and is lost on
   restart.

4. **Why Isolation Forest, and why no labels?**
   A new plant has no failure history. The model trains per machine on 7 healthy days,
   using 70 % to fit and 30 % to calibrate the threshold at the 99th percentile of
   held-out scores. Isolation Forest is cheap, needs no labels, and handles mixed
   feature scales after standardisation.

5. **Why log-transform some features?**
   Isolation Forest samples split points uniformly over a feature's range. Healthy
   knocks with kurtosis above 100 would stretch that range and blunt sensitivity. RMS,
   peak, crest factor and kurtosis are log-scaled, then standardised.

6. **How is the alarm threshold chosen, and what does it imply?**
   It is the 0.99 quantile of scores on the held-out healthy slice, so about 1 % of
   healthy windows are flagged. Without smoothing that gives 0.815 false alarms per
   machine-day, which is unusable. 4-of-6 smoothing reduces it to 0.0013.

7. **Why 4-of-6?**
   Six windows is one hour. Shop-floor transients affect a single window, and a bearing
   defect persists. The trade-off is up to an hour of extra latency and no hysteresis,
   which shows up as toggling events in `detect` output.

8. **How do you define lead time and false alarms?**
   Lead time is `failure_time − start of the first alert event that starts in
   [onset, failure]`. A false alarm is an event that starts in [end of training, onset).
   An event straddling the onset counts as a false alarm, not a detection. The
   false-alarm rate is false alarms divided by the healthy machine-days evaluated.

9. **Your evaluation shows 100 % detection. Why should anyone trust that?**
   They should not treat it as field performance. It is a clean, single-mode simulated
   fault with stationary healthy data. It validates the pipeline's logic and lets you
   compare detectors on the same runs. Real data needs a shadow pilot (roadmap phase 2).

10. **How does it compare with a simple threshold?**
    On the same 100 runs, RMS > mean + 3σ with 4-of-6 also detects 100 % with zero false
    alarms, but its median lead is 34.56 h against 67.35 h, because RMS rises late.
    Kurtosis and crest factor respond earlier to impacts.

11. **What happens when the Pi's clock is wrong?**
    The bridge dead-letters timestamps before 2020 (an unsynchronised Pi without an RTC)
    or more than 5 minutes in the future. Old but valid buffered data is accepted.

12. **How would you scale the cloud side to many Function instances?**
    k-of-n state is currently per process. Move it to Durable Entities keyed by machine,
    or to Redis, or do the windowing in Stream Analytics. Keep batch scoring vectorised
    per machine (`process_batch`).

13. **What did QA find, and what does that tell you?**
    Seven bugs (11.3). The most instructive were the back-off overflow after about 17 h,
    lax pydantic coercion (`true` became `seq=1`), and the false-alarm rate rounding
    that skewed the ROI by 3 %. All of them sat at the edges of the happy path, which is
    why there are now regression tests for each one.

14. **How is the ROI calculated, and how sensitive is it?**
    Prevented failures = failures × detection rate × detectable fraction (0.6) ×
    actionable fraction (0.8). The benefit is the downtime and repair cost difference;
    false-alarm inspections and opex are subtracted. The base case is 4.6 months. At USD
    100/h and 0.1 failures per machine-year it never pays back. The point to make is that
    the answer depends on plant inputs, not on the model.

15. **What would you change before a real deployment?**
    Fix the empty-connection-string crash (K1) and sink-error loss (K2); add TLS and ACLs
    to the broker; export edge metrics (`dropped`); use the ADXL345 FIFO or SPI and
    measure the effective sample rate; add durable k-of-n state, hysteresis and a
    retraining procedure; then run a shadow pilot to measure real false-alarm and
    detection rates.

16. **Why is `schema_version` a literal and the schema strict?**
    So that consumers fail loudly on documents they don't understand, and malformed
    types (`"7"`, `true`, epoch ints) are rejected instead of silently coerced. Rejects
    go to the dead-letter file with the reason.

---

## Appendix A: README and code disagreements

> **Status (2026-12-03):** items 1, 2, 3 and 5 are fixed (code fix for 1; README corrected for 2, 3, 5). Item 4 is covered by the README's existing sample-rate caveat.

| # | README says | Code or measurement says |
|---|---|---|
| 1 | Local stack: "The bridge runs offline (JSONL sink) unless `IOTHUB_DEVICE_CONNECTION_STRING` is set" (also in the compose header comment) | Compose passes the variable as an **empty string** by default (`${...:-}`), and `.env.example` defines it as empty. `BridgeSettings` treats `""` as set, so `auto` mode builds an Azure client, which raises `ValueError: Invalid Connection String - Unable to parse` (verified, K1). |
| 2 | "Each 10-minute window sends **about 350 bytes** (about 550 with simulator ground truth)" | Measured on demo messages: median **412 bytes** without `sim`, about 555 with it |
| 3 | "Run the agent under systemd with `Restart=always`. SIGTERM triggers a graceful shutdown." | Correct for simulated mode. In hardware mode the signal is honoured only after the current window (up to about 9+ minutes) (K7). There is no unit file in the repository. |
| 4 | Diagram: "ADXL345 accelerometer, I2C, 3.2 kHz burst" and "10-minute windows" | At 3200 Hz the driver does not pace reads, so the effective rate is set by I2C and Python (the README's own caveat says about 800–1600 Hz). The hardware window cadence is about 540 s plus read time, not 600 s (K6). |
| 5 | Azure side: lists the Function's model loading but not its k and n settings; the Function docstring lists three app settings | `function_app.py` also reads `SF_ALERT_K` and `SF_ALERT_N` |
| 6 | "Plug in your plant's failure history ... before quoting a payback figure" (consistent) and the pilot's "under 12 months" | Consistent: the repository's 4.6 months is model output; the sensitivity grid includes cells over 12 months and "never" |

Everything else in the README that was checked (test count (now 110) and about 10 s, all
result tables, demo numbers, ROI figures, CLI commands, wiring, environment variables in
`.env.example`, pinning rationale) matches the code and the regenerated outputs.
