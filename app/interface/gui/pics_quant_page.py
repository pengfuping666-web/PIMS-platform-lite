"""PICS lookup, curve overlay and experiment quantification page.

Supports both search modes (m/z and species name/alias), a multi-curve
inversion list with per-curve signal column, calibration factor and an explicit
normalisation mode, plus import of an already-quantified CSV.
"""

from __future__ import annotations

import json
from typing import Any

from nicegui import run, ui

from app.interface.gui import get_services
from app.schemas import (
    ExperimentCsvImportSpec,
    PicsCurveSelection,
    QuantFromSignalsRequest,
)


def _upload_bytes(event: Any) -> bytes:
    content = getattr(event, "content", b"")
    if hasattr(content, "read"):
        return content.read()
    return bytes(content)


def build_pics_quant_page() -> None:
    svc = get_services()
    state: dict[str, Any] = {"summaries": {}, "curve_inputs": {}, "last_ref": None}

    ui.label("PICS lookup and experiment quantification").classes("text-2xl font-bold")
    ui.label(
        "Quantitative safety view by default; estimated curves must be opted into. "
        "Every inverted row keeps its PICS curve id for provenance."
    ).classes("text-sm text-gray-600")

    with ui.card().classes("w-full"):
        with ui.row().classes("items-end gap-3"):
            search_mode = ui.select(["m/z", "species name"], value="m/z", label="Search by").classes("w-40")
            mz = ui.number("m/z", value=56.0, format="%.4g").classes("w-28")
            energy = ui.number("Photon energy [eV]", value=11.5, format="%.4g").classes("w-40")
            tol = ui.number("m/z tolerance", value=0.1, min=0.0, format="%.3g").classes("w-32")
            species_query = ui.input("Species name / alias / formula").classes("w-64")
            allow_estimated = ui.switch("Allow estimated")
            include_non_quant = ui.switch("Include non-quant")
            ui.button("Search curves", on_click=lambda: search())

        def _update_mode() -> None:
            is_mz = search_mode.value == "m/z"
            for widget in (mz, tol):
                widget.set_visibility(is_mz)
            species_query.set_visibility(not is_mz)

        search_mode.on_value_change(lambda _: _update_mode())
        _update_mode()

        result_table = ui.table(
            columns=[
                {"name": "curve_id", "label": "curve_id", "field": "curve_id", "align": "left"},
                {"name": "species", "label": "species", "field": "species", "align": "left"},
                {"name": "channel", "label": "channel", "field": "channel", "align": "left"},
                {"name": "energy", "label": "energy [eV]", "field": "energy", "align": "left"},
                {"name": "absolute", "label": "abs/rel", "field": "absolute", "align": "left"},
                {"name": "estimated", "label": "estimated", "field": "estimated", "align": "left"},
                {"name": "uncertainty", "label": "uncertainty", "field": "uncertainty", "align": "left"},
                {"name": "reference", "label": "reference", "field": "reference", "align": "left"},
            ],
            rows=[],
            row_key="curve_id",
        ).classes("w-full text-xs")
        curve_select = ui.select(options=[], multiple=True, label="Curves to overlay / quantify").classes("w-full")
        with ui.row().classes("items-center gap-2"):
            ui.button("Plot selected curves", on_click=lambda: plot_curves())
            search_status = ui.label("").classes("text-sm")

    plot_container = ui.column().classes("w-full")

    with ui.row().classes("w-full gap-4 items-start"):
        with ui.card().classes("w-1/2"):
            ui.label("Quantify raw signals").classes("font-semibold")
            run_id = ui.input("Run ID", value="gui_quant").classes("w-full")
            signal_path = ui.input(
                "Signal CSV path", value="examples/exp_data_demo_pics.csv"
            ).classes("w-full")
            with ui.row().classes("items-end gap-2"):
                x_column = ui.input("x column", value="T_K").classes("w-32")
                energy_column = ui.input("Energy column (optional)").classes("w-48")
                photon_energy = ui.number("Energy [eV]", value=11.5, format="%.4g").classes("w-32")
            normalization = ui.select(
                ["relative_sum", "internal_standard", "none"],
                value="relative_sum",
                label="Normalization mode",
            ).classes("w-56")
            with ui.row().classes("items-end gap-2"):
                reference_key = ui.input("Reference species key (internal standard)").classes("w-64")
                reference_x = ui.number("Reference mole fraction", value=None, format="%.6g").classes("w-56")
            curve_config = ui.column().classes("w-full gap-1")
            ui.button("Run quantification", on_click=lambda: quantify())

        with ui.card().classes("w-1/2"):
            ui.label("Import already-quantified CSV").classes("font-semibold")
            import_run = ui.input("Run ID", value="gui_import").classes("w-full")
            import_case = ui.input("Case ID", value="imported_case").classes("w-full")
            import_path = ui.input("CSV path (or upload below)").classes("w-full")
            with ui.row().classes("items-end gap-2"):
                import_x = ui.input("x column", value="T_K").classes("w-32")
                import_quantity = ui.select(
                    ["mole_fraction", "relative_ion_signal"], value="mole_fraction", label="Quantity"
                ).classes("w-56")
            import_mapping = ui.textarea(
                "species_id -> column (JSON)",
                value='{"canonical:VNWKTOKETHGBQD-UHFFFAOYSA-N": "CH4"}',
            ).props("rows=4").classes("w-full font-mono text-xs")
            upload_state: dict[str, str] = {}

            def _on_upload(event: Any) -> None:
                path = svc.quant.save_uploaded_csv(getattr(event, "name", "upload.csv"), _upload_bytes(event))
                upload_state["path"] = str(path)
                import_path.value = str(path)
                ui.notify(f"Uploaded {path.name}", type="positive")

            ui.upload(on_upload=_on_upload, auto_upload=True).classes("w-full")
            ui.button("Import quantified CSV", on_click=lambda: import_csv())
            import_status = ui.label("").classes("text-sm")

    result_container = ui.column().classes("w-full")

    def _row(summary: Any) -> dict[str, Any]:
        return {
            "curve_id": summary.curve_id,
            "species": f"{summary.species_name} ({summary.species_key})",
            "channel": summary.channel,
            "energy": f"{summary.energy_min_eV or float('nan'):.2f}–{summary.energy_max_eV or float('nan'):.2f}",
            "absolute": summary.absolute_or_relative,
            "estimated": "YES" if summary.estimated_flag else "no",
            "uncertainty": summary.uncertainty_class or "not recorded",
            "reference": summary.reference,
        }

    async def search() -> None:
        try:
            search_status.text = "Searching…"
            if search_mode.value == "m/z":
                rows = await run.io_bound(
                    svc.quant.search_pics_by_mz,
                    float(mz.value),
                    float(energy.value) if energy.value is not None else None,
                    float(tol.value or 0.1),
                    bool(allow_estimated.value),
                    bool(include_non_quant.value),
                )
                summaries = rows
            else:
                species_rows = await run.io_bound(svc.quant.search_pics_species, str(species_query.value or ""))
                summaries = []
                for item in species_rows:
                    summaries.extend(
                        await run.io_bound(
                            svc.quant.search_pics_species_curves,
                            str(item["species_key"]),
                            bool(allow_estimated.value),
                            bool(include_non_quant.value),
                        )
                    )
                if energy.value is not None:
                    target_energy = float(energy.value)
                    summaries = [
                        summary
                        for summary in summaries
                        if summary.energy_min_eV is not None
                        and summary.energy_max_eV is not None
                        and summary.energy_min_eV <= target_energy <= summary.energy_max_eV
                    ]
            state["summaries"] = {s.curve_id: s for s in summaries}
            result_table.rows = [_row(s) for s in summaries]
            result_table.update()
            curve_select.options = [s.curve_id for s in summaries]
            curve_select.value = [s.curve_id for s in summaries[: min(3, len(summaries))]]
            curve_select.update()
            rebuild_config()
            search_status.text = f"{len(summaries)} curves"
        except Exception as exc:  # noqa: BLE001
            search_status.text = f"Search failed: {exc}"
            ui.notify(f"Search failed: {exc}", type="negative")

    def rebuild_config() -> None:
        curve_config.clear()
        state["curve_inputs"] = {}
        with curve_config:
            for curve_id in list(curve_select.value or []):
                summary = state["summaries"].get(curve_id)
                if summary is None:
                    continue
                with ui.row().classes("items-end gap-2 w-full"):
                    ui.label(curve_id).classes("text-xs w-48")
                    column = ui.input("signal column", value=f"sig_{summary.species_key}").classes("w-40")
                    factor = ui.number("k", value=1.0, format="%.4g").classes("w-24")
                    label = ui.input("label", value=summary.species_name).classes("w-40")
                state["curve_inputs"][curve_id] = {
                    "summary": summary,
                    "column": column,
                    "factor": factor,
                    "label": label,
                }

    curve_select.on_value_change(lambda _: rebuild_config())

    async def plot_curves() -> None:
        try:
            ids = list(curve_select.value or [])
            if not ids:
                raise ValueError("select at least one curve")
            fig = await run.io_bound(svc.quant.build_pics_figure, ids)
            plot_container.clear()
            with plot_container:
                ui.plotly(fig).classes("w-full h-96")
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Plot failed: {exc}", type="negative")

    async def quantify() -> None:
        try:
            selections = []
            for curve_id, cfg in state["curve_inputs"].items():
                summary = cfg["summary"]
                selections.append(
                    PicsCurveSelection(
                        species_key=summary.species_key,
                        curve_id=curve_id,
                        signal_column=str(cfg["column"].value),
                        calibration_factor=float(cfg["factor"].value or 1.0),
                        species_label=str(cfg["label"].value or summary.species_name),
                    )
                )
            if not selections:
                raise ValueError("search and select curves first")
            req = QuantFromSignalsRequest(
                run_id=str(run_id.value or "gui_quant"),
                case_id="gui_quant",
                signal_csv_path=str(signal_path.value),
                x_column=str(x_column.value),
                photon_energy_eV=float(photon_energy.value) if photon_energy.value is not None else None,
                energy_column=str(energy_column.value) if energy_column.value else None,
                reference_species_key=str(reference_key.value) if reference_key.value else None,
                reference_mole_fraction=float(reference_x.value) if reference_x.value else None,
                normalization_mode=str(normalization.value),
                selections=selections,
            )
            ref = await run.io_bound(svc.quant.quantify_from_signals, req)
            state["last_ref"] = ref
            frame = await run.io_bound(svc.quant.load_exp_frame, ref)
            preview = []
            for record in frame.head(30).to_dict("records"):
                record["row_id"] = f"{record['species_id']}::{record['x_value']}"
                preview.append(record)
            result_container.clear()
            with result_container:
                ui.label(
                    f"Quantified {len(frame)} rows; normalization={ref.metadata.get('normalization')}"
                ).classes("text-sm")
                columns = [{"name": "row_id", "label": "row", "field": "row_id", "align": "left"}]
                columns += [
                    {"name": c, "label": c, "field": c, "align": "left"} for c in frame.columns
                ]
                ui.table(columns=columns, rows=preview, row_key="row_id").classes("w-full text-xs")
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Quantification failed: {exc}", type="negative")

    async def import_csv() -> None:
        try:
            mapping = json.loads(import_mapping.value or "{}")
            spec = ExperimentCsvImportSpec(
                case_id=str(import_case.value or "imported_case"),
                csv_path=str(import_path.value),
                x_column=str(import_x.value),
                quantity=str(import_quantity.value),
                species_columns={str(k): str(v) for k, v in mapping.items()},
            )
            ref = await run.io_bound(svc.quant.import_experiment_csv, str(import_run.value or "gui_import"), spec)
            import_status.text = f"imported {ref.rel_path} ({ref.metadata.get('n_rows')} rows)"
            ui.notify("CSV imported", type="positive")
        except Exception as exc:  # noqa: BLE001
            import_status.text = f"Import failed: {exc}"
            ui.notify(f"Import failed: {exc}", type="negative")

    with ui.row().classes("gap-4 mt-4"):
        ui.link("Experiment design", "design")
        ui.link("Compare & report", "compare")

    rebuild_config()