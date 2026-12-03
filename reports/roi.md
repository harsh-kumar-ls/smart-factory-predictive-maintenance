# Business case: predictive maintenance on a 50-machine plant

> This is a **model**, not a measured result. Every input below is an assumption
> from `config/roi_assumptions.toml`; detection inputs come from the simulated evaluation (`reports/evaluation_summary.json`). Change the assumptions and the conclusion can change.

## Result

| Metric | Value |
|---|---|
| Up-front cost (capex) | USD 33,150 |
| Running cost per year (opex) | USD 5,020 |
| Unplanned failures per year (plant) | 25.0 |
| Failures converted to planned repairs per year | 12.0 |
| Avoided downtime cost per year | USD 72,000 |
| Avoided repair cost per year | USD 21,600 |
| False-alarm inspection cost per year | USD 2,941 |
| **Net annual savings** | **USD 85,639** |
| **Payback (months)** | **4.6** |
| NPV (5 y @ 10%) | USD 291,489 |

## Key assumptions

| Assumption | Value |
|---|---|
| Hardware + install per machine | USD 333 |
| One-off gateway + integration | USD 16,500 |
| Azure IoT Hub | 1 x S1 at USD 25/month |
| Unplanned failures / machine-year | 0.5 |
| Detection rate | 100.0% |
| Failures with a detectable precursor | 60% |
| Detected faults acted on in time | 80% |
| Downtime: unplanned vs planned (h) | 16 vs 4 |
| Downtime cost / hour | USD 500 |
| False alarms / machine-day | 0.0013 |

## Sensitivity: payback months

Rows: downtime cost per hour. Columns: unplanned failures per machine-year.

| Downtime cost/h | 0.1/yr | 0.25/yr | 0.5/yr | 1/yr |
|---|---|---|---|---|
| USD 100 | never | 39.6 | 14.2 | 6.2 |
| USD 250 | 111.8 | 19.1 | 8.0 | 3.7 |
| USD 500 | 37.0 | 10.2 | 4.6 | 2.2 |
| USD 1,000 | 15.8 | 5.3 | 2.5 | 1.2 |
