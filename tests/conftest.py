from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

PICS_DDL = """
CREATE TABLE species (
    species_key        TEXT PRIMARY KEY,
    baseline_code      TEXT,
    formula            TEXT NOT NULL,
    name               TEXT NOT NULL,
    charge             INTEGER NOT NULL DEFAULT 0,
    phase              TEXT NOT NULL DEFAULT 'gas',
    canonical_identity TEXT,
    inchi              TEXT,
    smiles             TEXT,
    identity_status    TEXT NOT NULL CHECK (identity_status IN ('verified', 'pending', 'lumped'))
);
CREATE TABLE species_alias (
    alias_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    species_key  TEXT NOT NULL REFERENCES species(species_key),
    namespace    TEXT NOT NULL,
    alias_value  TEXT NOT NULL,
    match_type   TEXT NOT NULL DEFAULT 'exact' CHECK (match_type IN ('exact', 'lumped', 'unverified')),
    UNIQUE(species_key, namespace, alias_value)
);
CREATE TABLE curve (
    curve_id              TEXT PRIMARY KEY,
    dataset               TEXT NOT NULL,
    source_record_id      TEXT,
    species_key           TEXT NOT NULL REFERENCES species(species_key),
    process_type          TEXT NOT NULL,
    channel               TEXT NOT NULL,
    mz_value              REAL,
    absolute_or_relative  TEXT NOT NULL CHECK (absolute_or_relative IN ('absolute', 'relative', 'arbitrary')),
    estimated_flag        INTEGER NOT NULL DEFAULT 0 CHECK (estimated_flag IN (0, 1)),
    energy_min_eV         REAL,
    energy_max_eV         REAL,
    wavelength_min_nm     REAL,
    wavelength_max_nm     REAL,
    uncertainty_class     TEXT,
    reference             TEXT NOT NULL,
    license               TEXT,
    source_uri            TEXT,
    raw_sha256            TEXT,
    point_count           INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE curve_point (
    curve_id       TEXT NOT NULL REFERENCES curve(curve_id),
    point_idx      INTEGER NOT NULL,
    energy_eV      REAL,
    wavelength_nm  REAL,
    sigma_mb       REAL,
    sigma_cm2      REAL,
    intensity_arb  REAL,
    validity_flag  INTEGER NOT NULL DEFAULT 1 CHECK (validity_flag IN (0, 1)),
    PRIMARY KEY (curve_id, point_idx)
) WITHOUT ROWID;
CREATE TABLE db_manifest (
    build_id            TEXT PRIMARY KEY,
    built_at            TEXT NOT NULL,
    source_dir          TEXT NOT NULL,
    source_files_sha256 TEXT NOT NULL,
    unique_species      INTEGER NOT NULL,
    unique_curves       INTEGER NOT NULL,
    total_points        INTEGER NOT NULL,
    notes               TEXT
);
CREATE VIEW v_quant_pics_curves AS
SELECT c.*, s.formula, s.name AS species_name, s.canonical_identity, s.identity_status
FROM curve c
JOIN species s ON c.species_key = s.species_key
WHERE c.process_type = 'photoionisation'
  AND c.absolute_or_relative IN ('absolute', 'relative');
"""


@pytest.fixture()
def pics_db_path(tmp_path: Path) -> Path:
    path = tmp_path / "pics.sqlite"
    con = sqlite3.connect(path)
    con.executescript(PICS_DDL)
    species = [
        ("C4H8", "C4H8", "C4H8", "1-Butene", None, "pending"),
        ("C4H8-2", "C4H8-2", "C4H8", "cis-2-Butene", None, "pending"),
        ("CH4", "CH4", "CH4", "Methane", "VNWKTOKETHGBQD-UHFFFAOYSA-N", "verified"),
    ]
    con.executemany(
        "INSERT INTO species(species_key, baseline_code, formula, name, canonical_identity, identity_status) VALUES (?,?,?,?,?,?)",
        species,
    )
    con.executemany(
        "INSERT INTO species_alias(species_key, namespace, alias_value, match_type) VALUES (?,?,?,?)",
        [
            ("C4H8", "name", "1-Butene", "exact"),
            ("C4H8", "smiles", "C=CCC", "exact"),
            ("C4H8-2", "name", "cis-2-Butene", "exact"),
            ("CH4", "name", "Methane", "exact"),
        ],
    )
    curves = [
        ("c_abs", "C4H8", "photoionisation", "m/z=56", 56.0, "absolute", 0, 1.0, 3.0, "A", "Ref A", "MIT", 3),
        ("c_abs2", "C4H8-2", "photoionisation", "m/z=56", 56.0, "absolute", 0, 2.0, 4.0, "B", "Ref B", None, 2),
        ("c_est", "C4H8", "photoionisation", "m/z=56", 56.0, "absolute", 1, 1.0, 3.0, None, "Estimated", None, 2),
        ("c_rel", "C4H8", "photoionisation", "m/z=56", 56.0, "relative", 0, 1.0, 3.0, "C", "Ref C", "CC0", 2),
        ("c_arb", "C4H8", "photoionisation", "m/z=56", 56.0, "arbitrary", 0, 1.0, 3.0, None, "Arbitrary", None, 2),
        ("c_pd", "C4H8", "photodissociation", "m/z=56", 56.0, "absolute", 0, 1.0, 3.0, None, "Photodissociation", None, 2),
        ("c_zero_nan", "CH4", "photoionisation", "m/z=16", 16.0, "absolute", 0, 1.0, 3.0, None, "Ref Zero", None, 4),
    ]
    con.executemany(
        """INSERT INTO curve(curve_id, dataset, species_key, process_type, channel, mz_value,
           absolute_or_relative, estimated_flag, energy_min_eV, energy_max_eV,
           uncertainty_class, reference, license, point_count)
           VALUES (?, 'test', ?,?,?,?,?,?,?,?,?,?,?,?)""",
        curves,
    )
    points = [
        ("c_abs", 0, 1.0, 0.0, 1),
        ("c_abs", 1, 2.0, 2.0, 1),
        ("c_abs", 2, 3.0, None, 1),
        ("c_abs2", 0, 2.0, 1.0, 1),
        ("c_abs2", 1, 4.0, 3.0, 1),
        ("c_est", 0, 1.0, 5.0, 1),
        ("c_est", 1, 2.0, 6.0, 1),
        ("c_rel", 0, 1.0, 1.0, 1),
        ("c_rel", 1, 3.0, 3.0, 1),
        ("c_arb", 0, 1.0, 9.0, 1),
        ("c_pd", 0, 1.0, 8.0, 1),
        ("c_zero_nan", 0, 1.0, 0.0, 1),
        ("c_zero_nan", 1, 2.0, None, 1),
        ("c_zero_nan", 2, 3.0, 4.0, 1),
        ("c_zero_nan", 3, 2.5, 999.0, 0),
    ]
    con.executemany(
        "INSERT INTO curve_point(curve_id, point_idx, energy_eV, sigma_mb, validity_flag) VALUES (?,?,?,?,?)",
        points,
    )
    con.execute(
        "INSERT INTO db_manifest VALUES (?,?,?,?,?,?,?,?)",
        ("test", "2026-01-01", "/tmp", "{}", 3, 7, len(points), "fixture"),
    )
    con.commit()
    con.close()
    return path