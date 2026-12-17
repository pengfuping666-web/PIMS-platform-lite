"""Zero-side-effect Agent/MCP tool layer.

The manifest is generated from the Pydantic request models, so the published
JSON Schema and the handler keyword names cannot drift.  Every handler opens a
``ServiceContainer`` as a context manager and returns plain JSON data.
"""

from __future__ import annotations

import json
from typing import Any

import yaml

from app.schemas import (
    CompareRequest,
    DesignSelectRequest,
    DesignSimRequest,
    ExpCaseSpec,
    LumpedGroupSpec,
    PicsSearchRequest,
    QuantFromSignalsRequest,
    SelectionPrefs,
)
from app.services import ServiceContainer

TOOL_DESCRIPTIONS: dict[str, str] = {
    "pics_search": "Search quantitative PICS curves by m/z and optional photon energy.",
    "design_select": "Screen mechanisms for a case YAML using the two-stage funnel.",
    "design_sim": "Run selected (or auto-selected) mechanisms and persist sim_curves.",
    "quant_run": "Quantify raw signal CSV columns with selected PICS curves.",
    "compare": "Compare simulation and experiment artifacts and render an HTML report.",
}


def tool_manifest() -> dict[str, dict[str, Any]]:
    """Complete, static manifest: name -> description + Pydantic JSON Schema."""

    schemas: dict[str, type] = {
        "pics_search": PicsSearchRequest,
        "design_select": DesignSelectRequest,
        "design_sim": DesignSimRequest,
        "quant_run": QuantFromSignalsRequest,
        "compare": CompareRequest,
    }
    return {
        name: {
            "description": TOOL_DESCRIPTIONS[name],
            "input_schema": model.model_json_schema(),
        }
        for name, model in schemas.items()
    }


def tool_manifest_json() -> str:
    return json.dumps(tool_manifest(), ensure_ascii=False, indent=2)


def pics_search(
    mz: float,
    energy_eV: float | None = None,
    tol_mz: float = 0.1,
    allow_estimated: bool = False,
    include_non_quant: bool = False,
) -> dict[str, Any]:
    request = PicsSearchRequest(
        mz=mz,
        energy_eV=energy_eV,
        tol_mz=tol_mz,
        allow_estimated=allow_estimated,
        include_non_quant=include_non_quant,
    )
    with ServiceContainer.build() as svc:
        rows = svc.quant.search_pics_by_mz(
            request.mz,
            request.energy_eV,
            request.tol_mz,
            request.allow_estimated,
            request.include_non_quant,
        )
        return {"ok": True, "curves": [r.model_dump(mode="json") for r in rows]}


def design_select(
    case_yaml: str,
    top_k: int = 5,
    max_species: int | None = 1500,
    allow_lumped: bool = True,
    allow_unknown_metadata: bool = True,
) -> dict[str, Any]:
    request = DesignSelectRequest(
        case_yaml=case_yaml,
        top_k=top_k,
        max_species=max_species,
        allow_lumped=allow_lumped,
        allow_unknown_metadata=allow_unknown_metadata,
    )
    case = ExpCaseSpec.model_validate(yaml.safe_load(request.case_yaml))
    prefs = SelectionPrefs(
        top_k=request.top_k,
        max_species=request.max_species,
        allow_lumped=request.allow_lumped,
        allow_unknown_metadata=request.allow_unknown_metadata,
    )
    with ServiceContainer.build() as svc:
        candidates = svc.design.select_mechanisms(case, prefs)
        return {"ok": True, "candidates": [c.model_dump(mode="json") for c in candidates]}


def design_sim(
    case_yaml: str,
    mech_ids: list[str] | None = None,
    top_k: int = 1,
    run_id: str | None = None,
    wait: bool = True,
) -> dict[str, Any]:
    request = DesignSimRequest(
        case_yaml=case_yaml,
        mech_ids=mech_ids,
        top_k=top_k,
        run_id=run_id,
        wait=wait,
    )
    case = ExpCaseSpec.model_validate(yaml.safe_load(request.case_yaml))
    with ServiceContainer.build() as svc:
        ids = list(request.mech_ids or [])
        if not ids:
            prefs = SelectionPrefs(top_k=request.top_k, max_species=case.max_species)
            ids = [c.mech_id for c in svc.design.select_mechanisms(case, prefs)]
        if request.wait:
            out_run, ref = svc.design.run_simulation(case, ids, run_id=request.run_id, timeout=None)
            return {"ok": True, "run_id": out_run, "sim_ref": ref.model_dump(mode="json")}
        out_run, jobs = svc.design.submit_simulation(case, ids, run_id=request.run_id)
        return {
            "ok": True,
            "run_id": out_run,
            "jobs": [j.model_dump(mode="json") for j in jobs],
        }


def quant_run(
    run_id: str,
    case_id: str,
    signal_csv_path: str,
    x_column: str,
    x_name: str = "T_K",
    photon_energy_eV: float | None = None,
    energy_column: str | None = None,
    reference_species_key: str | None = None,
    reference_mole_fraction: float | None = None,
    normalization_mode: str = "relative_sum",
    selections: list[dict[str, Any]] | None = None,
    normalize: bool = True,
) -> dict[str, Any]:
    request = QuantFromSignalsRequest.model_validate(
        {
            "run_id": run_id,
            "case_id": case_id,
            "signal_csv_path": signal_csv_path,
            "x_column": x_column,
            "x_name": x_name,
            "photon_energy_eV": photon_energy_eV,
            "energy_column": energy_column,
            "reference_species_key": reference_species_key,
            "reference_mole_fraction": reference_mole_fraction,
            "normalization_mode": normalization_mode,
            "selections": selections or [],
            "normalize": normalize,
        }
    )
    with ServiceContainer.build() as svc:
        ref = svc.quant.quantify_from_signals(request)
        return {"ok": True, "exp_ref": ref.model_dump(mode="json")}


def compare(
    run_id: str,
    sim_ref: dict[str, Any],
    exp_ref: dict[str, Any],
    species_ids: list[str] | None = None,
    lumped_groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    request = CompareRequest.model_validate(
        {
            "run_id": run_id,
            "sim_ref": sim_ref,
            "exp_ref": exp_ref,
            "species_ids": species_ids,
            "lumped_groups": [LumpedGroupSpec.model_validate(g) for g in (lumped_groups or [])],
        }
    )
    with ServiceContainer.build() as svc:
        return svc.compare.compare(request).model_dump(mode="json")