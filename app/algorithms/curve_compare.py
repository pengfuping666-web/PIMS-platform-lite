"""Pure curve aggregation, alignment and metric functions.

The alignment direction is a hard rule: **simulation curves are interpolated
onto the experiment sampling points**.  The experiment x grid is never
densified onto the simulation grid (that would fabricate comparison points).
Values outside the simulated range are ``NaN``; nothing is extrapolated.

All alignment and metric products are grouped by ``(source_id, species_id)``
so that a multi-mechanism comparison keeps every mechanism's curves separate.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

ALIGNED_COLUMNS: tuple[str, ...] = (
    "source_id",
    "x_name",
    "x_value",
    "species_id",
    "species_label",
    "mole_fraction_sim",
    "mole_fraction_exp",
    "pics_curve_id",
    "sim_mapping_type",
    "exp_mapping_type",
    "mapping_type",
)


def _interp_no_extrap(target: np.ndarray, source_x: np.ndarray, source_y: np.ndarray) -> np.ndarray:
    """Linear interpolation with ``NaN`` outside the source range."""

    target = np.asarray(target, dtype=float)
    x = np.asarray(source_x, dtype=float)
    y = np.asarray(source_y, dtype=float)
    mask = np.isfinite(x)
    x, y = x[mask], y[mask]
    if x.size == 0:
        return np.full(target.shape, np.nan)
    order = np.argsort(x, kind="mergesort")
    x, y = x[order], y[order]
    if x.size > 1 and np.any(np.diff(x) == 0):
        frame = pd.DataFrame({"x": x, "y": y}).groupby("x", as_index=False)["y"].mean()
        x = frame["x"].to_numpy(dtype=float)
        y = frame["y"].to_numpy(dtype=float)
    if x.size < 2:
        out = np.full(target.shape, np.nan)
        exact = np.isclose(target[:, None], x[None, :])
        for i, j in zip(*np.where(exact)):
            out[i] = y[j]
        return out
    return np.interp(target, x, y, left=np.nan, right=np.nan)


def aggregate_lumped_experiment(exp_df: pd.DataFrame, lumped_groups: list[dict]) -> pd.DataFrame:
    """Replace experiment isomer rows with one virtual ``lumped_sum`` row.

    Component summation uses ``sum(min_count=1)``: if every component is
    missing at a point the result stays ``NaN`` and never becomes ``0.0``.
    Each virtual row keeps every participating ``pics_curve_id`` (semicolon
    separated) so metrics and the report stay traceable.
    """

    required = {
        "x_name",
        "x_value",
        "species_id",
        "species_label",
        "mapping_type",
        "mole_fraction",
        "source_id",
        "pics_curve_id",
    }
    missing = required - set(exp_df.columns)
    if missing:
        raise ValueError(f"exp_df missing columns: {sorted(missing)}")

    base = exp_df.copy()
    warnings: list[str] = []
    lumped_curve_ids: dict[str, list[str]] = {}
    virtual_rows: list[dict[str, Any]] = []
    consumed: set[str] = set()

    for group in lumped_groups:
        label = str(group["group_label"])
        sim_id = str(group["sim_species_id"])
        ids = [str(x) for x in group["exp_species_ids"]]
        consumed.update(ids)
        subset = base[base["species_id"].astype(str).isin(ids)]
        if subset.empty:
            warnings.append(f"lumped group {label}: none of {ids} present in experiment")
            continue
        subset = subset.copy()
        subset["mole_fraction"] = pd.to_numeric(subset["mole_fraction"], errors="coerce")
        grouped = subset.groupby(["x_name", "x_value"], dropna=False, sort=True)
        sums = grouped["mole_fraction"].sum(min_count=1)
        counts = grouped["mole_fraction"].count()
        for (x_name, x_value), count in counts.items():
            count = int(count)
            if count < len(ids):
                warnings.append(
                    f"lumped group {label} at {x_name}={x_value}: only {count}/{len(ids)} components measured"
                )
        curve_ids = sorted(
            {str(v) for v in subset["pics_curve_id"].dropna().tolist() if str(v).strip()}
        )
        lumped_curve_ids[label] = curve_ids
        sources = sorted({str(v) for v in subset["source_id"].dropna().tolist() if str(v).strip()})
        for (x_name, x_value), value in sums.items():
            virtual_rows.append(
                {
                    "x_name": str(x_name),
                    "x_value": float(x_value),
                    "species_id": sim_id,
                    "species_label": f"{label} [lumped_sum]",
                    "mapping_type": "lumped_sum",
                    "mole_fraction": float(value) if pd.notna(value) else np.nan,
                    "source_id": "+".join(sources) if sources else "lumped_sum",
                    "pics_curve_id": ";".join(curve_ids) if curve_ids else None,
                }
            )

    kept = base[~base["species_id"].astype(str).isin(consumed)].copy()
    if virtual_rows:
        out = pd.concat([kept, pd.DataFrame.from_records(virtual_rows)], ignore_index=True)
    else:
        out = kept
    out.attrs["warnings"] = warnings
    out.attrs["lumped_curve_ids"] = lumped_curve_ids
    return out


def apply_species_bridge(exp_df: pd.DataFrame, bridge: Mapping[str, str]) -> pd.DataFrame:
    """Map experiment species ids (for example ``pics:C4H8``) to canonical ids.

    The original id is retained in ``orig_species_id`` for provenance.
    """

    out = exp_df.copy()
    out["orig_species_id"] = out["species_id"]
    out["species_id"] = out["species_id"].map(lambda value: bridge.get(str(value), str(value)))
    out["bridge_applied"] = out["orig_species_id"] != out["species_id"]
    return out


def _empty_aligned() -> pd.DataFrame:
    return pd.DataFrame({column: pd.Series(dtype="object") for column in ALIGNED_COLUMNS})


def align_curves(
    sim_df: pd.DataFrame,
    exp_df: pd.DataFrame,
    species_ids: Sequence[str] | None = None,
) -> pd.DataFrame:
    """Align each mechanism's simulation onto the experiment sampling points.

    Grouping is ``(source_id, species_id)`` on the simulation side, so every
    mechanism produces its own curve set.  The returned table keeps
    ``source_id`` (mechanism id), ``sim_mapping_type``, ``exp_mapping_type``,
    ``mapping_type`` and ``pics_curve_id``.
    """

    if sim_df.empty or exp_df.empty:
        out = _empty_aligned()
        out.attrs["warnings"] = ["no simulation or experiment rows to align"]
        return out

    warnings: list[str] = []
    sim = sim_df.copy()
    exp = exp_df.copy()
    sim["species_id"] = sim["species_id"].astype(str)
    exp["species_id"] = exp["species_id"].astype(str)

    sim_species = set(sim["species_id"])
    exp_species = set(exp["species_id"])
    common = sim_species & exp_species
    if species_ids is not None:
        selected = [str(s) for s in species_ids]
        missing_sim = sorted(set(selected) - sim_species)
        missing_exp = sorted(set(selected) - exp_species)
        if missing_sim:
            warnings.append(f"species missing in simulation: {missing_sim}")
        if missing_exp:
            warnings.append(f"species missing in experiment: {missing_exp}")
        common = common & set(selected)
    if not common:
        warnings.append("no common species between simulation and experiment")
        out = _empty_aligned()
        out.attrs["warnings"] = warnings
        return out

    exp_sources = sorted({str(v) for v in exp["source_id"].dropna()})
    if len(exp_sources) > 1:
        warnings.append(f"experiment has multiple source_id values {exp_sources}; rows are pooled per species")

    sim_sources = sorted({str(v) for v in sim["source_id"].dropna()}) or ["simulation"]
    records: list[dict[str, Any]] = []

    for sim_source in sim_sources:
        sim_src = sim[sim["source_id"].astype(str) == sim_source]
        for species_id in sorted(common):
            sim_group = sim_src[sim_src["species_id"] == species_id].copy()
            exp_group = exp[exp["species_id"] == species_id].copy()
            if sim_group.empty or exp_group.empty:
                continue
            sim_group["x_value"] = pd.to_numeric(sim_group["x_value"], errors="coerce")
            exp_group["x_value"] = pd.to_numeric(exp_group["x_value"], errors="coerce")
            sim_group = sim_group.dropna(subset=["x_value"]).sort_values("x_value")
            exp_group = exp_group.dropna(subset=["x_value"]).sort_values("x_value")
            if sim_group.empty or exp_group.empty:
                continue

            sim_x_names = set(sim_group["x_name"].astype(str))
            exp_x_names = set(exp_group["x_name"].astype(str))
            if sim_x_names != exp_x_names or len(sim_x_names) != 1:
                warnings.append(
                    f"x_name mismatch for {species_id}: sim={sorted(sim_x_names)} exp={sorted(exp_x_names)}"
                )
                continue
            x_name = str(exp_group["x_name"].iloc[0])

            if exp_group["x_value"].duplicated().any():
                warnings.append(
                    f"{sim_source}/{species_id}: duplicate experiment x values were averaged"
                )
                exp_group = (
                    exp_group.groupby("x_value", as_index=False)["mole_fraction"].mean()
                    .assign(
                        x_name=x_name,
                        species_id=species_id,
                        species_label=str(exp_group["species_label"].iloc[0]),
                        mapping_type=str(exp_group["mapping_type"].iloc[0]),
                        source_id="+".join(sorted({str(v) for v in exp_group["source_id"].dropna()})),
                        pics_curve_id=";".join(
                            sorted(
                                {
                                    str(v)
                                    for v in exp_group["pics_curve_id"].dropna()
                                    if str(v).strip()
                                }
                            )
                        )
                        or None,
                    )
                )

            sim_y = pd.to_numeric(sim_group["mole_fraction"], errors="coerce").to_numpy(dtype=float)
            exp_x = exp_group["x_value"].to_numpy(dtype=float)
            exp_y = pd.to_numeric(exp_group["mole_fraction"], errors="coerce").to_numpy(dtype=float)
            sim_at_exp = _interp_no_extrap(exp_x, sim_group["x_value"].to_numpy(dtype=float), sim_y)
            if np.all(~np.isfinite(sim_at_exp)):
                warnings.append(
                    f"{sim_source}/{species_id}: no experiment point falls inside the simulated x range"
                )

            sim_map = str(sim_group["mapping_type"].iloc[0]) if "mapping_type" in sim_group else "exact"
            exp_map = (
                str(exp_group["mapping_type"].iloc[0]) if "mapping_type" in exp_group else "experiment"
            )
            mapping_type = "lumped_sum" if exp_map == "lumped_sum" else sim_map
            label = (
                str(sim_group["species_label"].iloc[0])
                if "species_label" in sim_group
                else str(species_id)
            )
            curve_ids = sorted(
                {
                    str(v)
                    for v in exp_group["pics_curve_id"].dropna().tolist()
                    if str(v).strip()
                }
            )
            curve_id = ";".join(curve_ids) if curve_ids else None

            for x_value, sim_value, exp_value in zip(exp_x, sim_at_exp, exp_y):
                records.append(
                    {
                        "source_id": sim_source,
                        "x_name": x_name,
                        "x_value": float(x_value),
                        "species_id": species_id,
                        "species_label": label,
                        "mole_fraction_sim": float(sim_value) if np.isfinite(sim_value) else np.nan,
                        "mole_fraction_exp": float(exp_value) if np.isfinite(exp_value) else np.nan,
                        "pics_curve_id": curve_id,
                        "sim_mapping_type": sim_map,
                        "exp_mapping_type": exp_map,
                        "mapping_type": mapping_type,
                    }
                )

    out = pd.DataFrame.from_records(records)
    if out.empty:
        out = _empty_aligned()
    out.attrs["warnings"] = warnings
    return out


def normalize_aligned(aligned_df: pd.DataFrame, mode: str = "max") -> pd.DataFrame:
    """Normalise both sides per ``(source_id, species_id)``.

    ``mode="max"`` divides each curve by its own maximum absolute finite
    value.  This compares temperature trends, not absolute mole fractions.
    """

    if mode not in ("max", "first"):
        raise ValueError("mode must be 'max' or 'first'")
    out = aligned_df.copy()
    warnings: list[str] = []
    for (source_id, species_id), group in out.groupby(["source_id", "species_id"], sort=False):
        for column in ("mole_fraction_sim", "mole_fraction_exp"):
            values = pd.to_numeric(group[column], errors="coerce").to_numpy(dtype=float)
            finite = values[np.isfinite(values)]
            if finite.size == 0:
                scale = np.nan
            elif mode == "max":
                scale = float(np.max(np.abs(finite)))
            else:
                scale = float(finite[0])
            if not np.isfinite(scale) or abs(scale) <= 0:
                warnings.append(
                    f"{source_id}/{species_id}: cannot normalize {column} (zero/non-finite scale)"
                )
                out.loc[group.index, column] = np.nan
            else:
                out.loc[group.index, column] = values / scale
    out.attrs["warnings"] = warnings
    out.attrs["normalization"] = f"per_source_species_{mode}"
    return out


def _species_metrics(
    group: pd.DataFrame,
    eps: float,
    detection_floor: float | None,
) -> dict[str, Any]:
    sim = pd.to_numeric(group["mole_fraction_sim"], errors="coerce").to_numpy(dtype=float)
    exp = pd.to_numeric(group["mole_fraction_exp"], errors="coerce").to_numpy(dtype=float)
    mask = np.isfinite(sim) & np.isfinite(exp)
    if detection_floor is not None:
        mask &= (np.abs(sim) >= float(detection_floor)) & (np.abs(exp) >= float(detection_floor))
    n = int(mask.sum())
    pics_curve_id = sorted(
        {
            part.strip()
            for value in group["pics_curve_id"].dropna().tolist()
            for part in str(value).replace(",", ";").split(";")
            if part.strip()
        }
    )
    entry: dict[str, Any] = {
        "n_points": n,
        "log_rmse": None,
        "mae": None,
        "r2": None,
        "spearman": None,
        "mapping_type": str(group["mapping_type"].iloc[0]),
        "sim_mapping_type": str(group["sim_mapping_type"].iloc[0]),
        "exp_mapping_type": str(group["exp_mapping_type"].iloc[0]),
        "pics_curve_id": pics_curve_id,
        "source_id": str(group["source_id"].iloc[0]),
    }
    if n < 2:
        return entry

    s = np.clip(sim[mask], eps, None)
    e = np.clip(exp[mask], eps, None)
    entry["log_rmse"] = float(np.sqrt(np.mean((np.log10(s) - np.log10(e)) ** 2)))
    entry["mae"] = float(np.mean(np.abs(sim[mask] - exp[mask])))
    ss_res = float(np.sum((sim[mask] - exp[mask]) ** 2))
    ss_tot = float(np.sum((exp[mask] - np.mean(exp[mask])) ** 2))
    entry["r2"] = None if ss_tot <= 0 else float(1.0 - ss_res / ss_tot)
    if n >= 3 and np.ptp(sim[mask]) > 0 and np.ptp(exp[mask]) > 0:
        entry["spearman"] = float(spearmanr(sim[mask], exp[mask]).statistic)
    return entry


def compute_metrics(
    aligned_df: pd.DataFrame,
    eps: float = 1e-12,
    detection_floor: float | None = None,
) -> dict[str, Any]:
    """Compute per-mechanism, per-species and overall error metrics.

    Returns
    -------
    dict
        ``per_mechanism[mech_id].per_species`` and ``.overall``, plus a
        ``ranking`` list of mechanism ids sorted by overall ``log_rmse``
        (ascending; mechanisms without a finite value last).
    """

    empty = {
        "per_mechanism": {},
        "ranking": [],
        "per_species": {},
        "overall": {},
        "n_species": 0,
        "detection_floor": detection_floor,
    }
    if aligned_df.empty:
        return empty

    per_mechanism: dict[str, Any] = {}
    for source_id, mech_group in aligned_df.groupby("source_id", sort=True):
        per_species: dict[str, Any] = {}
        for species_id, group in mech_group.groupby("species_id", sort=True):
            per_species[str(species_id)] = _species_metrics(group, eps, detection_floor)

        def _mean(key: str) -> float | None:
            values = [v[key] for v in per_species.values() if v.get(key) is not None]
            return float(np.mean(values)) if values else None

        overall = {
            "n_species": len(per_species),
            "log_rmse": _mean("log_rmse"),
            "mae": _mean("mae"),
            "r2": _mean("r2"),
            "spearman": _mean("spearman"),
        }
        per_mechanism[str(source_id)] = {"per_species": per_species, "overall": overall}

    def _rank_key(mech_id: str) -> tuple[float, str]:
        value = per_mechanism[mech_id]["overall"].get("log_rmse")
        return (float("inf") if value is None else float(value), mech_id)

    ranking = sorted(per_mechanism, key=_rank_key)
    merged: dict[str, Any] = {}
    single = len(per_mechanism) == 1
    for mech_id, payload in per_mechanism.items():
        for species_id, item in payload["per_species"].items():
            merged[species_id if single else f"{mech_id}::{species_id}"] = item
    best = ranking[0] if ranking else None
    overall = dict(per_mechanism[best]["overall"]) if best else {}
    if best:
        overall["best_mechanism"] = best

    return {
        "per_mechanism": per_mechanism,
        "ranking": ranking,
        "per_species": merged,
        "overall": overall,
        "n_species": len({v for v in aligned_df["species_id"].astype(str)}),
        "detection_floor": detection_floor,
    }