from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from app.algorithms.quantification import interpolate_pics_sigma
from app.data.db import PicsDB
from app.tools.db_query_tool import (
    get_curve_with_points,
    search_by_mz,
    search_by_species,
    search_species,
)


def test_safety_view_excludes_arbitrary_and_non_photoionisation(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    rows = search_by_mz(db, mz=56.0, energy_eV=2.0, tol_mz=0.1)
    curve_ids = {r.curve_id for r in rows}
    assert "c_abs" in curve_ids
    assert "c_rel" in curve_ids
    assert "c_arb" not in curve_ids
    assert "c_pd" not in curve_ids
    assert "c_est" not in curve_ids

    with_est = search_by_mz(db, mz=56.0, energy_eV=2.0, allow_estimated=True)
    assert "c_est" in {r.curve_id for r in with_est}

    non_quant = search_by_mz(db, mz=56.0, energy_eV=2.0, include_non_quant=True)
    ids = {r.curve_id for r in non_quant}
    assert {"c_arb", "c_pd"}.issubset(ids)


def test_ranking_absolute_before_relative(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    rows = search_by_mz(db, mz=56.0, energy_eV=2.0, allow_estimated=True)
    ids = [r.curve_id for r in rows]
    assert ids.index("c_abs") < ids.index("c_est") < ids.index("c_rel")


def test_zero_preserved_null_to_nan_and_invalid_filtered(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    summary, energy, sigma = get_curve_with_points(db, "c_zero_nan")
    assert summary.curve_id == "c_zero_nan"
    assert energy.tolist() == [1.0, 2.0, 3.0]
    assert sigma[0] == 0.0
    assert np.isnan(sigma[1])
    assert sigma[2] == 4.0
    assert 2.5 not in energy  # validity_flag=0 point excluded


def test_species_search_aliases(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    rows = search_species(db, "butene")
    keys = {r["species_key"] for r in rows}
    assert {"C4H8", "C4H8-2"}.issubset(keys)


def test_quant_interpolation_boundary_from_db(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    _, energy, sigma = get_curve_with_points(db, "c_zero_nan")
    out = interpolate_pics_sigma(energy, sigma, np.array([0.5, 1.0, 1.5, 2.5, 3.5]))
    assert np.isnan(out[0])
    assert out[1] == 0.0
    assert np.isnan(out[2])  # bracketed by 0.0 and NaN
    assert np.isnan(out[3])
    assert np.isnan(out[4])


def test_manifest_readonly(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    manifest = db.get_manifest()
    assert manifest["build_id"] == "test"
    with pytest.raises(sqlite3.OperationalError):
        # The URI is read-only; a write attempt must fail.
        uri = f"file:{pics_db_path.resolve().as_posix()}?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            con.execute("INSERT INTO db_manifest(build_id, built_at, source_dir, source_files_sha256, unique_species, unique_curves, total_points) VALUES ('x','x','x','x',0,0,0)")
            con.commit()
        finally:
            con.close()


def test_real_pics_db_smoke_if_present():
    path = Path(__file__).resolve().parents[1] / "local_db" / "pics.sqlite"
    if not path.exists():
        pytest.skip("real PICS database not present")
    db = PicsDB(path)
    manifest = db.get_manifest()
    assert manifest["unique_curves"] >= 1000
    rows = search_by_mz(db, mz=56.0, energy_eV=11.5, tol_mz=0.1)
    assert rows
    summary, energy, sigma = get_curve_with_points(db, rows[0].curve_id)
    assert len(energy) == len(sigma)
    assert np.all(np.diff(energy) > 0)

def test_species_key_lookup_respects_the_safety_view(pics_db_path: Path):
    db = PicsDB(pics_db_path)
    rows = search_by_species(db, "C4H8")
    ids = {r.curve_id for r in rows}
    assert "c_abs" in ids and "c_rel" in ids
    assert "c_est" not in ids  # estimated excluded by default
    assert "c_pd" not in ids and "c_arb" not in ids
    with_est = search_by_species(db, "C4H8", allow_estimated=True)
    assert "c_est" in {r.curve_id for r in with_est}


def test_real_pics_db_sha256_is_unchanged_by_queries():
    path = Path(__file__).resolve().parents[1] / "local_db" / "pics.sqlite"
    if not path.exists():
        pytest.skip("real PICS database not present")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    db = PicsDB(path)
    db.get_manifest()
    rows = search_by_mz(db, mz=56.0, energy_eV=11.5, tol_mz=0.1)
    assert rows
    for row in rows[:3]:
        get_curve_with_points(db, row.curve_id)
    search_species(db, "butene")
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    assert after == before
