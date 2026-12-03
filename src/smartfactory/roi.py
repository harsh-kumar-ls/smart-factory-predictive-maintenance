"""Parametrised business-case (ROI) model for scaling the pilot to a plant.

Annual benefit::

    failures            = n_machines * unplanned_failures_per_machine_year
    prevented           = failures * detection_rate * detectable_fraction * actionable_fraction
    avoided_downtime    = prevented * (unplanned_h - planned_h) * downtime_cost_per_hour
    avoided_repair      = prevented * (unplanned_repair_cost - planned_repair_cost)
    false_alarm_cost    = FA/machine-day * n_machines * 365 * cost_per_false_alarm
    net_annual          = avoided_downtime + avoided_repair - false_alarm_cost - opex

Payback (months) = capex / (net_annual / 12), undefined if ``net_annual <= 0``.
NPV = -capex + sum_{y=1..H} net_annual / (1 + r)^y.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CapexPerMachine(_Model):
    raspberry_pi_kit: float = Field(ge=0)
    accelerometer: float = Field(ge=0)
    temperature_sensor: float = Field(ge=0)
    enclosure_cabling: float = Field(ge=0)
    installation_labour: float = Field(ge=0)

    @property
    def total(self) -> float:
        return sum(self.model_dump().values())


class CapexOneOff(_Model):
    network_gateway: float = Field(ge=0)
    integration_engineering: float = Field(ge=0)

    @property
    def total(self) -> float:
        return sum(self.model_dump().values())


class OpexAnnual(_Model):
    iot_hub_units: int = Field(ge=1)
    iot_hub_unit_monthly: float = Field(ge=0)
    other_cloud_monthly: float = Field(ge=0)
    support_and_maintenance: float = Field(ge=0)

    @property
    def total(self) -> float:
        return (
            12 * (self.iot_hub_units * self.iot_hub_unit_monthly + self.other_cloud_monthly)
            + self.support_and_maintenance
        )


class Failures(_Model):
    unplanned_failures_per_machine_year: float = Field(ge=0)
    detectable_fraction: float = Field(ge=0, le=1)
    actionable_fraction: float = Field(ge=0, le=1)
    unplanned_downtime_hours: float = Field(ge=0)
    planned_repair_downtime_hours: float = Field(ge=0)
    downtime_cost_per_hour: float = Field(ge=0)
    unplanned_repair_cost: float = Field(ge=0)
    planned_repair_cost: float = Field(ge=0)


class Detection(_Model):
    detection_rate: float = Field(ge=0, le=1)
    false_alarms_per_machine_day: float = Field(ge=0)
    cost_per_false_alarm: float = Field(ge=0)


class RoiAssumptions(_Model):
    currency: str = "USD"
    n_machines: int = Field(ge=1)
    horizon_years: int = Field(ge=1, le=30)
    discount_rate: float = Field(ge=0, lt=1)
    capex_per_machine: CapexPerMachine
    capex_one_off: CapexOneOff
    opex_annual: OpexAnnual
    failures: Failures
    detection: Detection

    @classmethod
    def from_toml(cls, path: str | Path) -> RoiAssumptions:
        with Path(path).open("rb") as fh:
            return cls.model_validate(tomllib.load(fh))

    def with_evaluation(self, summary_path: str | Path) -> RoiAssumptions:
        """Replace detection inputs with measured (simulated) evaluation results."""
        summary = json.loads(Path(summary_path).read_text())
        main = summary["iforest_k_of_n"]
        return self.updated(
            "detection",
            detection_rate=float(main["detection_rate"]),
            false_alarms_per_machine_day=float(main["false_alarms_per_machine_day"]),
        )

    def updated(self, section: str, **values: Any) -> RoiAssumptions:
        """Return a validated copy with ``values`` replaced inside ``section``."""
        data = self.model_dump()
        data[section].update(values)
        return RoiAssumptions.model_validate(data)


class RoiResult(_Model):
    capex: float
    opex_annual: float
    failures_per_year: float
    prevented_failures_per_year: float
    avoided_downtime_cost: float
    avoided_repair_cost: float
    false_alarm_cost: float
    gross_annual_benefit: float
    net_annual_savings: float
    payback_months: float | None
    npv: float
    roi_over_horizon: float | None


def compute_roi(a: RoiAssumptions) -> RoiResult:
    f, d = a.failures, a.detection
    capex = a.n_machines * a.capex_per_machine.total + a.capex_one_off.total
    opex = a.opex_annual.total
    failures = a.n_machines * f.unplanned_failures_per_machine_year
    prevented = failures * d.detection_rate * f.detectable_fraction * f.actionable_fraction
    avoided_downtime = (
        prevented
        * max(0.0, f.unplanned_downtime_hours - f.planned_repair_downtime_hours)
        * f.downtime_cost_per_hour
    )
    avoided_repair = prevented * (f.unplanned_repair_cost - f.planned_repair_cost)
    fa_cost = d.false_alarms_per_machine_day * a.n_machines * 365 * d.cost_per_false_alarm
    gross = avoided_downtime + avoided_repair
    net = gross - fa_cost - opex
    payback = capex / (net / 12) if net > 0 else None
    npv = -capex + sum(net / (1 + a.discount_rate) ** y for y in range(1, a.horizon_years + 1))
    roi = (net * a.horizon_years - capex) / capex if capex > 0 else None
    return RoiResult(
        capex=capex,
        opex_annual=opex,
        failures_per_year=failures,
        prevented_failures_per_year=prevented,
        avoided_downtime_cost=avoided_downtime,
        avoided_repair_cost=avoided_repair,
        false_alarm_cost=fa_cost,
        gross_annual_benefit=gross,
        net_annual_savings=net,
        payback_months=payback,
        npv=npv,
        roi_over_horizon=roi,
    )


def sensitivity(
    a: RoiAssumptions,
    downtime_costs: tuple[float, ...] = (100, 250, 500, 1000),
    failure_rates: tuple[float, ...] = (0.1, 0.25, 0.5, 1.0),
) -> list[list[Any]]:
    """Payback months for downtime cost/hour (rows) x failures/machine-year (columns)."""
    table = []
    for cost in downtime_costs:
        row: list[Any] = [cost]
        for rate in failure_rates:
            scen = a.updated(
                "failures", downtime_cost_per_hour=cost, unplanned_failures_per_machine_year=rate
            )
            row.append(compute_roi(scen).payback_months)
        table.append(row)
    return table


def _money(v: float, cur: str) -> str:
    return f"{cur} {v:,.0f}"


def render_markdown(a: RoiAssumptions, r: RoiResult, source: str) -> str:
    cur = a.currency
    pb = "never (net savings <= 0)" if r.payback_months is None else f"{r.payback_months:.1f}"
    lines = [
        f"# Business case: predictive maintenance on a {a.n_machines}-machine plant",
        "",
        "> This is a **model**, not a measured result. Every input below is an assumption",
        "> from `config/roi_assumptions.toml`; detection inputs come from "
        f"{source}. Change the assumptions and the conclusion can change.",
        "",
        "## Result",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Up-front cost (capex) | {_money(r.capex, cur)} |",
        f"| Running cost per year (opex) | {_money(r.opex_annual, cur)} |",
        f"| Unplanned failures per year (plant) | {r.failures_per_year:.1f} |",
        f"| Failures converted to planned repairs per year | {r.prevented_failures_per_year:.1f} |",
        f"| Avoided downtime cost per year | {_money(r.avoided_downtime_cost, cur)} |",
        f"| Avoided repair cost per year | {_money(r.avoided_repair_cost, cur)} |",
        f"| False-alarm inspection cost per year | {_money(r.false_alarm_cost, cur)} |",
        f"| **Net annual savings** | **{_money(r.net_annual_savings, cur)}** |",
        f"| **Payback (months)** | **{pb}** |",
        f"| NPV ({a.horizon_years} y @ {a.discount_rate:.0%}) | {_money(r.npv, cur)} |",
        "",
        "## Key assumptions",
        "",
        "| Assumption | Value |",
        "|---|---|",
        f"| Hardware + install per machine | {_money(a.capex_per_machine.total, cur)} |",
        f"| One-off gateway + integration | {_money(a.capex_one_off.total, cur)} |",
        f"| Azure IoT Hub | {a.opex_annual.iot_hub_units} x S1 at "
        f"{_money(a.opex_annual.iot_hub_unit_monthly, cur)}/month |",
        f"| Unplanned failures / machine-year | {a.failures.unplanned_failures_per_machine_year} |",
        f"| Detection rate | {a.detection.detection_rate:.1%} |",
        f"| Failures with a detectable precursor | {a.failures.detectable_fraction:.0%} |",
        f"| Detected faults acted on in time | {a.failures.actionable_fraction:.0%} |",
        f"| Downtime: unplanned vs planned (h) | {a.failures.unplanned_downtime_hours:g} vs "
        f"{a.failures.planned_repair_downtime_hours:g} |",
        f"| Downtime cost / hour | {_money(a.failures.downtime_cost_per_hour, cur)} |",
        f"| False alarms / machine-day | {a.detection.false_alarms_per_machine_day:.4f} |",
        "",
        "## Sensitivity: payback months",
        "",
        "Rows: downtime cost per hour. Columns: unplanned failures per machine-year.",
        "",
    ]
    rates = (0.1, 0.25, 0.5, 1.0)
    lines.append("| Downtime cost/h | " + " | ".join(f"{x:g}/yr" for x in rates) + " |")
    lines.append("|---" * (len(rates) + 1) + "|")
    for row in sensitivity(a, failure_rates=rates):
        cells = ["never" if v is None else f"{v:.1f}" for v in row[1:]]
        lines.append(f"| {_money(row[0], cur)} | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)
