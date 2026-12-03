"""In-process end-to-end: simulated edge -> in-memory MQTT (with outage) -> bridge ->
offline JSONL sink -> training -> streaming detector."""

import json

from smartfactory.cli import main
from smartfactory.demo import run_demo


def test_demo_pipeline_is_lossless_and_detects(tmp_path):
    summary = run_demo(
        out_dir=tmp_path,
        n_machines=2,
        seed=11,
        healthy_days=8.5,
        degradation_days=4.0,
        outage_days=(2.0, 2.5),
    )
    assert summary["lossless"]
    assert summary["max_edge_backlog"] > 50  # outage was buffered on the edge
    assert summary["bridge"]["invalid"] == 0
    assert all(e["connect_failures"] > 0 and e["pending"] == 0 for e in summary["edge"])
    for machine in ("M1", "M2"):
        info = summary["machines"][machine]
        assert info["first_detection"] is not None
        assert 0 < info["lead_time_h"] <= 4 * 24
    assert (tmp_path / "models" / "M1.joblib").exists()


def test_cli_simulate_train_detect_roi(tmp_path, capsys):
    csv = tmp_path / "m1.csv"
    assert (
        main(
            [
                "simulate",
                "--seed",
                "3",
                "--healthy-days",
                "8",
                "--degradation-days",
                "3",
                "--out",
                str(csv),
            ]
        )
        == 0
    )
    assert main(["train", "--features", str(csv), "--model-dir", str(tmp_path / "models")]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "detect",
                "--features",
                str(csv),
                "--model",
                str(tmp_path / "models" / "M1.joblib"),
                "--out",
                str(tmp_path / "scores.csv"),
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["lead_time_h"] is not None and out["lead_time_h"] > 0
    assert (tmp_path / "scores.csv").exists()

    assert (
        main(
            [
                "roi",
                "--evaluation",
                str(tmp_path / "missing.json"),
                "--out",
                str(tmp_path / "roi.md"),
            ]
        )
        == 0
    )
    assert "Payback" in (tmp_path / "roi.md").read_text()
    assert (tmp_path / "roi.json").exists()


def test_cli_train_from_bridge_jsonl(tmp_path):
    run_demo(out_dir=tmp_path / "demo", healthy_days=8.0, degradation_days=2.0, outage_days=None)
    assert (
        main(
            [
                "train",
                "--features",
                str(tmp_path / "demo" / "telemetry.jsonl"),
                "--model-dir",
                str(tmp_path / "models"),
            ]
        )
        == 0
    )
    assert sorted(p.name for p in (tmp_path / "models").iterdir()) == ["M1.joblib", "M2.joblib"]
