from __future__ import annotations

import inspect
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _run_cli(args: list[str], timeout: int = 1800) -> tuple[object, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "app.interface.cli", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.returncode == 0, f"CLI failed: {proc.stderr[-3000:]}"
    return json.loads(proc.stdout), proc.stderr


def test_cli_pics_manifest_and_search_json():
    manifest, _ = _run_cli(["pics", "manifest", "--json"])
    assert manifest["unique_curves"] >= 1000
    rows, _ = _run_cli(["pics", "search", "--mz", "56", "--energy", "11.5", "--json"])
    assert isinstance(rows, list) and rows
    assert all("curve_id" in r and "reference" in r for r in rows)


def test_cli_pipeline_demo_end_to_end():
    run_id = f"e2e_demo_{uuid.uuid4().hex[:8]}"
    payload, _ = _run_cli(
        ["pipeline", "run", "--case", "examples/exp_case_demo.yaml", "--run-id", run_id, "--json"]
    )
    assert payload["ok"] is True
    assert payload["run_id"] == run_id
    run_dir = ROOT / "workspace" / "runs" / run_id
    for name in (
        "sim_curves.parquet",
        "exp_quant.parquet",
        "compare_plot.json",
        "compare_metrics.json",
        "compare_report.html",
        "compare_aligned.parquet",
    ):
        assert (run_dir / name).exists(), name
        assert (run_dir / f"{name}.artifact.json").exists(), f"{name} sidecar"
    report = (run_dir / "compare_report.html").read_text(encoding="utf-8")
    assert "PICS cross-section provenance" in report
    assert "SYNTHETIC DEMO DATA" in report
    assert "Warnings" in report or "warnings" in report
    assert payload["compare"]["ranking"] == ["respecth_methane_konnov_2017"]
    assert (run_dir / "compare_plot.json").stat().st_size < 200 * 1024


def test_cli_pipeline_pics_lumped():
    run_id = f"e2e_pics_{uuid.uuid4().hex[:8]}"
    payload, _ = _run_cli(
        [
            "pipeline",
            "run",
            "--case",
            "examples/exp_case_demo_pics.yaml",
            "--run-id",
            run_id,
            "--json",
        ]
    )
    assert payload["ok"] is True
    run_dir = ROOT / "workspace" / "runs" / run_id
    report = (run_dir / "compare_report.html").read_text(encoding="utf-8")
    assert "SYNTHETIC DEMO DATA" in report
    assert "PICS cross-section provenance" in report
    for curve in ("PICS_0097_104c7c6a_01", "PICS_0098_2a25a905_01", "PICS_0100_1714bcd9_01"):
        assert curve in report

    metrics = json.loads((run_dir / "compare_metrics.json").read_text())["metrics"]
    assert metrics["ranking"] == ["galway_butane_2010"]
    per_species = metrics["per_mechanism"]["galway_butane_2010"]["per_species"]
    assert len(per_species) == 1
    item = next(iter(per_species.values()))
    assert item["mapping_type"] == "lumped_sum"
    assert len(item["pics_curve_id"]) == 3
    # Round-trip gates: the 4 simulation states are inverted with the very PICS
    # curves used to synthesise the signals, so agreement must be exact.
    assert metrics["overall"]["log_rmse"] is not None
    assert metrics["overall"]["log_rmse"] < 1e-6
    assert metrics["overall"]["r2"] is not None
    assert metrics["overall"]["r2"] > 0.9999
    sim = pd.read_parquet(run_dir / "sim_curves.parquet")
    assert len(sim) == 4
    assert not sim.duplicated(["source_id", "species_id", "x_name", "x_value"]).any()


def test_cli_pipeline_real_butane_and_compare_from_disk():
    run_id = f"e2e_butane_{uuid.uuid4().hex[:8]}"
    payload, _ = _run_cli(
        [
            "pipeline",
            "run",
            "--case",
            "examples/exp_case_butane_real.yaml",
            "--run-id",
            run_id,
            "--json",
        ]
    )
    assert payload["ok"] is True
    run_dir = ROOT / "workspace" / "runs" / run_id
    report = (run_dir / "compare_report.html").read_text(encoding="utf-8")
    assert "REAL EXPERIMENT — relative ion signal" in report
    assert "trend metrics" in report
    assert "SYNTHETIC DEMO DATA" not in report

    metrics = json.loads((run_dir / "compare_metrics.json").read_text())["metrics"]
    assert metrics["quantity"] == "relative_ion_signal"
    assert metrics["normalization"] == "per_source_species_max"
    assert metrics["detection_floor"] == 0.01
    assert metrics["ranking"] == ["galway_butane_2010"]
    assert metrics["n_species"] >= 10

    # Reload from disk via the sidecars and re-run compare from the CLI.
    sim_ref = str(run_dir / "sim_curves.parquet.artifact.json")
    exp_ref = str(run_dir / "exp_quant.parquet.artifact.json")
    compare_payload, _ = _run_cli(
        [
            "compare",
            "--sim-ref",
            sim_ref,
            "--exp-ref",
            exp_ref,
            "--run-id",
            f"{run_id}_reload",
            "--json",
        ]
    )
    reloaded = compare_payload["metrics"]
    assert reloaded["quantity"] == "relative_ion_signal"
    assert reloaded["ranking"] == metrics["ranking"]
    reload_dir = ROOT / "workspace" / "runs" / f"{run_id}_reload"
    reload_report = (reload_dir / "compare_report.html").read_text(encoding="utf-8")
    assert "REAL EXPERIMENT — relative ion signal" in reload_report


def test_real_butane_case_is_labelled_real():
    case = yaml.safe_load((ROOT / "examples" / "exp_case_butane_real.yaml").read_text(encoding="utf-8"))
    assert case["experiment"]["quantity"] == "relative_ion_signal"
    assert len(case["temperature_K"]) == 11
    assert len(case["targets"]) == 14
    first_line = (ROOT / "examples" / "exp_data_butane_real.csv").read_text(
        encoding="utf-8"
    ).splitlines()[0]
    assert "REAL EXPERIMENT DATA" in first_line
    assert "relative VUV TOF-MS ion signal" in first_line


def test_mcp_manifest_matches_handler_signatures():
    from app.interface import mcp_stub

    manifest = mcp_stub.tool_manifest()
    assert set(manifest) == {"pics_search", "design_select", "design_sim", "quant_run", "compare"}
    for name, entry in manifest.items():
        schema = entry["input_schema"]
        assert schema.get("properties"), name
        handler = getattr(mcp_stub, name)
        handler_params = set(inspect.signature(handler).parameters)
        assert set(schema["properties"]) == handler_params, name

def test_cli_design_sim_no_wait_is_rejected():
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.interface.cli",
            "design",
            "sim",
            "--case",
            "examples/exp_case_demo.yaml",
            "--mechs",
            "respecth_methane_ffcm_i_2016",
            "--no-wait",
            "--json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "no-wait" in payload["error"]
