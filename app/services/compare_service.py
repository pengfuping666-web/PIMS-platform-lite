"""Experiment-vs-simulation comparison with PICS provenance.

References are hydrated from their ``.artifact.json`` sidecars before use, so
a comparison started from artifacts listed on disk keeps ``case``,
``quantity: relative_ion_signal`` and ``synthetic_demo``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.algorithms.curve_compare import (
    aggregate_lumped_experiment,
    align_curves,
    apply_species_bridge,
    compute_metrics,
    normalize_aligned,
)
from app.config import AppSettings
from app.data.db import PicsDB
from app.data.storage import RunStorage
from app.schemas import (
    ArtifactRef,
    CompareRequest,
    CompareResult,
    ExpCaseSpec,
    PicsCurveSummary,
    validate_aligned_frame,
    validate_curve_frame,
)
from app.tools.db_query_tool import get_curve_summaries
from app.tools.mech_selector import load_species_anchor
from app.tools.plotting import build_exp_vs_sim_fig
from app.tools.reporting import render_compare_report


class CompareService:
    def __init__(self, settings: AppSettings, storage: RunStorage, db: PicsDB | None = None):
        self.settings = settings
        self.storage = storage
        self.db = db or PicsDB(settings.pics_db_path)

    def artifact_path(self, ref: ArtifactRef) -> Path:
        return self.storage.resolve(ref.model_dump())

    def load_plot_json(self, ref: ArtifactRef) -> str:
        return self.storage.read_text(ref.model_dump())

    def load_report_text(self, ref: ArtifactRef) -> str:
        return self.storage.read_text(ref.model_dump())

    def list_runs(self) -> list[dict[str, Any]]:
        return self.storage.list_runs()

    def list_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        return self.storage.list_artifacts(run_id)

    def _anchor_bridge(self) -> dict[str, str]:
        anchor = load_species_anchor(self.settings.species_anchor_path)
        bridge: dict[str, str] = {}
        for entry in anchor["species"]:
            canonical = f"canonical:{entry['canonical_id']}"
            for key in entry.get("pics_species_keys", []) or []:
                bridge[f"pics:{key}"] = canonical
        return bridge

    def _hydrate(self, ref: ArtifactRef) -> ArtifactRef:
        return ArtifactRef.model_validate(self.storage.hydrate_metadata(ref.model_dump()))

    def compare(self, req: CompareRequest) -> CompareResult:
        run_id = self.storage.create_run(req.run_id)
        sim_ref = self._hydrate(req.sim_ref)
        exp_ref = self._hydrate(req.exp_ref)
        sim_df = validate_curve_frame(self.storage.read_parquet(sim_ref.model_dump()))
        exp_raw = validate_curve_frame(self.storage.read_parquet(exp_ref.model_dump()))

        warnings: list[str] = []
        quantity = str(exp_ref.metadata.get("quantity", "mole_fraction"))
        synthetic = bool(exp_ref.metadata.get("synthetic_demo"))
        if synthetic:
            warnings.append("experiment artifact is marked SYNTHETIC DEMO DATA")

        # 1) N-to-1 lumping on the experiment side, before species-id bridging.
        groups = [g.model_dump() for g in req.lumped_groups]
        if groups:
            exp_df = aggregate_lumped_experiment(exp_raw, groups)
            warnings.extend(exp_df.attrs.get("warnings", []))
        else:
            exp_df = exp_raw.copy()
            exp_df.attrs["warnings"] = []

        # 2) Bridge PICS species ids to canonical ids, then try raw fallback.
        bridge = self._anchor_bridge()
        sim_ids = set(sim_df["species_id"].astype(str))
        for species_id in sorted(set(exp_df["species_id"].astype(str))):
            if species_id in bridge:
                continue
            if species_id.startswith("pics:"):
                raw_candidate = "raw:" + species_id.split(":", 1)[1]
                if raw_candidate in sim_ids:
                    bridge[species_id] = raw_candidate
        exp_df = apply_species_bridge(exp_df, bridge)

        unmatched = sorted(
            {str(x) for x in exp_df.loc[~exp_df["species_id"].isin(sim_ids), "species_id"].tolist()}
        )
        if unmatched:
            warnings.append(f"experiment species not matched to simulation: {unmatched}")

        dup = exp_df.groupby(["x_name", "species_id", "x_value"]).size()
        if (dup > 1).any():
            warnings.append("multiple experiment rows mapped to the same species/x; values will be averaged")

        if req.species_ids:
            selected = {str(s) for s in req.species_ids}
            sim_df = sim_df[sim_df["species_id"].astype(str).isin(selected)]
            exp_df = exp_df[exp_df["species_id"].astype(str).isin(selected)]
        if sim_df.empty or exp_df.empty:
            warnings.append("no species remain after filtering")

        aligned = align_curves(sim_df, exp_df, req.species_ids)
        warnings.extend(aligned.attrs.get("warnings", []))
        normalization: str | None = None
        if quantity == "relative_ion_signal":
            aligned = normalize_aligned(aligned, mode="max")
            warnings.extend(aligned.attrs.get("warnings", []))
            normalization = str(aligned.attrs.get("normalization", "per_source_species_max"))
            warnings.append(
                "REAL EXPERIMENT uses relative ion signals; both sides were normalized "
                "per (mechanism, species) to their maximum. Metrics are trend metrics, "
                "not absolute mole-fraction errors."
            )
            warnings.append(
                "Metrics use a 1% of per-species maximum detection floor; non-detects are "
                "excluded from log-RMSE/MAE/R² and Spearman ρ."
            )

        if aligned.empty:
            metrics: dict[str, Any] = compute_metrics(aligned)
        else:
            metrics = compute_metrics(
                aligned,
                detection_floor=0.01 if quantity == "relative_ion_signal" else None,
            )
        metrics["quantity"] = quantity
        metrics["normalization"] = normalization
        if metrics.get("n_species", 0) == 0:
            warnings.append("no species had at least two overlapping finite points")

        # 3) Provenance: every curve id used by the original experiment.
        curve_ids: set[str] = set()
        for value in exp_raw["pics_curve_id"].dropna().tolist():
            for part in str(value).replace(",", ";").split(";"):
                if part.strip():
                    curve_ids.add(part.strip())
        for group in req.lumped_groups:
            for species_id in group.exp_species_ids:
                for value in exp_raw.loc[exp_raw["species_id"].astype(str) == str(species_id), "pics_curve_id"].dropna():
                    for part in str(value).replace(",", ";").split(";"):
                        if part.strip():
                            curve_ids.add(part.strip())
        provenance: list[PicsCurveSummary] = []
        if curve_ids:
            try:
                provenance = get_curve_summaries(self.db, sorted(curve_ids))
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"could not query PICS provenance: {type(exc).__name__}: {exc}")
        else:
            warnings.append("experiment artifact has no pics_curve_id; PICS provenance table is empty")

        estimated = [p.curve_id for p in provenance if p.estimated_flag]
        missing_license = [p.curve_id for p in provenance if not p.license]
        if estimated:
            warnings.append(f"estimated PICS curves used: {sorted(set(estimated))}")
        if missing_license:
            warnings.append(f"PICS licence metadata missing: {sorted(set(missing_license))}")

        case = self._case_from_request(sim_ref)
        synthetic = synthetic or "synthetic" in (case.description or "").lower()
        yaxis_title = (
            "Per-species max-normalized relative signal"
            if quantity == "relative_ion_signal"
            else "Mole fraction"
        )
        title = (
            "Experiment vs simulation (relative, max-normalized)"
            if quantity == "relative_ion_signal"
            else "Experiment vs simulation"
        )
        fig = build_exp_vs_sim_fig(aligned, yaxis_title=yaxis_title, title=title)
        figure_html = fig.to_html(include_plotlyjs=True, full_html=False)

        aligned_ref: ArtifactRef | None = None
        if not aligned.empty:
            aligned_ref = ArtifactRef.model_validate(
                self.storage.write_parquet(
                    run_id,
                    "compare_aligned",
                    "compare_aligned",
                    validate_aligned_frame(aligned),
                    metadata={
                        "quantity": quantity,
                        "normalization": normalization,
                        "n_points": int(len(aligned)),
                        "mech_ids": list(metrics.get("ranking") or []),
                    },
                )
            )

        plot_ref = ArtifactRef.model_validate(
            self.storage.write_text(
                run_id,
                "compare_plot",
                "compare_plot",
                fig.to_json(),
                "compare_plot.json",
                metadata={
                    "n_points": int(len(aligned)),
                    "quantity": quantity,
                    "log_y": False,
                },
            )
        )
        metrics_ref = ArtifactRef.model_validate(
            self.storage.write_json(
                run_id,
                "compare_metrics",
                "compare_metrics",
                {
                    "metrics": metrics,
                    "warnings": list(dict.fromkeys(warnings)),
                    "provenance": [p.model_dump() for p in provenance],
                },
                metadata={
                    "n_species": metrics.get("n_species", 0),
                    "ranking": metrics.get("ranking", []),
                    "quantity": quantity,
                    "synthetic_demo": synthetic,
                },
            )
        )
        report_html = render_compare_report(
            case=case,
            metrics=metrics,
            provenance=provenance,
            warnings=list(dict.fromkeys(warnings)),
            figure_html=figure_html,
            synthetic_demo=synthetic,
        )
        report_ref = ArtifactRef.model_validate(
            self.storage.write_text(
                run_id,
                "compare_report",
                "compare_report",
                report_html,
                "compare_report.html",
                metadata={
                    "n_curves": len(provenance),
                    "estimated_curves": sorted(set(estimated)),
                    "missing_license_curves": sorted(set(missing_license)),
                    "quantity": quantity,
                    "synthetic_demo": synthetic,
                    "case_id": case.case_id,
                },
            )
        )
        return CompareResult(
            run_id=run_id,
            metrics=metrics,
            pics_provenance=provenance,
            warnings=list(dict.fromkeys(warnings)),
            plot_ref=plot_ref,
            metrics_ref=metrics_ref,
            report_ref=report_ref,
            aligned_ref=aligned_ref,
        )

    def get_figure(
        self,
        aligned_ref: ArtifactRef,
        *,
        log_y: bool = False,
        quantity: str = "mole_fraction",
    ):
        """Rebuild the comparison figure from the aligned artifact (log toggling)."""

        frame = self.storage.read_parquet(aligned_ref.model_dump())
        yaxis_title = (
            "Per-species max-normalized relative signal"
            if quantity == "relative_ion_signal"
            else "Mole fraction"
        )
        title = (
            "Experiment vs simulation (relative, max-normalized)"
            if quantity == "relative_ion_signal"
            else "Experiment vs simulation"
        )
        return build_exp_vs_sim_fig(frame, log_y=log_y, yaxis_title=yaxis_title, title=title)

    @staticmethod
    def _case_from_request(sim_ref: ArtifactRef) -> ExpCaseSpec:
        """Recover the original case from the (hydrated) simulation metadata."""

        from app.schemas import ReactantSpec, ReactorSpec, TargetSpeciesSpec

        case_payload = sim_ref.metadata.get("case")
        if isinstance(case_payload, dict):
            try:
                return ExpCaseSpec.model_validate(case_payload)
            except Exception:
                pass
        return ExpCaseSpec(
            case_id=sim_ref.run_id,
            description="Comparison request (case metadata not supplied)",
            reactants=[ReactantSpec(name="unspecified", raw_mech_name="unspecified", mole_fraction=1.0)],
            targets=[TargetSpeciesSpec(name="unspecified", raw_mech_name="unspecified")],
            reactor=ReactorSpec(type="PFR_0D_approx", residence_time_s=1.0),
            temperature_K=[0.0],
        )