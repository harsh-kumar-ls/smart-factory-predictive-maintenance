from pathlib import Path

import pytest

from smartfactory.roi import RoiAssumptions, compute_roi, render_markdown, sensitivity

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "roi_assumptions.toml"


def assumptions(**detection):
    base = RoiAssumptions.model_validate(
        {
            "currency": "USD",
            "n_machines": 10,
            "horizon_years": 3,
            "discount_rate": 0.1,
            "capex_per_machine": {
                "raspberry_pi_kit": 100,
                "accelerometer": 50,
                "temperature_sensor": 10,
                "enclosure_cabling": 40,
                "installation_labour": 100,
            },
            "capex_one_off": {"network_gateway": 1000, "integration_engineering": 2000},
            "opex_annual": {
                "iot_hub_units": 1,
                "iot_hub_unit_monthly": 25,
                "other_cloud_monthly": 25,
                "support_and_maintenance": 400,
            },
            "failures": {
                "unplanned_failures_per_machine_year": 1.0,
                "detectable_fraction": 0.5,
                "actionable_fraction": 1.0,
                "unplanned_downtime_hours": 10,
                "planned_repair_downtime_hours": 2,
                "downtime_cost_per_hour": 100,
                "unplanned_repair_cost": 2000,
                "planned_repair_cost": 1000,
            },
            "detection": {
                "detection_rate": 0.8,
                "false_alarms_per_machine_day": 0.0,
                "cost_per_false_alarm": 100,
            },
        }
    )
    if detection:
        base = base.updated("detection", **detection)
    return base


def test_hand_computed_case():
    r = compute_roi(assumptions())
    assert r.capex == 10 * 300 + 3000  # 6000
    assert r.opex_annual == 12 * 50 + 400  # 1000
    assert r.failures_per_year == 10
    assert r.prevented_failures_per_year == pytest.approx(4.0)  # 10 * 0.8 * 0.5 * 1.0
    assert r.avoided_downtime_cost == pytest.approx(4 * 8 * 100)  # 3200
    assert r.avoided_repair_cost == pytest.approx(4 * 1000)  # 4000
    assert r.net_annual_savings == pytest.approx(7200 - 1000)  # 6200
    assert r.payback_months == pytest.approx(6000 / (6200 / 12))
    npv = -6000 + sum(6200 / 1.1**y for y in (1, 2, 3))
    assert r.npv == pytest.approx(npv)
    assert r.roi_over_horizon == pytest.approx((6200 * 3 - 6000) / 6000)


def test_false_alarms_cost_money_and_can_kill_payback():
    r = compute_roi(assumptions(false_alarms_per_machine_day=0.01))
    assert r.false_alarm_cost == pytest.approx(0.01 * 10 * 365 * 100)
    bad = compute_roi(assumptions(detection_rate=0.0))
    assert bad.net_annual_savings < 0
    assert bad.payback_months is None
    assert bad.npv < -bad.capex


def test_more_detection_means_faster_payback():
    lo = compute_roi(assumptions(detection_rate=0.5)).payback_months
    hi = compute_roi(assumptions(detection_rate=1.0)).payback_months
    assert hi < lo


def test_default_config_loads_and_report_renders(tmp_path):
    a = RoiAssumptions.from_toml(CONFIG)
    assert a.n_machines == 50
    r = compute_roi(a)
    md = render_markdown(a, r, "test")
    assert "Payback" in md and "assumption" in md.lower()
    grid = sensitivity(a)
    assert len(grid) == 4 and len(grid[0]) == 5


def test_with_evaluation_overrides_detection(tmp_path):
    p = tmp_path / "summary.json"
    p.write_text(
        '{"iforest_k_of_n": {"detection_rate": 0.75, "false_alarms_per_machine_day": 0.02}}'
    )
    a = assumptions().with_evaluation(p)
    assert a.detection.detection_rate == 0.75
    assert a.detection.false_alarms_per_machine_day == 0.02
    assert a.detection.cost_per_false_alarm == 100


def test_validation():
    with pytest.raises(ValueError):
        assumptions(detection_rate=1.5)
