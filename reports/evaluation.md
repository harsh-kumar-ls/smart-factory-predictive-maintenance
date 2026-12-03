# Detection evaluation (SIMULATED data)

> All numbers come from the seeded bearing run-to-failure simulator in this
> repository, not from the physical IIT Jodhpur pilot. They show how the pipeline
> behaves on synthetic data and depend on the simulator's assumptions.

- Runs: 100 (2 machines x 50 seeds), training on the first 7 healthy days of each run
- Alert rule: Isolation Forest score > calibrated threshold (q=0.99) in >= 4 of the last 6 windows (10-minute windows)
- Healthy machine-days evaluated for false alarms: 744.6

## Headline (Isolation Forest + k-of-n smoothing)

| Metric | Value |
|---|---|
| Detection rate | 100.0% (100/100) |
| Missed detections | 0 |
| Lead time before failure, median | 67.3 h |
| Lead time, mean | 68.2 h |
| Lead time, p10 - p90 | 45.6 - 89.3 h |
| False alarms per machine-day | 0.0013 (1 total) |

## Comparison on the same runs

| Detector | Detection rate | Median lead (h) | False alarms / machine-day |
|---|---|---|---|
| Isolation Forest, 4-of-6 | 100.0% | 67.3 | 0.0013 |
| Isolation Forest, no smoothing | 100.0% | 125.8 | 0.8152 |
| RMS > mean+3σ, 4-of-6 | 100.0% | 34.6 | 0.0000 |

Without smoothing, 'detections' and lead times are inflated: random single-window
flags that happen to land after fault onset count as detections. Its false-alarm
rate is the number to look at. The RMS limit has no false alarms here but warns
later, because RMS only rises once the defect is well developed.

## Per machine

| Machine | Runs | Detection rate | Median lead (h) | False alarms / machine-day |
|---|---|---|---|---|
| M1 | 50 | 100.0% | 73.0 | 0.0027 |
| M2 | 50 | 100.0% | 62.7 | 0.0000 |

Degradation index at first sustained alert (0 = onset, 1 = failure): median 0.15, p90 0.22.
