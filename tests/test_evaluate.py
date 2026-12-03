import json

from smartfactory.simulation import EvaluationConfig, evaluate, evaluate_single_run

FAST = {"healthy_days": 9.0, "degradation_days": 4.0, "window_interval_s": 1800.0}


def test_single_run_metrics_are_consistent():
    row = evaluate_single_run(0, 5, EvaluationConfig(sim_overrides=FAST))
    assert row["machine_id"] == "M1"
    assert row["healthy_days_evaluated"] == 2.0
    if row["detected"]:
        assert 0 < row["lead_time_h"] <= 4 * 24
        assert 0 <= row["degradation_at_detection"] <= 1
    assert row["raw_false_alarms"] >= row["false_alarms"]


def test_evaluate_writes_reports(tmp_path):
    cfg = EvaluationConfig(n_seeds=2, n_machines=2, sim_overrides=FAST)
    summary = evaluate(cfg, out_dir=tmp_path, jobs=1)
    main = summary["iforest_k_of_n"]
    assert main["runs"] == 4
    assert main["detected"] + main["missed"] == 4
    assert set(summary["per_machine"]) == {"M1", "M2"}
    assert summary["config"]["data"] == "simulated"
    saved = json.loads((tmp_path / "evaluation_summary.json").read_text())
    assert saved["iforest_k_of_n"]["runs"] == 4
    md = (tmp_path / "evaluation.md").read_text()
    assert "SIMULATED" in md
    assert len((tmp_path / "evaluation_runs.csv").read_text().splitlines()) == 5


def test_evaluate_is_deterministic():
    cfg = EvaluationConfig(n_seeds=1, n_machines=1, sim_overrides=FAST)
    a = evaluate(cfg, out_dir=None, jobs=1)
    b = evaluate(cfg, out_dir=None, jobs=1)
    assert a["iforest_k_of_n"] == b["iforest_k_of_n"]
