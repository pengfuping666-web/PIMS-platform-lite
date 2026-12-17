from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml
from pydantic import ValidationError

import app.tools.kinetics_tool as kinetics
from app.config import AppSettings
from app.data.mech_store import MechStore
from app.data.storage import RunStorage
from app.schemas import (
    ArtifactRef,
    CompareRequest,
    ExpCaseSpec,
    ExperimentCsvImportSpec,
    LumpedGroupSpec,
    PicsCurveSelection,
    QuantFromSignalsRequest,
    ReactorSpec,
    validate_curve_frame,
)
from app.services import ServiceContainer
from app.services.compare_service import CompareService
from app.services.quant_service import QuantService
from app.tools.kinetics_tool import (
    _new_gas,
    _run_jsr,
    _run_pfr_1d,
    _run_zero_d,
    simulate_mechanism,
)

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "mech_hub"
ANCHOR = ROOT / "scripts" / "species_canonical_anchor.json"
DEMO = ROOT / "examples" / "exp_case_demo.yaml"
SMALL_MECH = "respecth_methane_ffcm_i_2016"
SECOND_MECH = "respecth_methane_gri3_0_1999"


def _settings(tmp_path: Path, pics_db: Path | None = None) -> AppSettings:
    return AppSettings(
        mech_hub_dir=HUB,
        pics_db_path=pics_db or (ROOT / "local_db" / "pics.sqlite"),
        workspace_dir=tmp_path / "workspace",
        species_anchor_path=ANCHOR,
        app_host="127.0.0.1",
        app_port=0,
        max_workers=2,
    )


def _demo_case() -> ExpCaseSpec:
    return ExpCaseSpec.model_validate(yaml.safe_load(DEMO.read_text(encoding="utf-8")))


def _targets_for(store: MechStore, mech_id: str, names: list[tuple[str, str]]) -> list[dict]:
    smap = store.load_species_map(mech_id)
    c2i = smap["canonical_to_internal"]
    out = []
    for name, cid in names:
        if c2i.get(cid):
            out.append(
                {
                    "species_id": f"canonical:{cid}",
                    "species_label": name,
                    "mech_names": list(c2i[cid]),
                    "mapping_type": "exact",
                }
            )
    return out


def test_reactor_spec_thermal_and_output_contract():
    with pytest.raises(ValidationError):
        ReactorSpec(type="PFR_1D", residence_time_s=1.0)
    with pytest.raises(ValidationError):
        ReactorSpec(type="PFR_0D_approx")
    spec = ReactorSpec(type="PFR_1D", mass_flow_kg_s=1e-4, area_m2=1e-4, length_m=0.1)
    assert spec.isothermal is True
    assert spec.output_mode == "outlet"
    assert ReactorSpec(type="Batch", residence_time_s=1.0, isothermal=False).isothermal is False
    with pytest.raises(ValidationError):
        ReactorSpec(type="Batch", residence_time_s=1.0, output_mode="axial")


def _small_targets(store: MechStore) -> list[dict]:
    return _targets_for(
        store,
        SMALL_MECH,
        [
            ("CH4", "VNWKTOKETHGBQD-UHFFFAOYSA-N"),
            ("CO2", "CURLTUGMZLYLDI-UHFFFAOYSA-N"),
        ],
    )


def _base_case() -> dict:
    return {
        "mech_id": SMALL_MECH,
        "reactants": [
            {"name": "CH4", "mole_fraction": 0.05},
            {"name": "O2", "mole_fraction": 0.10},
            {"name": "N2", "mole_fraction": 0.85},
        ],
        "temperature_K": [1000.0],
        "pressure_atm": 1.0,
    }


def test_isothermal_switch_shared_by_four_reactors():
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    composition = {"CH4": 0.05, "O2": 0.10, "N2": 0.85}

    def _zero_d(energy: str) -> float:
        gas = _new_gas(mech_yaml, 1000.0, 1.0, composition)
        snapshots = _run_zero_d(gas, 0.2, energy=energy, time_series=False, sample_points=2)
        return snapshots[-1][1]

    assert _zero_d("off") == pytest.approx(1000.0, abs=1e-6)
    assert _zero_d("on") > 1000.0

    def _pfr(energy: str) -> float:
        gas = _new_gas(mech_yaml, 1000.0, 1.0, composition)
        snapshots = _run_pfr_1d(
            gas, mass_flow_kg_s=1e-4, area_m2=1e-4, length_m=0.05, sample_points=3, energy=energy
        )
        return snapshots[-1][1]

    assert _pfr("off") == pytest.approx(1000.0, abs=1e-6)
    assert _pfr("on") > 1000.0

    def _jsr(energy: str) -> float:
        gas = _new_gas(mech_yaml, 1000.0, 1.0, composition)
        (temperature, _, _), _warnings = _run_jsr(
            gas,
            tau=0.2,
            mech_yaml=mech_yaml,
            temperature=1000.0,
            pressure_atm=1.0,
            composition=composition,
            energy=energy,
        )
        return temperature

    assert _jsr("off") == pytest.approx(1000.0, abs=1e-3)
    assert _jsr("on") > 1000.0

    targets = _small_targets(store)
    for reactor in (
        {"type": "PFR_0D_approx", "residence_time_s": 0.2, "isothermal": True},
        {"type": "Batch", "residence_time_s": 0.2, "isothermal": True},
    ):
        case = _base_case()
        case["reactor"] = reactor
        df = simulate_mechanism(mech_yaml, case, targets)
        assert df.attrs["isothermal"] is True


def test_time_series_output_mode():
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    case = _base_case()
    case["reactor"] = {
        "type": "PFR_0D_approx",
        "residence_time_s": 0.2,
        "isothermal": True,
        "output_mode": "time_series",
    }
    df = simulate_mechanism(mech_yaml, case, _small_targets(store), sample_points=5)
    assert set(df["x_name"]) == {"time_s"}
    assert df["x_value"].min() == 0.0
    assert df["x_value"].max() == pytest.approx(0.2)
    assert len(df) == 5 * 2


def test_jsr_steady_state_failure_rebuilds_clean_network(monkeypatch):
    def _fail(_network):
        raise RuntimeError("synthetic steady-state failure")

    monkeypatch.setattr(kinetics, "_advance_to_steady_state", _fail)
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    case = _base_case()
    case["reactor"] = {"type": "JSR", "residence_time_s": 0.1, "isothermal": True}
    df = simulate_mechanism(mech_yaml, case, _small_targets(store))
    warnings = " ".join(df.attrs["warnings"])
    assert "rebuilt a clean network" in warnings
    assert np.isfinite(df["mole_fraction"]).any()


def test_pfr_1d_multi_temperature_reports_outlet():
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    case = _base_case()
    case["temperature_K"] = [900.0, 1100.0]
    case["reactor"] = {
        "type": "PFR_1D",
        "mass_flow_kg_s": 1e-4,
        "area_m2": 1e-4,
        "length_m": 0.05,
        "isothermal": True,
    }
    df = simulate_mechanism(mech_yaml, case, _small_targets(store), sample_points=4)
    assert set(df["x_name"]) == {"T_K"}
    assert sorted(set(df["x_value"])) == [900.0, 1100.0]
    assert len(df) == 4


def test_pfr_0d_and_pfr_1d_simulate(tmp_path: Path):
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    base = _base_case()
    zero = dict(base)
    zero["reactor"] = {"type": "PFR_0D_approx", "residence_time_s": 0.2}
    df0 = simulate_mechanism(mech_yaml, zero, _small_targets(store))
    assert set(df0.columns) == set(validate_curve_frame(df0).columns)
    assert set(df0["x_name"]) == {"T_K"}
    assert df0["pics_curve_id"].isna().all()

    one_d = dict(base)
    one_d["reactor"] = {
        "type": "PFR_1D",
        "mass_flow_kg_s": 1e-4,
        "area_m2": 1e-4,
        "length_m": 0.02,
    }
    df1 = simulate_mechanism(mech_yaml, one_d, _small_targets(store), sample_points=5)
    assert set(df1["x_name"]) == {"z_m"}
    assert df1["x_value"].min() == 0.0
    assert df1["x_value"].max() == pytest.approx(0.02)
    assert len(df1) == 5 * 2


def test_outlet_mode_emits_exactly_one_row_per_temperature_and_target():
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    targets = _small_targets(store)
    temperatures = [900.0, 1000.0, 1100.0]
    for reactor_type in ("PFR_0D_approx", "Batch"):
        case = _base_case()
        case["temperature_K"] = temperatures
        case["reactor"] = {
            "type": reactor_type,
            "residence_time_s": 0.2,
            "isothermal": True,
            "output_mode": "outlet",
        }
        df = simulate_mechanism(mech_yaml, case, targets)
        assert len(df) == len(temperatures) * len(targets)
        key = ["source_id", "species_id", "x_name", "x_value"]
        assert not df.duplicated(key).any()
        assert df["x_name"].nunique() == 1
        assert sorted(df["x_value"].unique()) == temperatures


def test_validate_curve_frame_rejects_duplicate_natural_keys():
    frame = pd.DataFrame(
        {
            "x_name": ["T_K", "T_K"],
            "x_value": [1000.0, 1000.0],
            "species_id": ["canonical:x", "canonical:x"],
            "species_label": ["X", "X"],
            "mapping_type": ["exact", "exact"],
            "mole_fraction": [0.1, 0.1],
            "source_id": ["m", "m"],
            "pics_curve_id": [None, None],
        }
    )
    with pytest.raises(ValueError, match="duplicate curve rows"):
        validate_curve_frame(frame, check_unique=True)


def test_jsr_and_batch_smoke():
    store = MechStore(HUB)
    mech_yaml = str(store.resolve_mech_yaml(SMALL_MECH))
    base = _base_case()
    for reactor_type in ("JSR", "Batch"):
        case = dict(base)
        case["reactor"] = {"type": reactor_type, "residence_time_s": 0.2}
        df = simulate_mechanism(mech_yaml, case, _small_targets(store))
        assert set(df["x_name"]) == {"T_K"}
        assert np.isfinite(df["mole_fraction"]).any()


def test_sidecar_roundtrip_preserves_metadata(tmp_path: Path):
    storage = RunStorage(tmp_path / "workspace")
    storage.create_run("sidecar_run")
    frame = pd.DataFrame(
        {
            "x_name": ["T_K"],
            "x_value": [1000.0],
            "species_id": ["canonical:x"],
            "species_label": ["X"],
            "mapping_type": ["exact"],
            "mole_fraction": [0.1],
            "source_id": ["m"],
            "pics_curve_id": [None],
        }
    )
    metadata = {
        "case": {"case_id": "meta_case"},
        "quantity": "relative_ion_signal",
        "synthetic_demo": True,
    }
    ref = storage.write_parquet("sidecar_run", "exp_quant", "exp_quant", frame, metadata=metadata)
    sidecar = tmp_path / "workspace" / "runs" / "sidecar_run" / "exp_quant.parquet.artifact.json"
    assert sidecar.exists()
    listed = storage.list_artifacts("sidecar_run")
    assert len(listed) == 1
    assert listed[0]["metadata"]["quantity"] == "relative_ion_signal"
    assert listed[0]["metadata"]["synthetic_demo"] is True
    assert listed[0]["sha256"] == ref["sha256"]


def test_container_context_manager_closes_runner(tmp_path: Path):
    settings = _settings(tmp_path)
    with ServiceContainer.build(settings) as svc:
        assert not svc.runner.executor_created
        assert svc.quant.db is svc.db
        assert svc.compare.db is svc.db
    assert svc._closed is True


def test_multiprocessing_design_service_and_two_mechanism_compare(tmp_path: Path):
    settings = _settings(tmp_path)
    with ServiceContainer.build(settings) as svc:
        case = _demo_case()
        run_id, ref = svc.design.run_simulation(
            case,
            [SMALL_MECH, SECOND_MECH],
            run_id="mp_two_mech",
            timeout=600,
        )
        assert ref.kind == "sim_curves"
        frame = svc.design.load_sim_frame(ref)
        validate_curve_frame(frame)
        assert len(set(frame["source_id"])) == 2
        jobs = list((settings.workspace_dir / "runs" / run_id / "jobs").glob("*.json"))
        assert len(jobs) >= 2

        exp_ref = svc.quant.import_experiment_csv(
            run_id,
            ExperimentCsvImportSpec(
                case_id=case.case_id,
                csv_path=case.experiment.csv_path,
                x_column=case.experiment.x_column,
                quantity=case.experiment.quantity,
                species_columns=case.experiment.species_columns,
                provenance_note=case.description,
            ),
        )
        result = svc.compare.compare(
            CompareRequest(run_id=run_id, sim_ref=ref, exp_ref=exp_ref)
        )
        assert len(result.metrics["ranking"]) == 2
        assert set(result.metrics["per_mechanism"]) == {SMALL_MECH, SECOND_MECH}
        assert result.aligned_ref is not None

        # Disk reload must keep the case and the quantity metadata.
        artifacts = svc.compare.list_artifacts(run_id)
        sim_disk = next(a for a in artifacts if a["kind"] == "sim_curves")
        exp_disk = next(a for a in artifacts if a["kind"] == "exp_quant")
        assert sim_disk["metadata"]["case"]["case_id"] == case.case_id
        reloaded = svc.compare.compare(
            CompareRequest(
                run_id=f"{run_id}_reload",
                sim_ref=ArtifactRef.model_validate(sim_disk),
                exp_ref=ArtifactRef.model_validate(exp_disk),
            )
        )
        assert reloaded.metrics["ranking"] == result.metrics["ranking"]

    run_dir = settings.workspace_dir / "runs" / run_id
    plot_bytes = (run_dir / "compare_plot.json").stat().st_size
    assert plot_bytes < 200 * 1024
    plot = json.loads((run_dir / "compare_plot.json").read_text())
    names = [trace.get("name", "") for trace in plot["data"]]
    expected_traces = sum(
        len(payload["per_species"]) for payload in result.metrics["per_mechanism"].values()
    )
    assert sum(name.startswith("sim ") for name in names) == expected_traces
    unique_species = {
        species_id
        for payload in result.metrics["per_mechanism"].values()
        for species_id in payload["per_species"]
    }
    # One experiment curve per species, shared by every mechanism.
    assert sum(name.startswith("exp ") for name in names) == len(unique_species)


def _write_signal_csv(directory: Path) -> Path:
    path = directory / "signals.csv"
    pd.DataFrame(
        {
            "T_K": [900.0, 1000.0],
            "sig_c4h8": [0.02, 0.02],
            "sig_c4h8_2": [0.02, 0.02],
            "sig_est": [1.0, 1.0],
        }
    ).to_csv(path, index=False)
    return path


def _report_case() -> ExpCaseSpec:
    from app.schemas import ReactantSpec, TargetSpeciesSpec

    return ExpCaseSpec(
        case_id="quant_compare_case",
        description="Synthetic unit-test case",
        reactants=[ReactantSpec(name="methane", raw_mech_name="CH4", mole_fraction=1.0)],
        targets=[TargetSpeciesSpec(name="C4H8", inchikey="VXNZUUAINFGPBY-UHFFFAOYSA-N")],
        reactor=ReactorSpec(type="PFR_0D_approx", residence_time_s=1.0),
        temperature_K=[900.0, 1000.0],
    )


def test_quant_to_compare_with_lumped_sum_and_provenance(tmp_path: Path, pics_db_path: Path):
    settings = _settings(tmp_path, pics_db_path)
    storage = RunStorage(settings.workspace_dir)
    quant = QuantService(settings, storage)
    req = QuantFromSignalsRequest(
        run_id="quant_run",
        case_id="quant_compare_case",
        signal_csv_path=str(_write_signal_csv(tmp_path)),
        x_column="T_K",
        x_name="T_K",
        photon_energy_eV=2.0,
        normalization_mode="none",
        selections=[
            PicsCurveSelection(species_key="C4H8", curve_id="c_abs", signal_column="sig_c4h8"),
            PicsCurveSelection(species_key="C4H8-2", curve_id="c_abs2", signal_column="sig_c4h8_2"),
        ],
        normalize=False,
    )
    exp_ref = quant.quantify_from_signals(req)
    exp_df = storage.read_parquet(exp_ref.model_dump())
    assert set(exp_df["species_id"]) == {"pics:C4H8", "pics:C4H8-2"}
    assert set(exp_df["pics_curve_id"]) == {"c_abs", "c_abs2"}

    case = _report_case()
    sim_df = pd.DataFrame(
        {
            "x_name": ["T_K", "T_K"],
            "x_value": [900.0, 1000.0],
            "species_id": ["canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N"] * 2,
            "species_label": ["C4H8 [lumped]"] * 2,
            "mapping_type": ["lumped"] * 2,
            "mole_fraction": [0.03, 0.03],
            "source_id": ["mech"] * 2,
            "pics_curve_id": [None, None],
        }
    )
    sim_ref = ArtifactRef.model_validate(
        storage.write_parquet(
            "quant_run",
            "sim_curves",
            "sim_curves",
            sim_df,
            metadata={"case": case.model_dump(mode="json"), "mech_ids": ["mech"]},
        )
    )
    compare = CompareService(settings, storage)
    result = compare.compare(
        CompareRequest(
            run_id="compare_run",
            sim_ref=sim_ref,
            exp_ref=exp_ref,
            lumped_groups=[
                LumpedGroupSpec(
                    group_label="C4H8",
                    sim_species_id="canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N",
                    exp_species_ids=["pics:C4H8", "pics:C4H8-2"],
                )
            ],
        )
    )
    assert result.metrics["n_species"] == 1
    item = result.metrics["per_species"]["canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N"]
    assert item["mapping_type"] == "lumped_sum"
    assert item["log_rmse"] == pytest.approx(0.0, abs=1e-12)
    assert item["n_points"] == 2
    assert {p.curve_id for p in result.pics_provenance} == {"c_abs", "c_abs2"}
    report = storage.read_text(result.report_ref.model_dump())
    assert "c_abs" in report and "Ref A" in report and "MIT" in report
    assert "not recorded" in report
    assert any("licence metadata missing" in w for w in result.warnings)


def test_internal_standard_service_recovers_absolute_fractions(tmp_path: Path, pics_db_path: Path):
    settings = _settings(tmp_path, pics_db_path)
    storage = RunStorage(settings.workspace_dir)
    quant = QuantService(settings, storage)
    path = tmp_path / "std.csv"
    # At 2.0 eV: sigma(c_abs)=2.0 Mb, sigma(c_abs2)=1.0 Mb.
    # X_ref(C4H8-2)=0.5 -> signals 0.2 and 0.5.  Sum = 0.6, so a second
    # sum-normalisation would visibly break the recovery.
    pd.DataFrame({"T_K": [900.0, 1000.0], "sig1": [0.2, 0.2], "sig2": [0.5, 0.5]}).to_csv(
        path, index=False
    )
    req = QuantFromSignalsRequest(
        run_id="std_run",
        case_id="std_case",
        signal_csv_path=str(path),
        x_column="T_K",
        photon_energy_eV=2.0,
        normalization_mode="internal_standard",
        reference_species_key="C4H8-2",
        reference_mole_fraction=0.5,
        selections=[
            PicsCurveSelection(species_key="C4H8", curve_id="c_abs", signal_column="sig1"),
            PicsCurveSelection(species_key="C4H8-2", curve_id="c_abs2", signal_column="sig2"),
        ],
    )
    ref = quant.quantify_from_signals(req)
    frame = storage.read_parquet(ref.model_dump())
    values = frame.set_index("species_id")["mole_fraction"].groupby(level=0).first().to_dict()
    assert values["pics:C4H8"] == pytest.approx(0.1)
    assert values["pics:C4H8-2"] == pytest.approx(0.5)
    assert ref.metadata["normalization"] == "internal_standard"


def test_quant_rejects_species_key_mismatch(tmp_path: Path, pics_db_path: Path):
    settings = _settings(tmp_path, pics_db_path)
    quant = QuantService(settings, RunStorage(settings.workspace_dir))
    req = QuantFromSignalsRequest(
        run_id="mismatch",
        case_id="mismatch",
        signal_csv_path=str(_write_signal_csv(tmp_path)),
        x_column="T_K",
        photon_energy_eV=2.0,
        selections=[PicsCurveSelection(species_key="C4H8-2", curve_id="c_abs", signal_column="sig_c4h8")],
    )
    with pytest.raises(ValueError, match="does not match"):
        quant.quantify_from_signals(req)


def test_estimated_curve_warning(tmp_path: Path, pics_db_path: Path):
    settings = _settings(tmp_path, pics_db_path)
    storage = RunStorage(settings.workspace_dir)
    quant = QuantService(settings, storage)
    req = QuantFromSignalsRequest(
        run_id="estimated_run",
        case_id="estimated_case",
        signal_csv_path=str(_write_signal_csv(tmp_path)),
        x_column="T_K",
        photon_energy_eV=2.0,
        normalization_mode="none",
        selections=[PicsCurveSelection(species_key="C4H8", curve_id="c_est", signal_column="sig_est")],
    )
    ref = quant.quantify_from_signals(req)
    assert "c_est" in ref.metadata["estimated_curve_ids"]
    assert any("estimated" in w.lower() for w in ref.metadata["warnings"])