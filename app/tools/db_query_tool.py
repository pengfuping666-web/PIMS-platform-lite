"""PICS business queries and result ranking."""

from __future__ import annotations

from typing import Any

import numpy as np

from app.data.db import PicsDB
from app.schemas import PicsCurveSummary


def _summary(row: dict[str, Any]) -> PicsCurveSummary:
    return PicsCurveSummary(
        curve_id=str(row["curve_id"]),
        dataset=str(row["dataset"]),
        species_key=str(row["species_key"]),
        species_name=str(row.get("species_name") or row.get("name") or row["species_key"]),
        formula=str(row.get("formula") or ""),
        canonical_identity=row.get("canonical_identity"),
        identity_status=row.get("identity_status"),
        process_type=str(row["process_type"]),
        channel=str(row["channel"]),
        mz_value=float(row["mz_value"]) if row.get("mz_value") is not None else None,
        absolute_or_relative=str(row["absolute_or_relative"]),
        estimated_flag=bool(int(row.get("estimated_flag") or 0)),
        energy_min_eV=float(row["energy_min_eV"]) if row.get("energy_min_eV") is not None else None,
        energy_max_eV=float(row["energy_max_eV"]) if row.get("energy_max_eV") is not None else None,
        uncertainty_class=row.get("uncertainty_class"),
        reference=str(row.get("reference") or "not recorded"),
        license=row.get("license"),
        point_count=int(row.get("point_count") or 0),
        source_uri=row.get("source_uri"),
    )


def search_by_mz(
    db: PicsDB,
    mz: float,
    energy_eV: float | None = None,
    tol_mz: float = 0.1,
    allow_estimated: bool = False,
    include_non_quant: bool = False,
) -> list[PicsCurveSummary]:
    rows = db.query_curves_by_mz(
        mz=mz,
        energy_eV=energy_eV,
        tol_mz=tol_mz,
        allow_estimated=allow_estimated,
        include_non_quant=include_non_quant,
    )
    return [_summary(r) for r in rows]


def search_by_species(
    db: PicsDB,
    species_key: str,
    allow_estimated: bool = False,
    include_non_quant: bool = False,
) -> list[PicsCurveSummary]:
    rows = db.query_curves_by_species(
        species_key,
        allow_estimated=allow_estimated,
        include_non_quant=include_non_quant,
    )
    return [_summary(r) for r in rows]


def search_species(db: PicsDB, query: str) -> list[dict[str, Any]]:
    rows = db.query_species_by_text(query)
    out = []
    for row in rows:
        item = dict(row)
        aliases = item.get("aliases")
        item["aliases"] = [a.strip() for a in aliases.split("|")] if aliases else []
        out.append(item)
    return out


def get_curve_summaries(db: PicsDB, curve_ids: list[str]) -> list[PicsCurveSummary]:
    return [_summary(row) for row in db.get_curves_by_ids(curve_ids)]


def get_curve_with_points(
    db: PicsDB,
    curve_id: str,
) -> tuple[PicsCurveSummary, np.ndarray, np.ndarray]:
    rows = db.get_curves_by_ids([curve_id])
    if not rows:
        raise KeyError(f"unknown curve_id: {curve_id}")
    summary = _summary(rows[0])
    points = db.get_curve_points(curve_id, valid_only=True)

    by_energy: dict[float, list[float]] = {}
    for point in points:
        energy = point.get("energy_eV")
        if energy is None:
            continue
        energy = float(energy)
        sigma = point.get("sigma_mb")
        value = np.nan if sigma is None else float(sigma)
        by_energy.setdefault(energy, []).append(value)
    if not by_energy:
        return summary, np.array([], dtype=float), np.array([], dtype=float)

    energies = np.array(sorted(by_energy), dtype=float)
    sigmas = np.array(
        [np.nanmean(np.array(by_energy[e], dtype=float)) if len(by_energy[e]) > 1 else by_energy[e][0]
         for e in energies],
        dtype=float,
    )
    return summary, energies, sigmas