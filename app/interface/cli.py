"""Typer CLI.  Every command supports ``--json`` with pure-JSON stdout."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer
import yaml
from pydantic import ValidationError

from app.config import PROJECT_ROOT
from app.schemas import (
    ArtifactRef,
    CompareRequest,
    ExpCaseSpec,
    ExperimentCsvImportSpec,
    LumpedGroupSpec,
    QuantFromSignalsRequest,
    SelectionPrefs,
)
from app.services import ServiceContainer

app = typer.Typer(no_args_is_help=True, add_completion=False)
pics_app = typer.Typer(no_args_is_help=True)
design_app = typer.Typer(no_args_is_help=True)
quant_app = typer.Typer(no_args_is_help=True)
pipeline_app = typer.Typer(no_args_is_help=True)
app.add_typer(pics_app, name="pics", help="PICS database commands")
app.add_typer(design_app, name="design", help="Mechanism selection and simulation")
app.add_typer(quant_app, name="quant", help="PICS quantification")
app.add_typer(pipeline_app, name="pipeline", help="End-to-end pipeline")


def _emit(payload: Any, json_output: bool, human: str | None = None) -> None:
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        typer.echo(human or json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _fail(message: str, json_output: bool, exc: Exception | None = None) -> None:
    payload = {"ok": False, "error": message}
    if exc is not None:
        payload["exception"] = f"{type(exc).__name__}: {exc}"
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"ERROR: {message}", err=True)
    raise typer.Exit(code=1)


def _resolve(path: str | Path) -> Path:
    p = Path(path).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


def _load_case(path: Path) -> ExpCaseSpec:
    payload = yaml.safe_load(_resolve(path).read_text(encoding="utf-8"))
    return ExpCaseSpec.model_validate(payload)


def _load_request(path: Path) -> QuantFromSignalsRequest:
    p = _resolve(path)
    text = p.read_text(encoding="utf-8")
    payload = json.loads(text) if p.suffix.lower() == ".json" else yaml.safe_load(text)
    return QuantFromSignalsRequest.model_validate(payload)


def _load_ref(value: str) -> ArtifactRef:
    candidate = Path(value).expanduser()
    if candidate.exists() and candidate.is_file():
        payload = json.loads(candidate.read_text(encoding="utf-8"))
    else:
        payload = json.loads(value)
    return ArtifactRef.model_validate(payload)


def _ref_dict(ref: ArtifactRef | None) -> dict[str, Any] | None:
    return ref.model_dump(mode="json") if ref is not None else None


def _services() -> ServiceContainer:
    return ServiceContainer.build()


@pics_app.command("manifest")
def pics_manifest(json_output: bool = typer.Option(False, "--json")) -> None:
    svc = _services()
    try:
        _emit(svc.quant.get_pics_manifest(), json_output, "PICS manifest")
    except Exception as exc:  # noqa: BLE001
        _fail("could not read PICS manifest", json_output, exc)
    finally:
        svc.close()


@pics_app.command("search")
def pics_search(
    mz: float = typer.Option(..., "--mz", help="m/z value"),
    energy: float | None = typer.Option(None, "--energy", help="photon energy [eV]"),
    tol_mz: float = typer.Option(0.1, "--tol-mz"),
    allow_estimated: bool = typer.Option(False, "--allow-estimated"),
    include_non_quant: bool = typer.Option(False, "--include-non-quant"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        rows = svc.quant.search_pics_by_mz(
            mz=mz,
            energy_eV=energy,
            tol_mz=tol_mz,
            allow_estimated=allow_estimated,
            include_non_quant=include_non_quant,
        )
        _emit([r.model_dump(mode="json") for r in rows], json_output, f"{len(rows)} curves")
    except Exception as exc:  # noqa: BLE001
        _fail("PICS search failed", json_output, exc)
    finally:
        svc.close()


@pics_app.command("species")
def pics_species(query: str, json_output: bool = typer.Option(False, "--json")) -> None:
    svc = _services()
    try:
        rows = svc.quant.search_pics_species(query)
        _emit(rows, json_output, f"{len(rows)} species")
    except Exception as exc:  # noqa: BLE001
        _fail("PICS species search failed", json_output, exc)
    finally:
        svc.close()


@design_app.command("select")
def design_select(
    case: Path = typer.Option(..., "--case", exists=True, dir_okay=False),
    top_k: int = typer.Option(10, "--top-k", min=1, max=50),
    max_species: int | None = typer.Option(1500, "--max-species", min=1),
    allow_lumped: bool = typer.Option(True, "--allow-lumped/--no-allow-lumped"),
    allow_unknown_metadata: bool = typer.Option(
        True, "--allow-unknown-metadata/--no-allow-unknown-metadata"
    ),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        spec = _load_case(case)
        prefs = SelectionPrefs(
            top_k=top_k,
            max_species=max_species,
            allow_lumped=allow_lumped,
            allow_unknown_metadata=allow_unknown_metadata,
        )
        candidates = svc.design.select_mechanisms(spec, prefs)
        _emit([c.model_dump(mode="json") for c in candidates], json_output, f"{len(candidates)} candidates")
    except Exception as exc:  # noqa: BLE001
        _fail("mechanism selection failed", json_output, exc)
    finally:
        svc.close()


@design_app.command("sim")
def design_sim(
    case: Path = typer.Option(..., "--case", exists=True, dir_okay=False),
    mechs: str = typer.Option(..., "--mechs", help="comma-separated mechanism ids"),
    run_id: str | None = typer.Option(None, "--run-id"),
    wait: bool = typer.Option(True, "--wait/--no-wait"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    if not wait:
        _fail(
            "--no-wait is not supported by the one-shot CLI: the process pool is "
            "shut down when the command exits, so jobs would remain 'queued'. "
            "Use --wait (default) or the GUI/MCP service for asynchronous runs.",
            json_output,
        )
    svc = _services()
    try:
        spec = _load_case(case)
        mech_ids = [m.strip() for m in mechs.split(",") if m.strip()]
        if not mech_ids:
            raise ValueError("--mechs is empty")
        if wait:
            out_run, ref = svc.design.run_simulation(spec, mech_ids, run_id=run_id, timeout=None)
            payload = {
                "ok": True,
                "run_id": out_run,
                "sim_ref": ref.model_dump(mode="json"),
                "mech_ids": mech_ids,
            }
        else:
            out_run, jobs = svc.design.submit_simulation(spec, mech_ids, run_id=run_id)
            payload = {
                "ok": True,
                "run_id": out_run,
                "jobs": [j.model_dump(mode="json") for j in jobs],
                "mech_ids": mech_ids,
            }
        _emit(payload, json_output, f"run_id={payload['run_id']}")
    except Exception as exc:  # noqa: BLE001
        _fail("simulation submission failed", json_output, exc)
    finally:
        svc.close()


@quant_app.command("import-csv")
def quant_import_csv(
    case: Path = typer.Option(..., "--case", exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, "--run-id"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        spec = _load_case(case)
        if spec.experiment is None or spec.experiment.kind != "quantified_csv":
            raise ValueError("case has no quantified_csv experiment")
        req = ExperimentCsvImportSpec(
            case_id=spec.case_id,
            csv_path=spec.experiment.csv_path,
            x_column=spec.experiment.x_column,
            x_name=spec.experiment.x_name,
            quantity=spec.experiment.quantity,
            species_columns=spec.experiment.species_columns,
            pics_curve_ids=spec.experiment.pics_curve_ids,
            provenance_note=spec.description,
        )
        ref = svc.quant.import_experiment_csv(run_id, req)
        _emit({"ok": True, "exp_ref": ref.model_dump(mode="json")}, json_output, ref.rel_path)
    except Exception as exc:  # noqa: BLE001
        _fail("experiment CSV import failed", json_output, exc)
    finally:
        svc.close()


@quant_app.command("run")
def quant_run(
    request: Path = typer.Option(..., "--request", exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, "--run-id"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        req = _load_request(request)
        if run_id:
            req = req.model_copy(update={"run_id": run_id})
        ref = svc.quant.quantify_from_signals(req)
        _emit({"ok": True, "exp_ref": ref.model_dump(mode="json")}, json_output, ref.rel_path)
    except Exception as exc:  # noqa: BLE001
        _fail("signal quantification failed", json_output, exc)
    finally:
        svc.close()


@app.command("compare")
def compare_command(
    sim_ref: str = typer.Option(..., "--sim-ref"),
    exp_ref: str = typer.Option(..., "--exp-ref"),
    run_id: str = typer.Option("compare_run", "--run-id"),
    lumped_groups: str | None = typer.Option(None, "--lumped-groups", help="JSON list of lumped groups"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        groups = []
        if lumped_groups:
            groups = [LumpedGroupSpec.model_validate(x) for x in json.loads(lumped_groups)]
        result = svc.compare.compare(
            CompareRequest(
                run_id=run_id,
                sim_ref=_load_ref(sim_ref),
                exp_ref=_load_ref(exp_ref),
                lumped_groups=groups,
            )
        )
        _emit(result.model_dump(mode="json"), json_output, f"report={result.report_ref.rel_path if result.report_ref else None}")
    except Exception as exc:  # noqa: BLE001
        _fail("comparison failed", json_output, exc)
    finally:
        svc.close()


@pipeline_app.command("run")
def pipeline_run(
    case: Path = typer.Option(..., "--case", exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, "--run-id"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    svc = _services()
    try:
        spec = _load_case(case)
        if spec.mech_ids:
            mech_ids = list(spec.mech_ids)
        else:
            prefs = SelectionPrefs(
                top_k=spec.top_k,
                max_species=spec.max_species,
                allow_lumped=spec.allow_lumped,
                allow_unknown_metadata=spec.allow_unknown_metadata,
            )
            candidates = svc.design.select_mechanisms(spec, prefs)
            mech_ids = [c.mech_id for c in candidates]
        if not mech_ids:
            raise ValueError("no mechanisms selected")

        out_run, sim_ref = svc.design.run_simulation(spec, mech_ids, run_id=run_id, timeout=None)
        if spec.experiment is None:
            raise ValueError("case has no experiment section")
        if spec.experiment.kind == "quantified_csv":
            import_spec = ExperimentCsvImportSpec(
                case_id=spec.case_id,
                csv_path=spec.experiment.csv_path,
                x_column=spec.experiment.x_column,
                x_name=spec.experiment.x_name,
                quantity=spec.experiment.quantity,
                species_columns=spec.experiment.species_columns,
                pics_curve_ids=spec.experiment.pics_curve_ids,
                provenance_note=spec.description,
            )
            exp_ref = svc.quant.import_experiment_csv(out_run, import_spec)
        else:
            if not spec.experiment.selections:
                raise ValueError("raw_signals experiment has no selections")
            qreq = QuantFromSignalsRequest(
                run_id=out_run,
                case_id=spec.case_id,
                signal_csv_path=spec.experiment.csv_path,
                x_column=spec.experiment.x_column,
                x_name=spec.experiment.x_name,
                photon_energy_eV=spec.experiment.photon_energy_eV,
                energy_column=spec.experiment.energy_column,
                reference_species_key=spec.experiment.reference_species_key,
                reference_mole_fraction=spec.experiment.reference_mole_fraction,
                normalization_mode=spec.experiment.normalization_mode,
                selections=spec.experiment.selections,
                normalize=spec.experiment.normalize,
            )
            exp_ref = svc.quant.quantify_from_signals(qreq)

        result = svc.compare.compare(
            CompareRequest(
                run_id=out_run,
                sim_ref=sim_ref,
                exp_ref=exp_ref,
                lumped_groups=spec.lumped_groups,
            )
        )
        payload = {
            "ok": True,
            "run_id": out_run,
            "mech_ids": mech_ids,
            "sim_ref": sim_ref.model_dump(mode="json"),
            "exp_ref": exp_ref.model_dump(mode="json"),
            "compare": {
                "overall": result.metrics.get("overall", {}),
                "ranking": result.metrics.get("ranking", []),
                "per_mechanism": result.metrics.get("per_mechanism", {}),
                "n_species": result.metrics.get("n_species", 0),
                "warnings": result.warnings,
                "plot_ref": _ref_dict(result.plot_ref),
                "metrics_ref": _ref_dict(result.metrics_ref),
                "report_ref": _ref_dict(result.report_ref),
                "aligned_ref": _ref_dict(result.aligned_ref),
            },
        }
        _emit(payload, json_output, f"run_id={out_run}; report={result.report_ref.rel_path if result.report_ref else None}")
    except Exception as exc:  # noqa: BLE001
        _fail("pipeline failed", json_output, exc)
    finally:
        svc.close()


if __name__ == "__main__":
    app()