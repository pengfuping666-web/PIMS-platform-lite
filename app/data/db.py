"""Read-only PICS SQLite access.

Every query opens a fresh ``file:...?mode=ro`` URI connection.  No interpolation,
no inversion and no writes belong in this module.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence
from urllib.parse import quote


class PicsDB:
    """Read-only handle for ``local_db/pics.sqlite``."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        if not self.db_path.exists():
            raise FileNotFoundError(f"PICS database not found: {self.db_path}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        uri = f"file:{quote(self.db_path.resolve().as_posix(), safe='/')}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA query_only = ON")
            yield con
        finally:
            con.close()

    def _one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(sql, params).fetchone()
            return dict(row) if row is not None else None

    def _all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._connect() as con:
            return [dict(r) for r in con.execute(sql, params).fetchall()]

    def get_manifest(self) -> dict[str, Any]:
        row = self._one("SELECT * FROM db_manifest ORDER BY built_at DESC LIMIT 1")
        return row or {}

    @staticmethod
    def _select_sql(include_non_quant: bool) -> str:
        if include_non_quant:
            return """
                SELECT c.*, s.formula, s.name AS species_name,
                       s.canonical_identity, s.identity_status
                FROM curve c
                JOIN species s ON s.species_key = c.species_key
            """
        return "SELECT * FROM v_quant_pics_curves"

    def query_curves_by_mz(
        self,
        mz: float,
        energy_eV: float | None = None,
        tol_mz: float = 0.1,
        allow_estimated: bool = False,
        include_non_quant: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        if not (tol_mz >= 0):
            raise ValueError("tol_mz must be non-negative")
        limit = max(1, min(int(limit), 5000))

        sql = [self._select_sql(include_non_quant), "WHERE mz_value IS NOT NULL AND mz_value BETWEEN ? AND ?"]
        params: list[Any] = [float(mz) - float(tol_mz), float(mz) + float(tol_mz)]
        if energy_eV is not None:
            sql.append("AND energy_min_eV IS NOT NULL AND energy_max_eV IS NOT NULL")
            sql.append("AND energy_min_eV <= ? AND energy_max_eV >= ?")
            params.extend([float(energy_eV), float(energy_eV)])
        if not allow_estimated:
            sql.append("AND estimated_flag = 0")
        sql.append(
            """
            ORDER BY
              CASE
                WHEN absolute_or_relative = 'absolute' AND estimated_flag = 0 THEN 0
                WHEN absolute_or_relative = 'absolute' AND estimated_flag = 1 THEN 1
                WHEN absolute_or_relative = 'relative' THEN 2
                ELSE 3
              END,
              CASE uncertainty_class
                WHEN 'A+' THEN 0 WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 ELSE 4
              END,
              point_count DESC,
              curve_id
            LIMIT ?
            """
        )
        params.append(limit)
        return self._all("\n".join(sql), params)

    def query_curves_by_species(
        self,
        species_key: str,
        allow_estimated: bool = False,
        include_non_quant: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        sql = [self._select_sql(include_non_quant), "WHERE species_key = ?"]
        params: list[Any] = [str(species_key)]
        if include_non_quant:
            sql[1] = "WHERE c.species_key = ?"
        if not allow_estimated:
            sql.append("AND estimated_flag = 0")
        sql.append(
            """
            ORDER BY
              CASE
                WHEN absolute_or_relative = 'absolute' AND estimated_flag = 0 THEN 0
                WHEN absolute_or_relative = 'absolute' AND estimated_flag = 1 THEN 1
                WHEN absolute_or_relative = 'relative' THEN 2
                ELSE 3
              END,
              CASE uncertainty_class
                WHEN 'A+' THEN 0 WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 ELSE 4
              END,
              point_count DESC,
              curve_id
            LIMIT ?
            """
        )
        params.append(limit)
        return self._all("\n".join(sql), params)

    def query_species_by_text(self, query: str, limit: int = 50) -> list[dict[str, Any]]:
        q = f"%{query.strip().lower()}%"
        limit = max(1, min(int(limit), 500))
        sql = """
            SELECT s.*,
                   (SELECT group_concat(sa.alias_value, ' | ')
                      FROM species_alias sa
                     WHERE sa.species_key = s.species_key) AS aliases,
                   (SELECT count(*) FROM curve c WHERE c.species_key = s.species_key) AS n_curves
            FROM species s
            WHERE lower(s.species_key) LIKE ?
               OR lower(s.name) LIKE ?
               OR lower(s.formula) LIKE ?
               OR lower(coalesce(s.canonical_identity, '')) LIKE ?
               OR EXISTS (
                    SELECT 1 FROM species_alias sa
                     WHERE sa.species_key = s.species_key
                       AND lower(sa.alias_value) LIKE ?
               )
            ORDER BY
              CASE WHEN lower(s.species_key) = ? THEN 0
                   WHEN lower(s.name) = ? THEN 1
                   ELSE 2 END,
              s.species_key
            LIMIT ?
        """
        lower = query.strip().lower()
        return self._all(sql, (q, q, q, q, q, lower, lower, limit))

    def get_curves_by_ids(self, curve_ids: Sequence[str]) -> list[dict[str, Any]]:
        ids = [str(c) for c in curve_ids if c]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        sql = f"""
            SELECT c.*, s.formula, s.name AS species_name,
                   s.canonical_identity, s.identity_status
            FROM curve c
            JOIN species s ON s.species_key = c.species_key
            WHERE c.curve_id IN ({placeholders})
            ORDER BY c.curve_id
        """
        rows = self._all(sql, ids)
        by_id = {r["curve_id"]: r for r in rows}
        return [by_id[c] for c in ids if c in by_id]

    def get_curve_points(self, curve_id: str, valid_only: bool = True) -> list[dict[str, Any]]:
        sql = """
            SELECT point_idx, energy_eV, wavelength_nm, sigma_mb, sigma_cm2,
                   intensity_arb, validity_flag
            FROM curve_point
            WHERE curve_id = ?
        """
        if valid_only:
            sql += " AND validity_flag = 1"
        sql += " ORDER BY energy_eV, point_idx"
        return self._all(sql, (str(curve_id),))