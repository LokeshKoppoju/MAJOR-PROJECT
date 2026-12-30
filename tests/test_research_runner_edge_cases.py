"""Edge cases for the isolated research CLI and summary exporter."""
import json
import subprocess
import sys
from pathlib import Path

from research.run import summarise

ROOT = Path(__file__).resolve().parents[1]


def _record(architecture="adaptive", scenario="X01"):
    return {
        "architecture": architecture, "scenario": scenario, "run": 1,
        "success": True, "recoverable_fault": True, "latency_s": 0.02,
        "details": {"availability_checks": 1, "availability_correct": 1},
        "quality": 1.0, "requirement_satisfaction": 1.0,
        "python_heap_peak_bytes": 100, "tool_calls": 1, "agent_calls": 1,
        "model_calls": 0, "input_tokens": 0, "output_tokens": 0,
        "retries": 0, "replans": 0, "safety_violations": 0,
        "booking_conflicts": 0,
    }


def test_summary_handles_only_extra_scenarios_without_division_by_zero():
    result = summarise([_record()], 7)
    row = result["architectures"]["adaptive"]
    assert row["runs"] == 0
    assert row["success_rate"] is None
    assert row["extra_scenario_runs"] == 1
    assert row["extra_scenario_success_rate"] == 1.0


def test_x01_only_cli_run_exports_a_valid_summary(tmp_path):
    subprocess.run([
        sys.executable, "-m", "research.run", "--repeats", "1",
        "--scenarios", "X01", "--out", str(tmp_path), "--seed", "7",
    ], cwd=ROOT, check=True, timeout=60, capture_output=True, text=True)
    records = [json.loads(line) for line in (tmp_path / "records.jsonl").read_text().splitlines()]
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert records
    assert all(row["scenario"] == "X01" for row in records)
    assert all(row["extra_scenario_runs"] == 1 for row in summary["architectures"].values())


def test_cli_rejects_unknown_scenario_without_creating_partial_output(tmp_path):
    result = subprocess.run([
        sys.executable, "-m", "research.run", "--scenarios", "S999",
        "--out", str(tmp_path),
    ], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 2
    assert "unknown scenario" in result.stderr
    assert not (tmp_path / "records.jsonl").exists()
