"""Mechanism selection and asynchronous simulation orchestration."""

from __future__ import annotations

import traceback
import uuid
from pathlib import Path
from typing import Any

import pandas as pd

from app.config import AppSettings
from app.data.mech_store import MechStore
from app.data.storage import RunStorage
from app.runner import LocalRunner
from app.schemas import (
    ArtifactRef,
    ExpCaseSpec,
    JobRecord,
    MechCandidate,
    SelectionPrefs,
    validate_curve_frame,
)
from app.tools.kinetics_tool import simulate_mechanism_worker
from app.tools.mech_selector import load_species_anchor, resolve_target_identity, select_mechanisms
from app.tools.plotting import build_sim_curves_fig


class DesignService:
    def __init__(
        self,
        settings: AppSettings,
        store: MechStore,
        storage: RunStorage,
        runner: LocalRunner,
    ):
        self.settings = settings
        self.store = store
        self.storage = storage
        self.runner = runner
        self._anchor = load_species_anchor(settings.species_anchor_path)

    def select_mechanisms(
        self,
        case: ExpCaseSpec,
        prefs: SelectionPrefs | None = None,
        *,
        top_k: int | None = None,
    ) -> list[MechCandidate]:
        return select_mechanisms(
            self.store,
            case,
            prefs,
            top_k=top_k,
            anchor_path=self.settings.species_anchor_path,
        )

    def _internal_name(
        self,
        *,
        raw_mech_name: str | None,
        inchikey: str | None,
        smiles: str | None,
        pics_species_key: str | None,
        name: str | None,
        species_names: set[str],
        c2i: dict[str, list[str]],
    ) -> str:
        # Explicit raw names win over canonical mapping: a canonical id can
        # match several lumped mechanism species, while raw names are unique.
        if raw_mech_name:
            if raw_mech_name in species_names:
                return raw_mech_name
            hit = next((n for n in species_names if n.lower() == raw_mech_name.lower()), None)
            if hit:
                return hit
        canonical = inchikey
        entry = None
        if canonical:
            entry = self._anchor["by_id"].get(canonical)
        if entry is None and smiles:
            entry = self._anchor["by_smiles"].get(smiles.strip())
        if entry is None and pics_species_key:
            entry = self._anchor["by_pics"].get(pics_species_key.strip().lower())
        if entry is None and name:
            entry = self._anchor["by_alias"].get(name.strip().lower())
        if entry is not None:
            canonical = str(entry["canonical_id"])
            names = list(c2i.get(canonical, []))
            if len(names) == 1:
                return names[0]
            if len(names) > 1:
                raise ValueError(
                    f"canonical species {canonical} maps to multiple mechanism species "
                    f"{names}; specify raw_mech_name to disambiguate"
                )
        raise ValueError(
            f"cannot resolve species to mechanism: raw={raw_mech_name!r} "
            f"inchikey={inchikey!r} smiles={smiles!r} pics={pics_species_key!r}"
        )

    def _build_payload(self, case: ExpCaseSpec, mech_id: str, run_id: str) -> tuple[dict[str, Any], list[str]]:
        entry = self.store.get_entry(mech_id)
        if entry.get("status") != "ready":
            raise ValueError(f"mechanism is not ready: {mech_id}")
        species_map = self.store.load_species_map(mech_id)
        species_names = self.store.load_species_names(mech_id)
        c2i = species_map.get("canonical_to_internal", {}) or {}
        warnings: list[str] = []

        reactants: list[dict[str, Any]] = []
        for reactant in case.reactants:
            try:
                internal = self._internal_name(
                    raw_mech_name=reactant.raw_mech_name,
                    inchikey=reactant.inchikey,
                    smiles=reactant.smiles,
                    pics_species_key=reactant.pics_species_key,
                    name=reactant.name,
                    species_names=species_names,
                    c2i=c2i,
                )
            except ValueError as exc:
                raise ValueError(f"reactant {reactant.name or reactant.raw_mech_name}: {exc}") from exc
            reactants.append({"name": internal, "mole_fraction": float(reactant.mole_fraction)})

        targets: list[dict[str, Any]] = []
        for target in case.targets:
            canonical, raw, anchor_entry = resolve_target_identity(target, self._anchor)
            label = target.label or target.name or target.raw_mech_name or canonical or "target"
            names: list[str] = []
            species_id: str | None = None
            mapping_type: str | None = None
            if canonical and c2i.get(canonical):
                names = list(c2i[canonical])
                species_id = f"canonical:{canonical}"
                mapping_type = "lumped" if anchor_entry and anchor_entry.get("is_group") else "exact"
            elif raw and raw in species_names:
                names = [raw]
                species_id = f"raw:{raw}"
                mapping_type = "raw_fallback"
            elif raw:
                hit = next((n for n in species_names if n.lower() == raw.lower()), None)
                if hit:
                    names = [hit]
                    species_id = f"raw:{hit}"
                    mapping_type = "raw_fallback"
            if not names or not species_id:
                warnings.append(f"target {label} could not be mapped in {mech_id}; skipped")
                continue
            targets.append(
                {
                    "species_id": species_id,
                    "species_label": label,
                    "mech_names": names,
                    "mapping_type": mapping_type,
                }
            )
        if not targets:
            raise ValueError(f"no target species could be mapped in {mech_id}")

        run_dir = self.storage.run_dir(run_id)
        output_path = run_dir / "tmp" / f"{mech_id}.parquet"
        payload = {
            "mech_id": mech_id,
            "mech_yaml": str(self.store.resolve_mech_yaml(mech_id)),
            "case": {
                "mech_id": mech_id,
                "reactants": reactants,
                "reactor": case.reactor.model_dump(),
                "temperature_K": list(case.temperature_K),
                "pressure_atm": case.pressure_atm,
            },
            "target_specs": targets,
            "sample_points": 50,
            "output_path": str(output_path),
            "run_id": run_id,
            "run_dir": str(run_dir),
            "build_warnings": warnings,
        }
        return payload, warnings

    def submit_simulation(
        self,
        case: ExpCaseSpec,
        mech_ids: list[str],
        run_id: str | None = None,
    ) -> tuple[str, list[JobRecord]]:
        run_id = self.storage.create_run(run_id)
        payloads: list[dict[str, Any]] = []
        failed: list[JobRecord] = []
        for mech_id in mech_ids:
            try:
                payload, _ = self._build_payload(case, mech_id, run_id)
                payloads.append(payload)
            except Exception:
                job_id = f"job_{uuid.uuid4().hex[:12]}"
                record = JobRecord(
                    job_id=job_id,
                    run_id=run_id,
                    status="failed",
                    progress=1.0,
                    result_refs=[],
                    error=traceback.format_exc(),
                )
                self.storage.write_job(run_id, job_id, record.model_dump(mode="json"))
                failed.append(record)
        records = (
            [self.runner.submit(run_id, simulate_mechanism_worker, payload) for payload in payloads]
            if payloads
            else []
        )
        return run_id, [*records, *failed]

    def wait_simulation(self, job_ids: list[str]) -> list[JobRecord]:
        return self.runner.wait_all(job_ids)

    def poll_jobs(self, job_ids: list[str]) -> list[JobRecord]:
        return [self.runner.poll(job_id) for job_id in job_ids]

    def collect_sim_curves(
        self,
        run_id: str,
        job_ids: list[str],
        case: ExpCaseSpec | None = None,
    ) -> ArtifactRef:
        frames: list[pd.DataFrame] = []
        warnings: list[str] = []
        mech_ids: list[str] = []
        for job_id in job_ids:
            record = self.runner.poll(job_id)
            if record.status != "succeeded":
                warnings.append(f"job {job_id} {record.status}: {record.error or ''}")
                continue
            for ref in record.result_refs:
                frame = self.storage.read_parquet(ref.model_dump())
                frames.append(frame)
                mech_ids.append(str(ref.metadata.get("mech_id", ref.artifact_id)))
                warnings.extend(ref.metadata.get("warnings", []))
        if not frames:
            raise RuntimeError("no successful simulation artifacts to collect")
        df = pd.concat(frames, ignore_index=True)
        df = validate_curve_frame(df, check_unique=True)
        if df["x_name"].nunique(dropna=False) != 1:
            raise ValueError(
                "merged simulation table mixes x_name values "
                f"{sorted(df['x_name'].unique())}; run each output mode separately"
            )
        ref = self.storage.write_parquet(
            run_id,
            "sim_curves",
            "sim_curves",
            df,
            metadata={
                "mech_ids": sorted(set(mech_ids)),
                "n_rows": int(len(df)),
                "warnings": list(dict.fromkeys(warnings)),
                "case": case.model_dump(mode="json") if case is not None else None,
                "isothermal": bool(case.reactor.isothermal) if case is not None else None,
            },
        )
        return ArtifactRef.model_validate(ref)

    def run_simulation(
        self,
        case: ExpCaseSpec,
        mech_ids: list[str],
        run_id: str | None = None,
        timeout: float | None = None,
    ) -> tuple[str, ArtifactRef]:
        run_id, jobs = self.submit_simulation(case, mech_ids, run_id)
        # Failed-at-build jobs are terminal; waiting on them is a no-op.
        finished = self.runner.wait_all([j.job_id for j in jobs], timeout=timeout)
        ref = self.collect_sim_curves(run_id, [j.job_id for j in finished], case=case)
        return run_id, ref

    def load_sim_frame(self, ref: ArtifactRef) -> pd.DataFrame:
        return self.storage.read_parquet(ref.model_dump())

    def build_sim_figure(self, ref: ArtifactRef, *, log_y: bool = False):
        frame = self.load_sim_frame(ref)
        return build_sim_curves_fig(frame, log_y=log_y)