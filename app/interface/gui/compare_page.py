"""Experiment–simulation comparison and provenance report page.

Artifacts are listed through ``CompareService`` so the sidecar metadata
(``case``, ``quantity``, ``synthetic_demo``) survives a disk reload.  Figures
come from the service (no Plotly import in the interface layer), which also
provides the linear/logarithmic Y toggle.
"""

from __future__ import annotations

import json
from typing import Any

from nicegui import run, ui

from app.interface.gui import get_services
from app.schemas import ArtifactRef, CompareRequest, LumpedGroupSpec


def build_compare_page() -> None:
    svc = get_services()
    state: dict[str, Any] = {"runs": [], "artifacts": [], "result": None, "log_y": False}

    ui.label("Compare experiment and simulation").classes("text-2xl font-bold")
    ui.label(
        "Metadata is recovered from each artifact sidecar. N-to-1 lumping is applied before "
        "species bridging; the report lists every PICS reference and licence."
    ).classes("text-sm text-gray-600")

    with ui.card().classes("w-full"):
        with ui.row().classes("items-end gap-3"):
            run_select = ui.select(options=[], label="Run", with_input=True).classes("w-72")
            ui.button("Refresh runs", on_click=lambda: refresh_runs())
            out_run_id = ui.input("Output run ID", value="gui_compare").classes("w-56")
        with ui.row().classes("items-end gap-3"):
            sim_select = ui.select(options=[], label="sim_curves artifact").classes("w-80")
            exp_select = ui.select(options=[], label="exp_quant artifact").classes("w-80")
            log_y = ui.switch("Log Y", value=False)
        lumped = ui.textarea("Lumped groups JSON", value="[]").props("rows=4").classes(
            "w-full font-mono text-xs"
        )
        with ui.row().classes("items-center gap-3"):
            ui.button("Run comparison", on_click=lambda: run_compare())
            download_button = ui.button("Download HTML report", on_click=lambda: download_report())
            download_button.set_visibility(False)
            warning_label = ui.label("").classes("text-sm text-red-700")

    with ui.row().classes("w-full gap-4 items-start"):
        plot_container = ui.column().classes("w-3/5")
        with ui.card().classes("w-2/5"):
            ui.label("Per-mechanism ranking").classes("font-semibold")
            ranking_table = ui.table(
                columns=[
                    {"name": "rank", "label": "#", "field": "rank", "align": "left"},
                    {"name": "mech", "label": "mechanism", "field": "mech", "align": "left"},
                    {"name": "n", "label": "N", "field": "n", "align": "left"},
                    {"name": "log_rmse", "label": "log-RMSE", "field": "log_rmse", "align": "left"},
                    {"name": "r2", "label": "R²", "field": "r2", "align": "left"},
                    {"name": "spearman", "label": "ρ", "field": "spearman", "align": "left"},
                ],
                rows=[],
                row_key="mech",
            ).classes("w-full text-xs")
            ui.label("Per-species metrics").classes("font-semibold mt-2")
            metrics_table = ui.table(
                columns=[
                    {"name": "row_id", "label": "row", "field": "row_id", "align": "left"},
                    {"name": "mech", "label": "mechanism", "field": "mech", "align": "left"},
                    {"name": "species", "label": "species", "field": "species", "align": "left"},
                    {"name": "mapping", "label": "mapping", "field": "mapping", "align": "left"},
                    {"name": "n", "label": "N", "field": "n", "align": "left"},
                    {"name": "log_rmse", "label": "log-RMSE", "field": "log_rmse", "align": "left"},
                    {"name": "r2", "label": "R²", "field": "r2", "align": "left"},
                ],
                rows=[],
                row_key="row_id",
            ).classes("w-full text-xs")

    with ui.card().classes("w-full"):
        ui.label("PICS provenance").classes("font-semibold")
        provenance_table = ui.table(
            columns=[
                {"name": "curve_id", "label": "curve_id", "field": "curve_id", "align": "left"},
                {"name": "species", "label": "species", "field": "species", "align": "left"},
                {"name": "channel", "label": "channel", "field": "channel", "align": "left"},
                {"name": "estimated", "label": "estimated", "field": "estimated", "align": "left"},
                {"name": "uncertainty", "label": "uncertainty", "field": "uncertainty", "align": "left"},
                {"name": "reference", "label": "reference", "field": "reference", "align": "left"},
                {"name": "license", "label": "licence", "field": "license", "align": "left"},
            ],
            rows=[],
            row_key="curve_id",
        ).classes("w-full text-xs")

    def refresh_runs() -> None:
        try:
            state["runs"] = svc.compare.list_runs()
            options = [r.get("run_id") for r in state["runs"] if r.get("run_id")]
            run_select.options = options
            if options and not run_select.value:
                run_select.value = options[0]
            run_select.update()
            load_artifacts()
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Could not list runs: {exc}", type="negative")

    def load_artifacts() -> None:
        try:
            run_id = run_select.value
            if not run_id:
                return
            state["artifacts"] = svc.compare.list_artifacts(str(run_id))
            sim = [a for a in state["artifacts"] if a.get("kind") == "sim_curves"]
            exp = [a for a in state["artifacts"] if a.get("kind") == "exp_quant"]
            sim_select.options = [a["rel_path"] for a in sim]
            exp_select.options = [a["rel_path"] for a in exp]
            sim_select.value = sim_select.options[0] if sim_select.options else None
            exp_select.value = exp_select.options[0] if exp_select.options else None
            sim_select.update()
            exp_select.update()
            quantities = {
                a.get("rel_path"): (a.get("metadata") or {}).get("quantity") for a in exp
            }
            if exp_select.value and quantities.get(exp_select.value):
                warning_label.text = f"experiment quantity: {quantities[exp_select.value]}"
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Could not list artifacts: {exc}", type="negative")

    run_select.on_value_change(lambda _: load_artifacts())

    def _artifact(rel_path: str | None) -> ArtifactRef:
        match = next((a for a in state["artifacts"] if a.get("rel_path") == rel_path), None)
        if match is None:
            raise ValueError(f"artifact not found: {rel_path}")
        return ArtifactRef.model_validate(match)

    def _render(result: Any) -> None:
        if result.aligned_ref is not None:
            fig = svc.compare.get_figure(
                result.aligned_ref,
                log_y=bool(state["log_y"]),
                quantity=str(result.metrics.get("quantity", "mole_fraction")),
            )
            plot_container.clear()
            with plot_container:
                ui.plotly(fig).classes("w-full h-96")

        ranking_table.rows = [
            {
                "rank": index,
                "mech": mech_id,
                "n": (result.metrics.get("per_mechanism", {}).get(mech_id, {}).get("overall") or {}).get(
                    "n_species"
                ),
                "log_rmse": (result.metrics.get("per_mechanism", {}).get(mech_id, {}).get("overall") or {}).get(
                    "log_rmse"
                ),
                "r2": (result.metrics.get("per_mechanism", {}).get(mech_id, {}).get("overall") or {}).get("r2"),
                "spearman": (result.metrics.get("per_mechanism", {}).get(mech_id, {}).get("overall") or {}).get(
                    "spearman"
                ),
            }
            for index, mech_id in enumerate(result.metrics.get("ranking") or [], start=1)
        ]
        ranking_table.update()

        metrics_table.rows = [
            {
                "row_id": f"{mech_id}::{species_id}",
                "mech": mech_id,
                "species": species_id,
                "mapping": item.get("mapping_type"),
                "n": item.get("n_points"),
                "log_rmse": item.get("log_rmse"),
                "r2": item.get("r2"),
            }
            for mech_id, payload in (result.metrics.get("per_mechanism") or {}).items()
            for species_id, item in sorted((payload.get("per_species") or {}).items())
        ] or [
            {
                "row_id": f"{item.get('source_id')}::{species_id}",
                "mech": item.get("source_id"),
                "species": species_id,
                "mapping": item.get("mapping_type"),
                "n": item.get("n_points"),
                "log_rmse": item.get("log_rmse"),
                "r2": item.get("r2"),
            }
            for species_id, item in sorted((result.metrics.get("per_species") or {}).items())
        ]
        metrics_table.update()

        provenance_table.rows = [
            {
                "curve_id": p.curve_id,
                "species": f"{p.species_name} ({p.species_key})",
                "channel": p.channel,
                "estimated": "YES" if p.estimated_flag else "no",
                "uncertainty": p.uncertainty_class or "not recorded",
                "reference": p.reference,
                "license": p.license or "not recorded",
            }
            for p in result.pics_provenance
        ]
        provenance_table.update()
        download_button.set_visibility(result.report_ref is not None)

    async def run_compare() -> None:
        try:
            groups = [LumpedGroupSpec.model_validate(x) for x in json.loads(lumped.value or "[]")]
            request = CompareRequest(
                run_id=str(out_run_id.value or "gui_compare"),
                sim_ref=_artifact(sim_select.value),
                exp_ref=_artifact(exp_select.value),
                lumped_groups=groups,
            )
            warning_label.text = "Comparing…"
            result = await run.io_bound(svc.compare.compare, request)
            state["result"] = result
            warning_label.text = " | ".join(result.warnings[:4]) or "done"
            _render(result)
            ui.notify("Comparison finished", type="positive")
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Comparison failed: {exc}", type="negative")

    def _toggle_log() -> None:
        state["log_y"] = bool(log_y.value)
        result = state.get("result")
        if result is not None:
            _render(result)

    log_y.on_value_change(lambda _: _toggle_log())

    def download_report() -> None:
        result = state.get("result")
        if result is None or result.report_ref is None:
            ui.notify("Run a comparison first", type="negative")
            return
        ui.download(str(svc.compare.artifact_path(result.report_ref)))

    refresh_runs()
    with ui.row().classes("gap-4"):
        ui.link("Experiment design", "design")
        ui.link("PICS quantification", "pics")