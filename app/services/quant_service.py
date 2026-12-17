"""PICS lookup, signal inversion and quantified-CSV import.

Inversion supports three explicit modes:

* ``relative_sum`` — normalise inverted signals by their row sum.
* ``internal_standard`` — recover absolute mole fractions from a reference
  species with known composition; the sum normalisation is **not** applied
  again (that would cancel the internal standard).
* ``none`` — keep ``S / (sigma k)``.

Unverified PICS identities stay as ``pics:<species_key>`` and are bridged to
canonical ids later by ``CompareService``.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.algorithms.quantification import interpolate_pics_sigma, invert_mole_fractions
from app.config import AppSettings, PROJECT_ROOT
from app.data.db import PicsDB
from app.data.storage import RunStorage
from app.schemas import (
    ArtifactRef,
    ExperimentCsvImportSpec,
    PicsCurveSummary,
    QuantFromSignalsRequest,
    validate_curve_frame,
)
from app.tools.db_query_tool import get_curve_with_points, search_by_mz, search_by_species, search_species
from app.tools.plotting import build_pics_curves_fig


def _resolve_input(path: str) -> Path:
    candidate = Path(path).expanduser()
    return candidate if candidate.is_absolute() else (PROJECT_ROOT / candidate).resolve()


def _is_synthetic_csv(path: Path) -> bool:
    head = path.read_text(encoding="utf-8", errors="replace").splitlines()[:5]
    return "SYNTHETIC" in "\n".join(head).upper()


class QuantService:
    def __init__(self, settings: AppSettings, storage: RunStorage, db: PicsDB | None = None):
        self.settings = settings
        self.storage = storage
        # A single read-only handle is injected by ServiceContainer; the
        # fallback keeps direct construction (tests, scripts) convenient.
        self.db = db or PicsDB(settings.pics_db_path)

    def _db(self) -> PicsDB:
        return self.db

    def get_pics_manifest(self) -> dict[str, Any]:
        return self._db().get_manifest()

    def search_pics_by_mz(
        self,
        mz: float,
        energy_eV: float | None = None,
        tol_mz: float = 0.1,
        allow_estimated: bool = False,
        include_non_quant: bool = False,
    ) -> list[PicsCurveSummary]:
        return search_by_mz(
            self._db(),
            mz=mz,
            energy_eV=energy_eV,
            tol_mz=tol_mz,
            allow_estimated=allow_estimated,
            include_non_quant=include_non_quant,
        )

    def search_pics_species(self, query: str) -> list[dict[str, Any]]:
        return search_species(self._db(), query)

    def search_pics_species_curves(
        self,
        species_key: str,
        allow_estimated: bool = False,
        include_non_quant: bool = False,
    ) -> list[PicsCurveSummary]:
        return search_by_species(
            self._db(),
            species_key,
            allow_estimated=allow_estimated,
            include_non_quant=include_non_quant,
        )

    def get_pics_curve_plot_data(self, curve_id: str) -> tuple[PicsCurveSummary, np.ndarray, np.ndarray]:
        return get_curve_with_points(self._db(), curve_id)

    def build_pics_figure(self, curve_ids: list[str]):
        curves = [self.get_pics_curve_plot_data(cid) for cid in curve_ids]
        return build_pics_curves_fig(curves)

    def load_exp_frame(self, ref: ArtifactRef):
        return self.storage.read_parquet(ref.model_dump())

    def save_uploaded_csv(self, filename: str, content: bytes) -> Path:
        uploads = self.settings.workspace_dir / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        safe = Path(filename).name or "upload.csv"
        path = uploads / f"{uuid.uuid4().hex[:8]}_{safe}"
        path.write_bytes(content)
        return path

    def import_experiment_csv(
        self,
        run_id: str | None,
        spec: ExperimentCsvImportSpec,
    ) -> ArtifactRef:
        run_id = self.storage.create_run(run_id)
        path = _resolve_input(spec.csv_path)
        if not path.exists():
            raise FileNotFoundError(path)
        synthetic = spec.synthetic_demo if spec.synthetic_demo is not None else _is_synthetic_csv(path)
        frame = pd.read_csv(path, comment="#")
        missing = [c for c in [spec.x_column, *spec.species_columns.values()] if c not in frame.columns]
        if missing:
            raise ValueError(f"CSV missing columns: {missing}")
        source_id = spec.source_id or f"exp_{spec.case_id}"
        x_values = pd.to_numeric(frame[spec.x_column], errors="coerce")
        rows: list[dict[str, Any]] = []
        for species_id, column in spec.species_columns.items():
            values = pd.to_numeric(frame[column], errors="coerce")
            for x_value, value in zip(x_values, values):
                rows.append(
                    {
                        "x_name": spec.x_name,
                        "x_value": float(x_value),
                        "species_id": str(species_id),
                        "species_label": str(column),
                        "mapping_type": "experiment",
                        "mole_fraction": float(value) if pd.notna(value) else np.nan,
                        "source_id": source_id,
                        "pics_curve_id": spec.pics_curve_ids.get(str(species_id)),
                    }
                )
        df = validate_curve_frame(pd.DataFrame.from_records(rows))
        warnings: list[str] = []
        if synthetic:
            warnings.append("experiment CSV is marked SYNTHETIC DEMO DATA")
        missing_curves = [sid for sid in spec.species_columns if not spec.pics_curve_ids.get(str(sid))]
        if missing_curves:
            warnings.append(f"no pics_curve_id recorded for {len(missing_curves)} species")
        ref = self.storage.write_parquet(
            run_id,
            "exp_quant",
            "exp_quant",
            df,
            metadata={
                "case_id": spec.case_id,
                "source_id": source_id,
                "quantity": spec.quantity,
                "provenance_note": spec.provenance_note,
                "n_rows": int(len(df)),
                "synthetic_demo": synthetic,
                "normalization": "none",
                "warnings": warnings,
            },
        )
        return ArtifactRef.model_validate(ref)

    def quantify_from_signals(self, req: QuantFromSignalsRequest) -> ArtifactRef:
        run_id = self.storage.create_run(req.run_id)
        path = _resolve_input(req.signal_csv_path)
        if not path.exists():
            raise FileNotFoundError(path)
        synthetic = _is_synthetic_csv(path)
        frame = pd.read_csv(path, comment="#")
        if req.x_column not in frame.columns:
            raise ValueError(f"signal CSV lacks x_column {req.x_column!r}")
        x_values = pd.to_numeric(frame[req.x_column], errors="coerce").to_numpy(dtype=float)
        if req.energy_column:
            if req.energy_column not in frame.columns:
                raise ValueError(f"signal CSV lacks energy_column {req.energy_column!r}")
            energies = pd.to_numeric(frame[req.energy_column], errors="coerce").to_numpy(dtype=float)
        else:
            energies = np.full(x_values.shape, float(req.photon_energy_eV))

        signal_matrix: dict[str, np.ndarray] = {}
        sigma_values: dict[str, np.ndarray] = {}
        calibration: dict[str, float] = {}
        meta: list[dict[str, Any]] = []
        warnings: list[str] = []
        estimated_ids: list[str] = []
        missing_license: list[str] = []
        reference_key: str | None = None

        for selection in req.selections:
            if selection.signal_column not in frame.columns:
                raise ValueError(f"signal CSV lacks column {selection.signal_column!r}")
            summary, grid_energy, grid_sigma = self.get_pics_curve_plot_data(selection.curve_id)
            if selection.species_key != summary.species_key:
                raise ValueError(
                    f"selection species_key {selection.species_key!r} does not match "
                    f"curve {summary.curve_id!r} species_key {summary.species_key!r}"
                )
            sigma_at = interpolate_pics_sigma(grid_energy, grid_sigma, energies)
            key = f"{selection.species_key}::{selection.curve_id}"
            signal_matrix[key] = pd.to_numeric(
                frame[selection.signal_column], errors="coerce"
            ).to_numpy(dtype=float)
            sigma_values[key] = sigma_at
            calibration[key] = float(selection.calibration_factor)
            if req.reference_species_key == selection.species_key and reference_key is None:
                reference_key = key
            if summary.estimated_flag:
                estimated_ids.append(summary.curve_id)
                warnings.append(f"estimated PICS curve used: {summary.curve_id}")
            if not summary.license:
                missing_license.append(summary.curve_id)
                warnings.append(f"PICS licence metadata missing: {summary.curve_id}")
            invalid = int(np.sum(~np.isfinite(sigma_at)))
            if invalid:
                warnings.append(
                    f"{summary.curve_id}: {invalid}/{len(sigma_at)} energies outside the measured range or missing"
                )
            species_id = (
                f"canonical:{summary.canonical_identity}"
                if summary.canonical_identity and summary.identity_status == "verified"
                else f"pics:{summary.species_key}"
            )
            meta.append(
                {
                    "key": key,
                    "species_id": species_id,
                    "species_label": selection.species_label or summary.species_name,
                    "curve_id": summary.curve_id,
                    "species_key": summary.species_key,
                }
            )

        if req.normalization_mode == "internal_standard" and reference_key is None:
            raise ValueError(
                f"reference species {req.reference_species_key!r} was not found among the selections"
            )

        concentrations = invert_mole_fractions(
            signal_matrix,
            sigma_values,
            calibration,
            normalization_mode=req.normalization_mode,
            reference_key=reference_key,
            reference_mole_fraction=req.reference_mole_fraction,
        )
        if req.normalization_mode == "relative_sum" and req.normalize is False:
            warnings.append("normalization_mode=relative_sum takes precedence over normalize=False")
        if req.normalization_mode == "internal_standard":
            warnings.append(
                "internal_standard mode: mole fractions are absolute; no sum normalisation is applied"
            )

        rows: list[dict[str, Any]] = []
        source_id = f"exp_{req.case_id}"
        for item in meta:
            values = concentrations[item["key"]]
            for x_value, value in zip(x_values, values):
                rows.append(
                    {
                        "x_name": req.x_name,
                        "x_value": float(x_value),
                        "species_id": item["species_id"],
                        "species_label": item["species_label"],
                        "mapping_type": "experiment",
                        "mole_fraction": float(value) if np.isfinite(value) else np.nan,
                        "source_id": source_id,
                        "pics_curve_id": item["curve_id"],
                    }
                )
        df = validate_curve_frame(pd.DataFrame.from_records(rows))
        ref = self.storage.write_parquet(
            run_id,
            "exp_quant",
            "exp_quant",
            df,
            metadata={
                "case_id": req.case_id,
                "source_id": source_id,
                "quantity": "mole_fraction",
                "energy_source": "column" if req.energy_column else "scalar",
                "photon_energy_eV": req.photon_energy_eV,
                "normalization": req.normalization_mode,
                "normalization_mode": req.normalization_mode,
                "reference_species_key": req.reference_species_key,
                "reference_mole_fraction": req.reference_mole_fraction,
                "estimated_curve_ids": sorted(set(estimated_ids)),
                "missing_license_curve_ids": sorted(set(missing_license)),
                "synthetic_demo": synthetic,
                "warnings": list(dict.fromkeys(warnings)),
                "n_rows": int(len(df)),
            },
        )
        return ArtifactRef.model_validate(ref)