# Smart Factory IoT Pilot: Predictive Maintenance

An edge-to-cloud predictive-maintenance pipeline: **Raspberry Pi** sensor nodes on each
machine stream vibration and temperature features over **MQTT** to a gateway that
forwards them to **Azure IoT Hub**, where a per-machine **Isolation Forest** flags
developing bearing faults before they cause a failure.

This repository rebuilds the IIT Jodhpur two-machine lab pilot as an open, testable
codebase. It contains a bearing run-to-failure simulator, a Monte-Carlo evaluation and
an ROI model for a 50-machine plant, and the whole thing runs **offline on a laptop**:
no Pi, broker or Azure subscription needed.

> **About the numbers.** The original pilot reported that the model flagged faults
> **about 48 hours ahead** in simulated runs, and that a 50-machine business case paid back
> in **under 12 months**. Those are the pilot's own figures, not something this repository
> reproduces. All results below come from this repository's **simulator** and are labelled
> as such. The ROI depends entirely on the stated assumptions.

---

## Architecture

```mermaid
flowchart LR
  subgraph Machine["Each machine (x2 in the lab)"]
    ADXL[ADXL345 accelerometer<br/>I2C, 3.2 kHz burst]
    DS[DS18B20 temperature<br/>1-Wire, 1/min]
    PI["Raspberry Pi edge agent<br/>feature extraction<br/>SQLite store-and-forward"]
    ADXL --> PI
    DS --> PI
  end
  PI -- "MQTT QoS 1<br/>factory/{site}/{device}/telemetry<br/>JSON schema v1.0" --> MQ[(Mosquitto broker)]
  MQ --> BR["Bridge / gateway<br/>validate, de-duplicate<br/>dead-letter invalid"]
  BR -- "azure-iot-device<br/>D2C messages" --> HUB[(Azure IoT Hub)]
  BR -. "offline mode" .-> JSONL[(Local JSONL sink)]
  HUB -- "Event Hub-compatible endpoint" --> FN["Azure Function<br/>StreamingDetector<br/>Isolation Forest + k-of-n"]
  JSONL -.-> FN
  FN --> ALERT[Maintenance alert<br/>CMMS / Teams / email]
```

| Layer | Code | What it does |
|---|---|---|
| Sensors | `smartfactory.sensors` | `SensorSource` protocol; `hardware.py` has ADXL345 (smbus2) and DS18B20 (sysfs) drivers, imported lazily; `simulator.py` has the physics-flavoured bearing run-to-failure model |
| Edge | `smartfactory.edge`, `features.py` | Per-window RMS, peak, crest factor, kurtosis, skewness, temperature mean and slope. Every message is written to a bounded SQLite outbox *before* publishing and deleted only after the PUBACK. Reconnects use exponential back-off. `seq` is persisted per device |
| Transport | `smartfactory.mqtt` | `PahoTransport` (paho-mqtt 2.x, `CallbackAPIVersion.VERSION2`, auto-reconnect and re-subscribe) and an `InMemoryBroker` for tests and the demo |
| Bridge | `smartfactory.bridge` | Subscribes to `factory/+/+/telemetry`, validates against the pydantic schema, checks that the topic matches `device_id`, de-duplicates on `(device_id, seq, timestamp)`, then forwards to `AzureIoTHubSink` (falling back to JSONL on errors) or to a JSONL sink when offline |
| Cloud | `smartfactory.analytics`, `smartfactory.cloud`, `azure/function_app` | `StandardScaler` + `IsolationForest` per machine with a calibrated threshold, saved with joblib; k-of-n smoothing; lead-time metrics; an Event Hub-triggered Azure Function stub that calls the plain-Python consumer |
| Evaluation | `smartfactory.simulation` | Seeded Monte-Carlo runs to failure, with baselines |
| Business case | `smartfactory.roi`, `config/roi_assumptions.toml` | Capex, opex, avoided downtime and repair cost, false-alarm cost, payback, NPV, sensitivity grid |

### Telemetry message (schema v1.0)

```json
{
  "schema_version": "1.0",
  "device_id": "pi-m1",
  "machine_id": "M1",
  "seq": 1042,
  "timestamp": "2025-01-13T05:40:00Z",
  "window_seconds": 0.32,
  "sample_rate_hz": 3200.0,
  "n_samples": 1024,
  "features": {
    "vib_rms": 0.0634, "vib_peak": 0.171, "vib_crest_factor": 2.70,
    "vib_kurtosis": 2.46, "vib_skewness": -0.20,
    "temp_mean": 37.9, "temp_slope": 0.12
  },
  "sim": { "run_id": "M1-seed7", "degradation": 0.0, "fault_active": false,
           "fault_onset": "...", "failure_time": "..." }
}
```

`sim` is only present for simulated devices. It carries ground truth for evaluation and
is never used as a model input. Unknown fields, a different `schema_version`, values of
the wrong JSON type (the schema is strict, so `"7"` or `true` is not coerced to an int),
naive timestamps, non-finite values and inconsistent window metadata are all rejected.
The bridge also rejects payloads over 64 KiB, timestamps before 2020 (an unsynchronised
Pi clock) and timestamps more than 5 minutes in the future. Rejected messages go to the
dead-letter file.

### Design decisions

* **Features are computed on the edge.** Each 10-minute window sends about 410 bytes (about 550 with simulator ground truth)
  instead of the raw 1024-sample burst, so 50 machines produce about 7,200 messages a
  day. That fits comfortably in one IoT Hub S1 unit (400k messages a day).
* **At-least-once delivery.** QoS 1 plus a write-ahead outbox means a message can arrive
  twice, for example when a PUBACK is lost. The bridge de-duplicates on `(device_id, seq, timestamp)`,
  and `seq` survives restarts because it is stored in the same SQLite file. The timestamp is
  part of the key so that a re-flashed Pi, whose `seq` restarts at 0, is not mistaken for
  a redelivery.
* **Bounded buffer that drops the oldest first.** During a long outage the newest condition
  data is the most valuable. Dropped messages are counted.
* **No failure labels needed.** Each machine's detector trains only on its own
  commissioning (healthy) period. The first 70 % fits the forest and the last 30 % sets
  the alarm threshold at the 99th percentile of held-out scores.
* **Log-scaled heavy-tailed features.** Isolation Forest picks split values uniformly
  across a feature's range. A single healthy knock (kurtosis > 100) would otherwise
  stretch that range and leave the forest insensitive to moderate changes. Taking the
  log of RMS, peak, crest factor and kurtosis fixed missed detections seen during
  development.
* **k-of-n alert smoothing.** An alert needs at least 4 anomalous windows out of the
  last 6, which is one hour. Shop-floor transients are single-window events.

---

## Setup

Requires Python 3.11 or newer. These instructions use [uv](https://github.com/astral-sh/uv).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"     # add ",pi" on a Raspberry Pi
cp .env.example .env                                       # placeholders only
```

`azure-iot-device` is pinned to `>=2.15.0rc1`, the first release that accepts
paho-mqtt 2.x (2.14 pins `paho-mqtt<2`). Naming the release candidate explicitly lets
pip and uv resolve it without `--pre`.

## Usage

```bash
make test        # pytest
make lint        # ruff check + ruff format --check
make evaluate    # 2 machines x 50 seeds -> reports/evaluation.{md,json}, evaluation_runs.csv
make roi         # reports/roi.md + roi.json, using the evaluation's detection numbers
make demo        # in-process end-to-end demo -> reports/demo/
```

CLI (`smartfactory --help`):

| Command | Purpose |
|---|---|
| `smartfactory simulate --machine-index 0 --seed 1 --out data/m1.csv` | One simulated run to failure, as edge features (CSV) |
| `smartfactory train --features data/m1.csv --model-dir models` | Train per-machine detectors on the first `--train-days` (default 7). Accepts a bridge `.jsonl` sink too |
| `smartfactory detect --features data/m1.csv --model models/M1.joblib` | Scores, alert events and lead time (if ground truth is present) |
| `smartfactory evaluate --seeds 50 --machines 2` | Monte-Carlo evaluation |
| `smartfactory roi --config config/roi_assumptions.toml` | Business-case report |
| `smartfactory demo` | Simulated edge, in-memory MQTT with a 12 h outage, bridge, JSONL sink, training, streaming detector |
| `smartfactory edge run` | Edge agent on a real broker (settings from `SF_*` env vars) |
| `smartfactory bridge run [--offline]` | Bridge on a real broker. Uses Azure if `IOTHUB_DEVICE_CONNECTION_STRING` is set to a non-empty value (blank counts as unset) |

### Local stack (Docker)

```bash
docker compose up --build          # Mosquitto + edge-m1 + edge-m2 + bridge (offline sink)
docker compose stop broker         # outage: edges buffer to SQLite, back off
docker compose start broker        # edges reconnect and flush in order
docker compose exec bridge tail -n 2 /app/data/telemetry.jsonl
```

Set `IOTHUB_DEVICE_CONNECTION_STRING` in `.env` to forward to a real IoT Hub. Register
one device for the bridge, which acts as the gateway identity. Each message carries
`machine_id` and `source_device_id` as application properties for IoT Hub routing.

### Azure side

`azure/function_app/function_app.py` is a Python v2-model Azure Function with an Event
Hub trigger on the IoT Hub built-in endpoint. It loads `models/*.joblib` and calls
`smartfactory.cloud.handle_event_batch`, which scores the batch with vectorised scoring
per machine and keeps per-machine k-of-n state (`SF_ALERT_K` / `SF_ALERT_N`, default 4 of 6).
It is a deployment sketch: the logic it
calls is unit-tested, but the Function itself was not deployed as part of this work.

---

## Results (SIMULATED data)

Produced by `make evaluate` (2 machines × 50 seeds = 100 runs to failure, seed offset
1000) and `make roi`. The full tables are in `reports/evaluation.md` and `reports/roi.md`.

**Simulator setup:** 10-minute windows. Each run has 10–18 healthy days, then 4–8 days of
accelerating outer-race degradation to failure. The two machines are a 1485 rpm pump and a
2950 rpm blower. Two-shift load schedule, low-load Sundays, thermal lag, and random benign
knocks at 0.4 % of windows. The detector trains on the first 7 days of each run.

| Detector (same 100 runs) | Detection rate | Median lead time | Lead time p10–p90 | False alarms / machine-day |
|---|---|---|---|---|
| **Isolation Forest + 4-of-6 smoothing** | **100 % (0 missed)** | **67.3 h** | 45.6–89.3 h | **0.0013** (1 in 744.6 machine-days) |
| Isolation Forest, no smoothing | 100 %* | 125.8 h* | – | 0.815 |
| RMS > mean + 3σ, 4-of-6 | 100 % | 34.6 h | – | 0.0 |

\* Inflated by chance single-window flags that happen to fall after fault onset. The
false-alarm rate is the relevant number for this row.

Per machine (Isolation Forest + smoothing): M1 (pump) median lead 73.0 h, M2 (blower)
62.7 h. The first sustained alert fires at a median degradation index of 0.15, on a 0–1
scale from fault onset to failure.

**How this compares with the pilot's "~48 h ahead":** in this simulator the median lead
time is about 67 h and the 10th percentile is about 46 h. The simulated bearing fault
is clean and fully detectable, and the healthy periods are statistically stationary.
Real machines are messier, so treat these as best-case numbers for the pipeline, not
field performance. Lead time also scales directly with the simulator's assumed 4–8 day
degradation window.

**In-process demo** (`make demo`, seed 7, 10 healthy + 6 degradation days, broker down
from day 3.0 to 3.5): 4,610 windows were generated and all 4,610 reached the sink, with
0 duplicates and 0 invalid messages. The edge backlog peaked at 72 messages during the
outage. First sustained alert: M1 71.8 h before failure, M2 72.0 h before failure, with
no false alarms.

### Business case (model, not measurement)

Using `config/roi_assumptions.toml` (50 machines, USD 333 hardware and install per machine,
USD 16.5k one-off integration, 1 × IoT Hub S1, 0.5 unplanned failures per machine-year,
USD 500/h downtime, 60 % of failures with a detectable precursor, 80 % acted on in time)
plus the simulated detection rate (100 %) and false-alarm rate (0.0013 per machine-day):

| | |
|---|---|
| Capex | USD 33,150 |
| Opex | USD 5,020 / year |
| Net annual savings | USD 85,639 |
| **Payback** | **4.6 months** |
| NPV (5 y, 10 %) | USD 291,489 |

The sensitivity grid in `reports/roi.md` shows how much this depends on the inputs. At
USD 100/h downtime and 0.25 failures per machine-year, payback is about 40 months. At
USD 100/h and 0.1 failures per machine-year it never pays back. The detection rate comes from
best-case simulated data. Plug in your plant's failure history and downtime cost before
quoting a payback figure.

---

## Raspberry Pi hardware notes

**Bill of materials (per machine):** Raspberry Pi 4 (2 GB or more), ADXL345 breakout
(I2C), DS18B20 waterproof probe, 4.7 kΩ resistor, IP65 enclosure, and shielded cable.

**Wiring:**

| Sensor pin | Pi header pin | Notes |
|---|---|---|
| ADXL345 VCC | Pin 1 (3V3) | Do not use 5 V |
| ADXL345 GND | Pin 6 (GND) | |
| ADXL345 SDA | Pin 3 (GPIO2 / SDA1) | |
| ADXL345 SCL | Pin 5 (GPIO3 / SCL1) | |
| ADXL345 SDO | GND | Selects I2C address 0x53 |
| ADXL345 CS | 3V3 | Selects I2C mode |
| DS18B20 VDD (red) | Pin 1 (3V3) | |
| DS18B20 GND (black) | Pin 9 (GND) | |
| DS18B20 DATA (yellow) | Pin 7 (GPIO4) | 4.7 kΩ pull-up from DATA to 3V3 |

**OS configuration:**

```bash
sudo raspi-config nonint do_i2c 0
echo "dtoverlay=w1-gpio,gpiopin=4" | sudo tee -a /boot/firmware/config.txt
echo "dtparam=i2c_arm_baudrate=400000" | sudo tee -a /boot/firmware/config.txt
sudo reboot
i2cdetect -y 1                       # expect 53
ls /sys/bus/w1/devices/              # expect 28-xxxxxxxxxxxx
uv pip install --python .venv/bin/python -e ".[pi]"
SF_SENSOR_MODE=hardware SF_DEVICE_ID=pi-m1 SF_MACHINE_ID=M1 SF_MQTT_HOST=<broker> \
  .venv/bin/smartfactory edge run
```

**Mounting:** stud-mount or epoxy the accelerometer on the bearing housing, with the
measurement axis radial to the shaft (default axis `z`). Magnets and double-sided tape
attenuate high frequencies. Put the DS18B20 against the housing with thermal paste
and insulate it from ambient air.

**Sample rate caveat:** the driver reads the ADXL345 one sample at a time over I2C. In
Python that realistically sustains about 800–1600 Hz, not the 3200 Hz output data rate.
For full bandwidth use the ADXL345 FIFO (stream mode) or SPI. Features are always
computed with the configured `sample_rate_hz`, which is carried in every message. Run the
agent under systemd with `Restart=always`. SIGTERM triggers a graceful shutdown, but on
hardware the agent only notices it after the current window's sampling finishes, so set
`TimeoutStopSec=` above the window length. Buffered messages are already persisted, so
nothing is lost if systemd kills it first.

---

## Testing

```bash
.venv/bin/python -m pytest           # 110 tests, ~10 s, no broker or Azure needed
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The tests cover:

* feature maths against closed-form values and scipy
* simulator determinism and streaming vs. random access
* schema validation
* Isolation Forest train, score, calibrate and save/load
* k-of-n smoothing, vectorised and streaming
* lead-time and false-alarm accounting
* the SQLite buffer: FIFO order, bounded size, persistence across restart, `seq` continuity
* store-and-forward through an outage, reconnect and in-order flush, plus back-off timing
* `PahoTransport` against a fake paho client: PUBACK handling, failures, re-subscribe on reconnect
* the bridge: offline sink, dead-letter, de-duplication, and the Azure sink with a fake client and fallback
* the streaming consumer
* ROI maths checked by hand
* hardware drivers with a fake I2C bus and a temporary sysfs tree
* the in-process end-to-end demo and the CLI

## Known limitations

* **Simulated data only.** Detection metrics come from a synthetic single-fault-mode
  bearing model. Real deployments have more failure modes, sensor faults, process
  changes and maintenance interventions. Expect lower detection rates and more false alarms.
* **Not tested against a real broker or a real IoT Hub here.** Mosquitto was not
  installed in the development environment, so the paho path is covered by fake-client
  tests and the Docker stack was not run. The Azure sink is tested with a fake
  `IoTHubDeviceClient`. The Azure Function stub was not deployed.
* `azure-iot-device` 2.15 is a release candidate, which is needed for paho-mqtt 2 compatibility.
* Streaming k-of-n state lives in process memory. Scaling the Function out needs shared
  state (Durable Entities or Redis) or Stream Analytics windowing.
* Alerts can toggle on and off early in degradation (hysteresis is not implemented). The
  evaluation counts only the first sustained alert after onset.
* No model drift handling or retraining after maintenance. A detector must be retrained
  after a bearing replacement.
* The local Mosquitto config allows anonymous access. Plant deployments need TLS, passwords and ACLs.
