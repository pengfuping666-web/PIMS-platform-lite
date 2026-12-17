"""Experiment design, mechanism screening and asynchronous simulation."""

from __future__ import annotations

from typing import Any

import yaml
from nicegui import run, ui

from app.config import PROJECT_ROOT
from app.interface.gui import get_services
from app.schemas import ExpCaseSpec, ReactorSpec, SelectionPrefs


def build_design_page() -> None:
    svc = get_services()
    default_case_path = PROJECT_ROOT / "examples" / "exp_case_demo.yaml"
    default_yaml = default_case_path.read_text(encoding="utf-8") if default_case_path.exists() else ""
    state: dict[str, Any] = {"candidates": [], "job_ids": [], "spec": None, "timer": None, "sim_ref": None}

    ui.label("Experiment design and simulation").classes("text-2xl font-bold")
    ui.label(
        "Edit the case YAML, screen mechanisms with the two-stage funnel, then run the selected "
        "mechanisms in a lazy spawn process pool."
    ).classes("text-sm text-gray-600")

    with ui.row().classes("w-full gap-4 items-start"):
        with ui.card().classes("w-2/5"):
            ui.label("Case YAML").classes("font-semibold")
            case_editor = ui.textarea(value=default_yaml).props("rows=22").classes("w-full font-mono text-xs")
            with ui.row().classes("items-center gap-2"):
                ui.button("Load YAML", on_click=lambda: load_case())
                ui.button("Select mechanisms", on_click=lambda: select_mechanisms())
            run_id_input = ui.input("Run ID (optional)").classes("w-full")
            with ui.row().classes("items-center gap-2"):
                top_k_input = ui.number("Top K", value=3, min=1, max=20, precision=0).classes("w-24")
                max_species_input = ui.number("Max species", value=1500, min=1, precision=0).classes("w-32")
            allow_lumped = ui.switch("Allow lumped groups", value=True)
            allow_unknown = ui.switch("Allow unknown metadata", value=True)
            status = ui.label("").classes("text-sm")

        with ui.card().classes("w-3/5"):
            ui.label("Reactor fields").classes("font-semibold")
            type_select = ui.select(
                ["PFR_0D_approx", "PFR_1D", "JSR", "Batch"],
                value="PFR_0D_approx",
                label="Reactor type",
            ).classes("w-64")
            isothermal = ui.switch("Isothermal (Cantera energy=off)", value=True)
            output_mode = ui.select(
                ["outlet", "time_series"], value="outlet", label="0-D output mode"
            ).classes("w-64")
            tau = ui.number("Residence time [s]", value=2.0, min=1e-9, format="%.4g").classes("w-48")
            mass_flow = ui.number("Mass flow [kg/s]", value=1e-4, min=1e-12, format="%.4g").classes("w-48")
            area = ui.number("Area [m²]", value=1e-4, min=1e-12, format="%.4g").classes("w-48")
            length = ui.number("Length [m]", value=0.05, min=1e-9, format="%.4g").classes("w-48")
            temperature = ui.input(
                "Temperature sweep [K], comma separated", value="900, 1000, 1100, 1200"
            ).classes("w-full")
            pressure = ui.number("Pressure [atm]", value=1.0, min=1e-6, format="%.4g").classes("w-40")

            def _update_visibility() -> None:
                is_pfr1d = type_select.value == "PFR_1D"
                tau.set_visibility(not is_pfr1d)
                for widget in (mass_flow, area, length):
                    widget.set_visibility(is_pfr1d)
                output_mode.set_visibility(str(type_select.value) in ("PFR_0D_approx", "Batch"))

            type_select.on_value_change(lambda _: _update_visibility())
            _update_visibility()
            ui.separator()
            candidate_table = ui.table(
                columns=[
                    {"name": "mech_id", "label": "mechanism", "field": "mech_id", "align": "left"},
                    {"name": "score", "label": "score", "field": "score", "align": "left"},
                    {"name": "coverage", "label": "coverage", "field": "coverage", "align": "left"},
                    {"name": "fuel", "label": "fuel", "field": "fuel", "align": "left"},
                    {"name": "n_species", "label": "species", "field": "n_species", "align": "left"},
                ],
                rows=[],
                row_key="mech_id",
            ).classes("w-full text-xs")
            mech_select = ui.select(options=[], multiple=True, label="Mechanisms to run").classes("w-full")
            with ui.row().classes("items-center gap-2"):
                ui.button("Run selected mechanisms", on_click=lambda: run_simulation())
                log_y = ui.switch("Log Y", value=True)

    plot_container = ui.column().classes("w-full")

    def _set_case_fields(case: ExpCaseSpec) -> None:
        type_select.value = case.reactor.type
        isothermal.value = case.reactor.isothermal
        output_mode.value = case.reactor.output_mode
        tau.value = case.reactor.residence_time_s or 2.0
        mass_flow.value = case.reactor.mass_flow_kg_s or 1e-4
        area.value = case.reactor.area_m2 or 1e-4
        length.value = case.reactor.length_m or 0.05
        temperature.value = ", ".join(str(t) for t in case.temperature_K)
        pressure.value = case.pressure_atm
        top_k_input.value = case.top_k
        max_species_input.value = case.max_species or 1500
        allow_lumped.value = case.allow_lumped
        allow_unknown.value = case.allow_unknown_metadata
        _update_visibility()

    def _current_spec() -> ExpCaseSpec:
        payload = yaml.safe_load(case_editor.value or "")
        spec = ExpCaseSpec.model_validate(payload)
        reactor_type = str(type_select.value)
        kwargs: dict[str, Any] = {
            "type": reactor_type,
            "isothermal": bool(isothermal.value),
            "output_mode": str(output_mode.value or "outlet"),
        }
        if reactor_type == "PFR_1D":
            kwargs.update(
                mass_flow_kg_s=float(mass_flow.value or 0),
                area_m2=float(area.value or 0),
                length_m=float(length.value or 0),
            )
            residence = spec.reactor.residence_time_s
            if residence is not None:
                kwargs["residence_time_s"] = residence
        else:
            kwargs["residence_time_s"] = float(tau.value or 0)
        values = [float(part) for part in str(temperature.value).replace(";", ",").split(",") if part.strip()]
        reactor = ReactorSpec(**kwargs)
        return spec.model_copy(
            update={
                "reactor": reactor,
                "temperature_K": values or spec.temperature_K,
                "pressure_atm": float(pressure.value or 1.0),
                "top_k": int(top_k_input.value or 3),
                "max_species": int(max_species_input.value) if max_species_input.value else None,
                "allow_lumped": bool(allow_lumped.value),
                "allow_unknown_metadata": bool(allow_unknown.value),
            }
        )

    def load_case() -> None:
        try:
            _set_case_fields(ExpCaseSpec.model_validate(yaml.safe_load(case_editor.value or "")))
            status.text = "YAML loaded"
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Could not load YAML: {exc}", type="negative")

    async def select_mechanisms() -> None:
        try:
            spec = _current_spec()
            prefs = SelectionPrefs(
                top_k=int(top_k_input.value or 3),
                max_species=int(max_species_input.value) if max_species_input.value else None,
                allow_lumped=bool(allow_lumped.value),
                allow_unknown_metadata=bool(allow_unknown.value),
            )
            status.text = "Screening mechanisms…"
            candidates = await run.io_bound(svc.design.select_mechanisms, spec, prefs)
            state["candidates"] = candidates
            candidate_table.rows = [
                {
                    "mech_id": c.mech_id,
                    "score": round(c.score, 4),
                    "coverage": round(c.coverage, 3),
                    "fuel": c.fuel_score,
                    "n_species": c.registry.n_species,
                }
                for c in candidates
            ]
            candidate_table.update()
            options = [c.mech_id for c in candidates]
            mech_select.options = options
            mech_select.value = options[: min(2, len(options))]
            mech_select.update()
            status.text = f"{len(candidates)} candidates"
        except Exception as exc:  # noqa: BLE001
            status.text = f"Selection failed: {exc}"
            ui.notify(f"Selection failed: {exc}", type="negative")

    async def run_simulation() -> None:
        try:
            spec = _current_spec()
            mech_ids = list(mech_select.value or [])
            if not mech_ids:
                raise ValueError("select at least one mechanism")
            status.text = "Submitting simulations…"
            out_run, jobs = await run.io_bound(
                svc.design.submit_simulation, spec, mech_ids, run_id_input.value or None
            )
            state.update(
                {
                    "spec": spec,
                    "job_ids": [j.job_id for j in jobs],
                    "run_id": out_run,
                }
            )
            status.text = f"run {out_run}: {len(jobs)} job(s) queued"
            if state.get("timer") is not None:
                state["timer"].active = False
            state["timer"] = ui.timer(1.0, poll_jobs)
        except Exception as exc:  # noqa: BLE001
            status.text = f"Simulation failed: {exc}"
            ui.notify(f"Simulation failed: {exc}", type="negative")

    async def poll_jobs() -> None:
        job_ids = list(state.get("job_ids") or [])
        if not job_ids:
            return
        records = await run.io_bound(svc.design.poll_jobs, job_ids)
        terminal = {"succeeded", "failed"}
        if not all(record.status in terminal for record in records):
            status.text = "running: " + ", ".join(f"{r.job_id}={r.status}" for r in records)
            return
        timer = state.get("timer")
        if timer is not None:
            timer.active = False
        failed = [r for r in records if r.status != "succeeded"]
        try:
            spec = state["spec"]
            ref = await run.io_bound(
                svc.design.collect_sim_curves, state["run_id"], job_ids, spec
            )
            state["sim_ref"] = ref
            fig = await run.io_bound(svc.design.build_sim_figure, ref, log_y=bool(log_y.value))
            plot_container.clear()
            with plot_container:
                ui.plotly(fig).classes("w-full h-96")
            status.text = (
                f"run {state['run_id']} complete; {len(records) - len(failed)} succeeded"
                + (f"; {len(failed)} failed" if failed else "")
            )
            for record in failed:
                ui.notify((record.error or "job failed").splitlines()[-1], type="negative")
        except Exception as exc:  # noqa: BLE001
            status.text = f"Collection failed: {exc}"
            ui.notify(f"Collection failed: {exc}", type="negative")

    async def redraw_log_y() -> None:
        ref = state.get("sim_ref")
        if ref is None:
            return
        try:
            fig = await run.io_bound(svc.design.build_sim_figure, ref, log_y=bool(log_y.value))
            plot_container.clear()
            with plot_container:
                ui.plotly(fig).classes("w-full h-96")
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Could not redraw: {exc}", type="negative")

    log_y.on_value_change(lambda _: redraw_log_y())

    with ui.row().classes("gap-4 mt-4"):
        ui.link("PICS quantification", "pics")
        ui.link("Compare & report", "compare")

    load_case()