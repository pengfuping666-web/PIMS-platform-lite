#!/usr/bin/env python3
"""
离线原子构建只读 PICS SQLite 数据库 (local_db/pics.sqlite)。

支持两种输入模式：
  1. merged   : 读取 merge_output/04_merged/ 下的三层标准 CSV
                (pics_merged_species.csv / pics_merged_curve.csv / pics_merged_point.csv)
  2. baseline : 在完整扩充完成前，直接从基线 PICS物质清单_393项.xlsx +
                已验收曲线 JSON 目录（或 PICS参照表.xlsx）构建 v0 基线库

核心保障：
  - 严格保留原始轴与原始值，仅补全缺失换算列，绝不覆盖原值
  - 严格区分显式 0.0 与 NULL/missing，绝不静默填 0
  - 通过 v_quant_pics_curves 视图物理隔离非光电离过程与 arbitrary 单位曲线
  - 先写临时库 -> 关闭 WAL 生成单文件 -> 只读模式跑全套冒烟测试 -> POSIX 原子替换
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd

# =============================================================================
# 常量与物理口径约定
# =============================================================================

HC_EV_NM = 1239.841984          # E[eV] = 1239.841984 / lambda[nm]
MB_TO_CM2 = 1e-18               # 1 Mb = 10^-18 cm^2

ALLOWED_PROCESS_TYPES = {
    "photoionisation",
    "photoabsorption",
    "photodissociation",
    "TPES",
    "PIE",
    "ion_yield",
    "electron_spectrum",
    "other",
}
ALLOWED_ABS_REL = {"absolute", "relative", "arbitrary"}
ALLOWED_IDENTITY_STATUS = {"verified", "pending", "lumped"}
DIAGNOSTIC_ENERGIES_EV = (10.5, 11.5, 11.8, 13.5, 16.64)

MZ_PATTERNS = (
    re.compile(r"(?i)^m/z\s*=\s*([0-9]+(?:\.[0-9]+)?)$"),
    re.compile(r"(?i)^mz\s*=?\s*([0-9]+(?:\.[0-9]+)?)$"),
    re.compile(r"^([0-9]+(?:\.[0-9]+)?)$"),
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("build_pics_db")


# =============================================================================
# SQLite DDL（5 张核心表 + 1 张定量安全视图）
# =============================================================================

DDL_SCRIPT = """
PRAGMA foreign_keys = ON;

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
CREATE INDEX idx_species_canonical ON species(canonical_identity);
CREATE INDEX idx_species_formula   ON species(formula);

CREATE TABLE species_alias (
    alias_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    species_key  TEXT NOT NULL REFERENCES species(species_key),
    namespace    TEXT NOT NULL,
    alias_value  TEXT NOT NULL,
    match_type   TEXT NOT NULL DEFAULT 'exact' CHECK (match_type IN ('exact', 'lumped', 'unverified')),
    UNIQUE(species_key, namespace, alias_value)
);
CREATE INDEX idx_alias_lookup ON species_alias(namespace, alias_value);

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
CREATE INDEX idx_curve_species_proc ON curve(species_key, process_type, channel);
CREATE INDEX idx_curve_mz_energy    ON curve(process_type, mz_value, energy_min_eV, energy_max_eV);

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
CREATE INDEX idx_point_curve_energy ON curve_point(curve_id, energy_eV);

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


# =============================================================================
# 校验统计与工具函数
# =============================================================================

@dataclass
class BuildStats:
    explicit_zero_sigma: int = 0
    null_sigma: int = 0
    computed_energy_from_wl: int = 0
    computed_wl_from_energy: int = 0
    computed_mb_from_cm2: int = 0
    computed_cm2_from_mb: int = 0
    unit_mismatch_warnings: list[str] = field(default_factory=list)
    negative_sigma_errors: list[str] = field(default_factory=list)
    arbitrary_sigma_warnings: list[str] = field(default_factory=list)
    orphan_curve_errors: list[str] = field(default_factory=list)
    orphan_point_errors: list[str] = field(default_factory=list)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def to_str_or_none(val: Any) -> str | None:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return None
    if pd.isna(val):
        return None
    s = str(val).strip()
    if s == "" or s.lower() in {"nan", "none", "null"}:
        return None
    return s


def to_float_or_none(val: Any) -> float | None:
    """严格区分显式 0.0 与缺失值 NULL。"""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            return None
        return float(val)
    if pd.isna(val):
        return None
    s = str(val).strip()
    if s == "" or s.lower() in {"nan", "none", "null", "na", "n/a", "-"}:
        return None
    v = float(s)
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def to_int_flag(val: Any, default: int = 0) -> int:
    if val is None or pd.isna(val):
        return default
    if isinstance(val, bool):
        return 1 if val else 0
    s = str(val).strip().lower()
    if s in {"1", "true", "yes", "y", "estimated"}:
        return 1
    if s in {"0", "false", "no", "n", ""}:
        return 0
    return 1 if float(s) != 0 else 0


def parse_mz_value(channel: str) -> float | None:
    text = channel.strip()
    if not text or text.lower() in {"total", "other", "unknown", "none"}:
        return None
    for pat in MZ_PATTERNS:
        m = pat.match(text)
        if m:
            return float(m.group(1))
    return None


def normalize_process_type(raw: str | None) -> str:
    if not raw:
        return "photoionisation"
    low = raw.strip().lower().replace("-", "_").replace(" ", "_")
    mapping = {
        "photoionization": "photoionisation",
        "photoionisation": "photoionisation",
        "pi": "photoionisation",
        "pics": "photoionisation",
        "photoabsorption": "photoabsorption",
        "pa": "photoabsorption",
        "photodissociation": "photodissociation",
        "pd": "photodissociation",
        "tpes": "TPES",
        "pie": "PIE",
        "ion_yield": "ion_yield",
        "electron_spectrum": "electron_spectrum",
    }
    return mapping.get(low, raw.strip() if raw.strip() in ALLOWED_PROCESS_TYPES else "other")


def normalize_abs_rel(raw: str | None) -> str:
    if not raw:
        return "absolute"
    low = raw.strip().lower()
    if low in {"abs", "absolute"}:
        return "absolute"
    if low in {"rel", "relative"}:
        return "relative"
    if low in {"arb", "arbitrary", "arbitrary_units"}:
        return "arbitrary"
    raise ValueError(f"非法 absolute_or_relative 取值: {raw!r}")


def parse_aliases(raw_aliases: Any) -> list[tuple[str, str, str]]:
    """
    解析 source_aliases，返回 [(namespace, alias_value, match_type), ...]。
    兼容 JSON dict、JSON list 或分号/竖线分隔字符串。
    """
    s = to_str_or_none(raw_aliases)
    if not s:
        return []
    results: list[tuple[str, str, str]] = []
    if s.startswith("{") or s.startswith("["):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                for ns, vals in obj.items():
                    if isinstance(vals, list):
                        for v in vals:
                            if sv := to_str_or_none(v):
                                results.append((str(ns).strip(), sv, "exact"))
                    elif sv := to_str_or_none(vals):
                        results.append((str(ns).strip(), sv, "exact"))
                return results
            if isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict):
                        ns = to_str_or_none(item.get("namespace")) or "legacy"
                        av = to_str_or_none(item.get("alias_value") or item.get("value"))
                        mt = to_str_or_none(item.get("match_type")) or "exact"
                        if av:
                            results.append((ns, av, mt))
                    elif sv := to_str_or_none(item):
                        results.append(("legacy", sv, "exact"))
                return results
        except json.JSONDecodeError:
            pass

    for token in re.split(r"[;|,]", s):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            ns, av = token.split(":", 1)
            if ns.strip() and av.strip():
                results.append((ns.strip(), av.strip(), "exact"))
        else:
            results.append(("legacy", token, "exact"))
    return results


# =============================================================================
# 模式 1：从 merge_output/04_merged/ (或 02_normalized/) 读取三层 CSV
# =============================================================================

def resolve_merged_csvs(merged_dir: Path) -> tuple[Path, Path, Path]:
    candidates = [
        ("pics_merged_species.csv", "pics_merged_curve.csv", "pics_merged_point.csv"),
        ("species.csv", "curve.csv", "point.csv"),
    ]
    for sp_name, cv_name, pt_name in candidates:
        sp, cv, pt = merged_dir / sp_name, merged_dir / cv_name, merged_dir / pt_name
        if sp.exists() and cv.exists() and pt.exists():
            return sp, cv, pt
    raise FileNotFoundError(
        f"在 {merged_dir} 中未找到三层 CSV（需 pics_merged_{{species,curve,point}}.csv 或 {{species,curve,point}}.csv）"
    )


def load_from_merged_csvs(
    merged_dir: Path,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, str]]:
    sp_path, cv_path, pt_path = resolve_merged_csvs(merged_dir)
    logger.info("读取三层 CSV: %s, %s, %s", sp_path.name, cv_path.name, pt_path.name)

    # 关键：dtype=str 读取物种/曲线，避免 001 代码或数值字段被 pandas 意外改写
    species_df = pd.read_csv(sp_path, dtype=str, keep_default_na=True)
    curve_df = pd.read_csv(cv_path, dtype=str, keep_default_na=True)
    point_df = pd.read_csv(pt_path, dtype=str, keep_default_na=True)

    hashes = {
        sp_path.name: sha256_file(sp_path),
        cv_path.name: sha256_file(cv_path),
        pt_path.name: sha256_file(pt_path),
    }
    return species_df, curve_df, point_df, hashes


# =============================================================================
# 模式 2：从基线 Excel + 曲线 JSON 目录（或参照表 Excel）构建 v0 基线库
# =============================================================================

def _find_header_row(xlsx_path: Path, sheet_name: str, marker: str) -> int:
    preview = pd.read_excel(xlsx_path, sheet_name=sheet_name, header=None, nrows=20)
    for idx, row in preview.iterrows():
        values = {str(v).strip() for v in row.dropna().tolist()}
        if marker in values:
            return int(idx)
    raise ValueError(f"在 {xlsx_path.name}[{sheet_name}] 前 20 行未找到表头标记 '{marker}'")


def load_from_baseline(
    species_xlsx: Path,
    curve_json_dir: Path | None = None,
    ref_xlsx: Path | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, str]]:
    """
    将基线 PICS物质清单_393项.xlsx 与曲线源（已验收曲线 JSON 目录或 PICS参照表.xlsx）
    归一化为统一三层 DataFrame。
    """
    if not species_xlsx.exists():
        raise FileNotFoundError(f"基线物种清单不存在: {species_xlsx}")
    if curve_json_dir is None and ref_xlsx is None:
        raise ValueError("baseline 模式必须提供 --baseline-json-dir 或 --baseline-ref-xlsx 之一")

    hashes: dict[str, str] = {species_xlsx.name: sha256_file(species_xlsx)}
    xls = pd.ExcelFile(species_xlsx)
    sheet = "物质清单" if "物质清单" in xls.sheet_names else xls.sheet_names[0]
    header_row = _find_header_row(species_xlsx, sheet, "物种代码")
    raw_sp = pd.read_excel(species_xlsx, sheet_name=sheet, header=header_row, dtype=str)

    species_rows: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for _, r in raw_sp.iterrows():
        code = to_str_or_none(r.get("物种代码"))
        if not code:
            continue
        if code in seen_keys:
            raise ValueError(f"基线物种清单存在重复物种代码: {code}")
        seen_keys.add(code)
        name = to_str_or_none(r.get("原表名称")) or code
        # 首版若未单独给出化学式列，用去异构体前缀的代码或原代码兜底
        formula = to_str_or_none(r.get("化学式")) or code
        species_rows.append(
            {
                "species_key": code,
                "baseline_code": code,
                "formula": formula,
                "name": name,
                "charge": 0,
                "phase": "gas",
                "canonical_identity": None,
                "inchi": None,
                "smiles": None,
                "identity_status": "pending",
                "source_aliases": json.dumps(
                    {"pics_baseline": [code, name]}, ensure_ascii=False
                ),
            }
        )

    curve_rows: list[dict[str, Any]] = []
    point_rows: list[dict[str, Any]] = []

    if curve_json_dir is not None:
        if not curve_json_dir.exists():
            raise FileNotFoundError(f"基线曲线 JSON 目录不存在: {curve_json_dir}")
        json_files = sorted(curve_json_dir.rglob("*.json"))
        if not json_files:
            raise FileNotFoundError(f"在 {curve_json_dir} 下未找到任何 .json 曲线文件")
        logger.info("扫描基线曲线 JSON 文件数: %d", len(json_files))

        for jf in json_files:
            file_hash = sha256_file(jf)
            hashes[f"json/{jf.name}"] = file_hash
            payload = json.loads(jf.read_text(encoding="utf-8"))
            records = payload if isinstance(payload, list) else payload.get("curves", [payload])
            for idx, rec in enumerate(records):
                sp_key = to_str_or_none(
                    rec.get("species_key") or rec.get("code") or rec.get("species_code")
                )
                if not sp_key:
                    continue
                if sp_key not in seen_keys:
                    seen_keys.add(sp_key)
                    species_rows.append(
                        {
                            "species_key": sp_key,
                            "baseline_code": sp_key,
                            "formula": to_str_or_none(rec.get("formula")) or sp_key,
                            "name": to_str_or_none(rec.get("name")) or sp_key,
                            "charge": 0,
                            "phase": "gas",
                            "canonical_identity": None,
                            "inchi": None,
                            "smiles": None,
                            "identity_status": "pending",
                            "source_aliases": json.dumps({"pics_baseline": [sp_key]}),
                        }
                    )
                cid = to_str_or_none(rec.get("curve_id")) or f"PICS_{jf.stem}_{idx}"
                channel = to_str_or_none(rec.get("channel")) or "total"
                curve_rows.append(
                    {
                        "curve_id": cid,
                        "dataset": to_str_or_none(rec.get("dataset")) or "PICS_baseline",
                        "source_record_id": to_str_or_none(rec.get("source_record_id") or rec.get("wid")),
                        "species_key": sp_key,
                        "process_type": rec.get("process_type") or "photoionisation",
                        "channel": channel,
                        "absolute_or_relative": rec.get("absolute_or_relative") or "absolute",
                        "estimated_flag": rec.get("estimated_flag", 0),
                        "uncertainty_class": rec.get("uncertainty_class"),
                        "reference": to_str_or_none(rec.get("reference")) or "PICS_baseline_unspecified",
                        "license": to_str_or_none(rec.get("license")) or "Verify with NSRL/original authors",
                        "source_uri": str(jf),
                        "raw_sha256": file_hash,
                    }
                )
                pts = rec.get("points") or []
                for p_idx, pt in enumerate(pts):
                    if isinstance(pt, dict):
                        e_val = pt.get("energy_eV", pt.get("energy"))
                        w_val = pt.get("wavelength_nm", pt.get("wavelength"))
                        s_mb = pt.get("sigma_mb", pt.get("sigma", pt.get("cross_section")))
                        s_cm2 = pt.get("sigma_cm2")
                        i_arb = pt.get("intensity_arb")
                        v_flag = pt.get("validity_flag", 1)
                    else:
                        e_val, s_mb = pt[0], pt[1]
                        w_val, s_cm2, i_arb, v_flag = None, None, None, 1
                    point_rows.append(
                        {
                            "curve_id": cid,
                            "point_idx": p_idx,
                            "energy_eV": e_val,
                            "wavelength_nm": w_val,
                            "sigma_mb": s_mb,
                            "sigma_cm2": s_cm2,
                            "intensity_arb": i_arb,
                            "validity_flag": v_flag,
                        }
                    )

    elif ref_xlsx is not None:
        if not ref_xlsx.exists():
            raise FileNotFoundError(f"基线参照表不存在: {ref_xlsx}")
        hashes[ref_xlsx.name] = sha256_file(ref_xlsx)
        ref_xls = pd.ExcelFile(ref_xlsx)
        logger.info("读取基线参照表 %s, sheets=%s", ref_xlsx.name, ref_xls.sheet_names)
        ref_df = pd.read_excel(ref_xlsx, sheet_name=ref_xls.sheet_names[0], dtype=str)

        # 兼容常见中英文列名
        def pick(row: pd.Series, *keys: str) -> Any:
            for k in keys:
                if k in row.index and pd.notna(row[k]):
                    return row[k]
            return None

        grouped_points: dict[str, int] = {}
        seen_curves: set[str] = set()
        for idx, r in ref_df.iterrows():
            sp_key = to_str_or_none(pick(r, "species_key", "物种代码", "code"))
            if not sp_key:
                continue
            cid = to_str_or_none(pick(r, "curve_id", "曲线ID", "record_id")) or f"PICS_REF_{sp_key}_{idx}"
            if cid not in seen_curves:
                seen_curves.add(cid)
                curve_rows.append(
                    {
                        "curve_id": cid,
                        "dataset": to_str_or_none(pick(r, "dataset", "来源")) or "PICS_baseline",
                        "source_record_id": to_str_or_none(pick(r, "source_record_id", "wid")),
                        "species_key": sp_key,
                        "process_type": pick(r, "process_type", "过程类型") or "photoionisation",
                        "channel": to_str_or_none(pick(r, "channel", "通道", "mz_channel")) or "total",
                        "absolute_or_relative": pick(r, "absolute_or_relative", "定标类型") or "absolute",
                        "estimated_flag": pick(r, "estimated_flag", "是否估算") or 0,
                        "uncertainty_class": pick(r, "uncertainty_class", "不确定度等级"),
                        "reference": to_str_or_none(pick(r, "reference", "引用", "文献")) or "PICS_baseline_unspecified",
                        "license": to_str_or_none(pick(r, "license", "许可")),
                        "source_uri": ref_xlsx.name,
                        "raw_sha256": hashes[ref_xlsx.name],
                    }
                )
            # 若行内直接带单点列，则写入点表；若行内带 JSON 点列，则展开
            pts_json = to_str_or_none(pick(r, "points_json", "curve_json", "数据点JSON"))
            if pts_json:
                for p in json.loads(pts_json):
                    p_idx = grouped_points.get(cid, 0)
                    grouped_points[cid] = p_idx + 1
                    point_rows.append(
                        {
                            "curve_id": cid,
                            "point_idx": p_idx,
                            "energy_eV": p.get("energy_eV", p.get("energy")),
                            "wavelength_nm": p.get("wavelength_nm"),
                            "sigma_mb": p.get("sigma_mb", p.get("sigma")),
                            "sigma_cm2": p.get("sigma_cm2"),
                            "intensity_arb": p.get("intensity_arb"),
                            "validity_flag": p.get("validity_flag", 1),
                        }
                    )
            else:
                e_val = pick(r, "energy_eV", "能量_eV", "energy")
                w_val = pick(r, "wavelength_nm", "波长_nm", "wavelength")
                s_mb = pick(r, "sigma_mb", "截面_Mb", "sigma")
                s_cm2 = pick(r, "sigma_cm2", "截面_cm2")
                if any(v is not None for v in (e_val, w_val, s_mb, s_cm2)):
                    p_idx = grouped_points.get(cid, 0)
                    grouped_points[cid] = p_idx + 1
                    point_rows.append(
                        {
                            "curve_id": cid,
                            "point_idx": p_idx,
                            "energy_eV": e_val,
                            "wavelength_nm": w_val,
                            "sigma_mb": s_mb,
                            "sigma_cm2": s_cm2,
                            "intensity_arb": pick(r, "intensity_arb"),
                            "validity_flag": pick(r, "validity_flag") or 1,
                        }
                    )

    return pd.DataFrame(species_rows), pd.DataFrame(curve_rows), pd.DataFrame(point_rows), hashes


# =============================================================================
# 共享标准物种锚点回填（与 mech_hub 弱耦合桥接）
# =============================================================================

def load_canonical_anchor(anchor_path: Path | None) -> dict[str, dict[str, Any]]:
    """
    加载 scripts/species_canonical_anchor.json，格式示例：
    {
      "CH4": {"canonical_identity": "C", "smiles": "C", "inchi": "...", "aliases": ["Methane", "CH4"]},
      ...
    }
    """
    if anchor_path is None:
        return {}
    if not anchor_path.exists():
        raise FileNotFoundError(f"指定的标准物种锚点文件不存在: {anchor_path}")
    data = json.loads(anchor_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("species_canonical_anchor.json 顶层必须为对象字典")
    return data


# =============================================================================
# 清洗、口径校验与写入 SQLite
# =============================================================================

def build_sqlite_database(
    species_df: pd.DataFrame,
    curve_df: pd.DataFrame,
    point_df: pd.DataFrame,
    source_dir: str,
    source_hashes: dict[str, str],
    tmp_db_path: Path,
    anchor_map: dict[str, dict[str, Any]],
    unit_tol: float = 2e-3,
    strict: bool = True,
    notes: str = "",
) -> tuple[BuildStats, dict[str, Any]]:
    stats = BuildStats()

    if tmp_db_path.exists():
        tmp_db_path.unlink()

    conn = sqlite3.connect(str(tmp_db_path))
    try:
        # 写入阶段关闭同步提速；最终落盘前切回 DELETE 模式确保无 -wal/-shm 伴随文件
        conn.execute("PRAGMA page_size = 4096;")
        conn.execute("PRAGMA journal_mode = MEMORY;")
        conn.execute("PRAGMA synchronous = OFF;")
        conn.executescript(DDL_SCRIPT)

        # ---- 1. 写入 species 与 species_alias ----
        valid_species_keys: set[str] = set()
        species_records: list[tuple[Any, ...]] = []
        alias_records: list[tuple[str, str, str, str]] = []

        for _, r in species_df.iterrows():
            sp_key = to_str_or_none(r.get("species_key"))
            if not sp_key:
                raise ValueError("species 表存在空的 species_key")
            if sp_key in valid_species_keys:
                raise ValueError(f"species 表存在重复主键 species_key={sp_key!r}")
            valid_species_keys.add(sp_key)

            baseline_code = to_str_or_none(r.get("baseline_code"))
            formula = to_str_or_none(r.get("formula")) or sp_key
            name = to_str_or_none(r.get("name")) or sp_key
            charge = int(to_float_or_none(r.get("charge")) or 0)
            phase = to_str_or_none(r.get("phase")) or "gas"
            canonical_id = to_str_or_none(r.get("canonical_identity"))
            inchi = to_str_or_none(r.get("inchi"))
            smiles = to_str_or_none(r.get("smiles"))
            id_status = to_str_or_none(r.get("identity_status"))

            # 锚点补充（仅在原表未核验时回填）
            anchor = anchor_map.get(sp_key) or (anchor_map.get(baseline_code) if baseline_code else None)
            if anchor:
                canonical_id = canonical_id or to_str_or_none(anchor.get("canonical_identity"))
                smiles = smiles or to_str_or_none(anchor.get("smiles"))
                inchi = inchi or to_str_or_none(anchor.get("inchi"))
                for al in anchor.get("aliases", []):
                    if sv := to_str_or_none(al):
                        alias_records.append((sp_key, "anchor", sv, "exact"))

            if not id_status:
                id_status = "verified" if canonical_id else "pending"
            if id_status not in ALLOWED_IDENTITY_STATUS:
                raise ValueError(f"species {sp_key} 的 identity_status 非法: {id_status!r}")

            species_records.append(
                (sp_key, baseline_code, formula, name, charge, phase, canonical_id, inchi, smiles, id_status)
            )

            # 写入基础别名
            alias_records.append((sp_key, "species_key", sp_key, "exact"))
            alias_records.append((sp_key, "name", name, "exact"))
            if smiles:
                alias_records.append((sp_key, "smiles", smiles, "exact"))
            if inchi:
                alias_records.append((sp_key, "inchi", inchi, "exact"))
            if canonical_id:
                alias_records.append((sp_key, "canonical", canonical_id, "exact"))
            for ns, av, mt in parse_aliases(r.get("source_aliases")):
                mt_clean = mt if mt in {"exact", "lumped", "unverified"} else "exact"
                alias_records.append((sp_key, ns, av, mt_clean))

        conn.executemany(
            """
            INSERT INTO species (
                species_key, baseline_code, formula, name, charge, phase,
                canonical_identity, inchi, smiles, identity_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            species_records,
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO species_alias (species_key, namespace, alias_value, match_type)
            VALUES (?, ?, ?, ?)
            """,
            alias_records,
        )

        # ---- 2. 写入 curve（先占位范围字段，点表入库后再由实际有效点反算） ----
        valid_curves: dict[str, dict[str, Any]] = {}
        curve_records: list[tuple[Any, ...]] = []

        for _, r in curve_df.iterrows():
            cid = to_str_or_none(r.get("curve_id"))
            if not cid:
                raise ValueError("curve 表存在空的 curve_id")
            if cid in valid_curves:
                raise ValueError(f"curve 表存在重复主键 curve_id={cid!r}")

            sp_key = to_str_or_none(r.get("species_key"))
            if not sp_key or sp_key not in valid_species_keys:
                stats.orphan_curve_errors.append(f"curve={cid} 引用不存在的 species_key={sp_key!r}")
                continue

            dataset = to_str_or_none(r.get("dataset")) or "unknown"
            source_record_id = to_str_or_none(r.get("source_record_id"))
            process_type = normalize_process_type(to_str_or_none(r.get("process_type")))
            channel = to_str_or_none(r.get("channel")) or "total"
            mz_value = to_float_or_none(r.get("mz_value"))
            if mz_value is None:
                mz_value = parse_mz_value(channel)
            abs_rel = normalize_abs_rel(to_str_or_none(r.get("absolute_or_relative")))
            est_flag = to_int_flag(r.get("estimated_flag"), default=0)
            unc_cls = to_str_or_none(r.get("uncertainty_class"))
            ref = to_str_or_none(r.get("reference")) or "UNSPECIFIED"
            lic = to_str_or_none(r.get("license"))
            uri = to_str_or_none(r.get("source_uri"))
            raw_sha = to_str_or_none(r.get("raw_sha256"))

            valid_curves[cid] = {
                "process_type": process_type,
                "absolute_or_relative": abs_rel,
            }
            curve_records.append(
                (
                    cid, dataset, source_record_id, sp_key, process_type, channel, mz_value,
                    abs_rel, est_flag, None, None, None, None, unc_cls, ref, lic, uri, raw_sha, 0,
                )
            )

        if stats.orphan_curve_errors:
            raise ValueError(
                f"发现 {len(stats.orphan_curve_errors)} 条孤儿曲线（示例: {stats.orphan_curve_errors[:3]}）"
            )

        conn.executemany(
            """
            INSERT INTO curve (
                curve_id, dataset, source_record_id, species_key, process_type, channel, mz_value,
                absolute_or_relative, estimated_flag, energy_min_eV, energy_max_eV,
                wavelength_min_nm, wavelength_max_nm, uncertainty_class, reference,
                license, source_uri, raw_sha256, point_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            curve_records,
        )

        # ---- 3. 清洗、校验并批量写入 curve_point ----
        point_batch: list[tuple[Any, ...]] = []
        per_curve_counter: dict[str, int] = {}
        # 追踪每条曲线有效点的真实边界，防外推
        bounds: dict[str, list[float | None]] = {}  # cid -> [e_min, e_max, w_min, w_max, count]
        total_points_inserted = 0

        for row_num, r in enumerate(point_df.itertuples(index=False), start=1):
            row_dict = r._asdict()
            cid = to_str_or_none(row_dict.get("curve_id"))
            if not cid or cid not in valid_curves:
                stats.orphan_point_errors.append(f"row={row_num} curve_id={cid!r}")
                continue

            p_idx_raw = to_float_or_none(row_dict.get("point_idx"))
            if p_idx_raw is not None:
                p_idx = int(p_idx_raw)
            else:
                p_idx = per_curve_counter.get(cid, 0)
            per_curve_counter[cid] = max(per_curve_counter.get(cid, 0), p_idx + 1)

            e_ev = to_float_or_none(row_dict.get("energy_eV"))
            wl_nm = to_float_or_none(row_dict.get("wavelength_nm"))
            s_mb = to_float_or_none(row_dict.get("sigma_mb"))
            s_cm2 = to_float_or_none(row_dict.get("sigma_cm2"))
            i_arb = to_float_or_none(row_dict.get("intensity_arb"))
            v_flag = to_int_flag(row_dict.get("validity_flag"), default=1)

            # 坐标轴换算与一致性检查（只补缺，不覆盖原值）
            if e_ev is not None and e_ev > 0 and wl_nm is None:
                wl_nm = HC_EV_NM / e_ev
                stats.computed_wl_from_energy += 1
            elif wl_nm is not None and wl_nm > 0 and e_ev is None:
                e_ev = HC_EV_NM / wl_nm
                stats.computed_energy_from_wl += 1
            elif e_ev is not None and e_ev > 0 and wl_nm is not None and wl_nm > 0:
                expected_e = HC_EV_NM / wl_nm
                rel_err = abs(e_ev - expected_e) / expected_e
                if rel_err > unit_tol and len(stats.unit_mismatch_warnings) < 50:
                    stats.unit_mismatch_warnings.append(
                        f"axis mismatch cid={cid} idx={p_idx}: E={e_ev}, wl={wl_nm} (rel_err={rel_err:.4g})"
                    )

            # 截面单位换算与一致性检查（保留 0.0 与 NULL 区分）
            if s_mb is not None and s_cm2 is None:
                s_cm2 = s_mb * MB_TO_CM2
                stats.computed_cm2_from_mb += 1
            elif s_cm2 is not None and s_mb is None:
                s_mb = s_cm2 / MB_TO_CM2
                stats.computed_mb_from_cm2 += 1
            elif s_mb is not None and s_cm2 is not None:
                if s_mb == 0.0 and s_cm2 == 0.0:
                    pass
                elif max(abs(s_mb * MB_TO_CM2), abs(s_cm2)) > 0:
                    rel_err = abs(s_mb * MB_TO_CM2 - s_cm2) / max(abs(s_mb * MB_TO_CM2), abs(s_cm2))
                    if rel_err > unit_tol and len(stats.unit_mismatch_warnings) < 50:
                        stats.unit_mismatch_warnings.append(
                            f"sigma mismatch cid={cid} idx={p_idx}: mb={s_mb}, cm2={s_cm2} (rel_err={rel_err:.4g})"
                        )

            # 显式 0 与 NULL 统计
            if s_mb is None:
                stats.null_sigma += 1
            elif s_mb == 0.0:
                stats.explicit_zero_sigma += 1

            # 物理红线 1：有效点禁止负截面
            if v_flag == 1 and ((s_mb is not None and s_mb < 0) or (s_cm2 is not None and s_cm2 < 0)):
                msg = f"negative sigma cid={cid} idx={p_idx}: sigma_mb={s_mb}, sigma_cm2={s_cm2}"
                stats.negative_sigma_errors.append(msg)
                if not strict:
                    v_flag = 0

            # 物理红线 2：arbitrary 曲线不应伪装成绝对截面写入 sigma_mb
            if valid_curves[cid]["absolute_or_relative"] == "arbitrary" and s_mb is not None:
                if len(stats.arbitrary_sigma_warnings) < 20:
                    stats.arbitrary_sigma_warnings.append(
                        f"arbitrary curve cid={cid} idx={p_idx} 包含非空 sigma_mb={s_mb}"
                    )

            point_batch.append((cid, p_idx, e_ev, wl_nm, s_mb, s_cm2, i_arb, v_flag))
            total_points_inserted += 1

            # 更新曲线真实有效范围
            b = bounds.setdefault(cid, [None, None, None, None, 0])
            b[4] = int(b[4] or 0) + 1
            if v_flag == 1:
                if e_ev is not None:
                    b[0] = e_ev if b[0] is None else min(b[0], e_ev)
                    b[1] = e_ev if b[1] is None else max(b[1], e_ev)
                if wl_nm is not None:
                    b[2] = wl_nm if b[2] is None else min(b[2], wl_nm)
                    b[3] = wl_nm if b[3] is None else max(b[3], wl_nm)

            if len(point_batch) >= 20000:
                conn.executemany(
                    """
                    INSERT INTO curve_point (
                        curve_id, point_idx, energy_eV, wavelength_nm,
                        sigma_mb, sigma_cm2, intensity_arb, validity_flag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    point_batch,
                )
                point_batch.clear()

        if point_batch:
            conn.executemany(
                """
                INSERT INTO curve_point (
                    curve_id, point_idx, energy_eV, wavelength_nm,
                    sigma_mb, sigma_cm2, intensity_arb, validity_flag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                point_batch,
            )

        if stats.orphan_point_errors:
            raise ValueError(
                f"发现 {len(stats.orphan_point_errors)} 条孤儿数据点（示例: {stats.orphan_point_errors[:3]}）"
            )
        if strict and stats.negative_sigma_errors:
            raise ValueError(
                f"严格模式拦截 {len(stats.negative_sigma_errors)} 条负截面数据点"
                f"（示例: {stats.negative_sigma_errors[:3]}）"
            )
        if strict and stats.arbitrary_sigma_warnings:
            raise ValueError(
                f"严格模式拦截 arbitrary 单位曲线写入 sigma_mb"
                f"（示例: {stats.arbitrary_sigma_warnings[:3]}）"
            )

        # ---- 4. 回写每条曲线的实测能量/波长边界与点数 ----
        conn.executemany(
            """
            UPDATE curve
            SET energy_min_eV = ?, energy_max_eV = ?,
                wavelength_min_nm = ?, wavelength_max_nm = ?,
                point_count = ?
            WHERE curve_id = ?
            """,
            [(b[0], b[1], b[2], b[3], int(b[4] or 0), cid) for cid, b in bounds.items()],
        )

        # ---- 5. 写入 db_manifest ----
        build_id = datetime.now(timezone.utc).strftime("pics_%Y%m%dT%H%M%SZ")
        built_at = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO db_manifest (
                build_id, built_at, source_dir, source_files_sha256,
                unique_species, unique_curves, total_points, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                build_id,
                built_at,
                source_dir,
                json.dumps(source_hashes, ensure_ascii=False, sort_keys=True),
                len(species_records),
                len(curve_records),
                total_points_inserted,
                notes,
            ),
        )
        conn.commit()

        # 切换为无伴随文件的单文件只读友好模式并压缩优化
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("ANALYZE;")
        conn.execute("VACUUM;")
        conn.execute("PRAGMA optimize;")
        conn.commit()
    finally:
        conn.close()

    # ---- 6. 在只读 URI 模式下运行全套冒烟测试 ----
    smoke_report = run_smoke_tests(tmp_db_path, stats)
    return stats, smoke_report


# =============================================================================
# 只读模式冒烟测试（全部通过后才允许原子替换目标库）
# =============================================================================

def run_smoke_tests(db_path: Path, build_stats: BuildStats) -> dict[str, Any]:
    uri = f"file:{quote(db_path.resolve().as_posix())}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # 1. SQLite 完整性与外键检查
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]
        assert integrity == "ok", f"PRAGMA integrity_check 失败: {integrity}"

        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        assert len(fk_violations) == 0, f"发现 {len(fk_violations)} 条外键约束冲突"

        # 2. 规模与 manifest 强一致校验
        manifest = conn.execute("SELECT * FROM db_manifest ORDER BY built_at DESC LIMIT 1;").fetchone()
        assert manifest is not None, "db_manifest 为空"
        sp_cnt = conn.execute("SELECT COUNT(*) FROM species;").fetchone()[0]
        cv_cnt = conn.execute("SELECT COUNT(*) FROM curve;").fetchone()[0]
        pt_cnt = conn.execute("SELECT COUNT(*) FROM curve_point;").fetchone()[0]
        assert sp_cnt > 0 and cv_cnt > 0 and pt_cnt > 0, (
            f"核心表为空: species={sp_cnt}, curve={cv_cnt}, point={pt_cnt}"
        )
        assert sp_cnt == manifest["unique_species"], "species 计数与 manifest 不一致"
        assert cv_cnt == manifest["unique_curves"], "curve 计数与 manifest 不一致"
        assert pt_cnt == manifest["total_points"], "curve_point 计数与 manifest 不一致"

        # 3. 定量安全视图隔离检查（严禁混入光吸收/光解离/arbitrary）
        bad_view_rows = conn.execute(
            """
            SELECT COUNT(*) FROM v_quant_pics_curves
            WHERE process_type != 'photoionisation'
               OR absolute_or_relative = 'arbitrary';
            """
        ).fetchone()[0]
        assert bad_view_rows == 0, f"安全视图泄露了 {bad_view_rows} 条非光电离或任意单位记录"

        # 4. 显式 0.0 与 NULL 保留校验
        db_zeros = conn.execute("SELECT COUNT(*) FROM curve_point WHERE sigma_mb = 0.0;").fetchone()[0]
        db_nulls = conn.execute("SELECT COUNT(*) FROM curve_point WHERE sigma_mb IS NULL;").fetchone()[0]
        assert db_zeros == build_stats.explicit_zero_sigma, (
            f"显式 0.0 计数异常: db={db_zeros}, build={build_stats.explicit_zero_sigma}"
        )
        assert db_nulls == build_stats.null_sigma, (
            f"NULL 计数异常: db={db_nulls}, build={build_stats.null_sigma}"
        )

        # 5. 验证 m/z + 能量范围复合索引生效
        plan_rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT curve_id, species_key FROM v_quant_pics_curves
            WHERE mz_value BETWEEN 55.9 AND 56.1
              AND energy_min_eV <= 11.5
              AND energy_max_eV >= 11.5;
            """
        ).fetchall()
        plan_text = " | ".join(str(r["detail"]) for r in plan_rows)
        assert "idx_curve_mz_energy" in plan_text or "USING INDEX" in plan_text, (
            f"关键 m/z 能量范围查询未命中索引: {plan_text}"
        )

        # 6. 统计关键诊断能量点覆盖（10.5 / 11.5 / 11.8 / 13.5 / 16.64 eV）
        energy_coverage: dict[str, dict[str, int]] = {}
        for e_target in DIAGNOSTIC_ENERGIES_EV:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT species_key) AS n_species, COUNT(*) AS n_curves
                FROM v_quant_pics_curves
                WHERE energy_min_eV <= ? AND energy_max_eV >= ?;
                """,
                (e_target, e_target),
            ).fetchone()
            energy_coverage[f"{e_target}_eV"] = {
                "species": int(row["n_species"]),
                "curves": int(row["n_curves"]),
            }

        # 7. 按 process_type 与 estimated_flag 汇总
        proc_breakdown = [
            dict(r)
            for r in conn.execute(
                """
                SELECT process_type, absolute_or_relative, estimated_flag, COUNT(*) AS curves
                FROM curve
                GROUP BY process_type, absolute_or_relative, estimated_flag
                ORDER BY curves DESC;
                """
            ).fetchall()
        ]

        return {
            "build_id": manifest["build_id"],
            "unique_species": sp_cnt,
            "unique_curves": cv_cnt,
            "total_points": pt_cnt,
            "explicit_zero_sigma": db_zeros,
            "null_sigma": db_nulls,
            "query_plan": plan_text,
            "energy_coverage": energy_coverage,
            "process_breakdown": proc_breakdown,
        }
    finally:
        conn.close()


# =============================================================================
# 原子替换与 CLI 入口
# =============================================================================

def atomic_publish(tmp_db: Path, target_db: Path, backup: bool, chmod_ro: bool) -> Path | None:
    target_db.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None

    if target_db.exists() and backup:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = target_db.with_name(f"{target_db.name}.bak.{ts}")
        shutil.copy2(target_db, backup_path)
        logger.info("已备份旧版数据库: %s", backup_path)

    # POSIX 原子替换（即使旧文件为 0444，只要父目录可写即可替换；Windows 下先恢复写权限）
    if os.name == "nt" and target_db.exists():
        os.chmod(target_db, 0o644)
    os.replace(tmp_db, target_db)

    if chmod_ro:
        os.chmod(target_db, 0o444)
    return backup_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="原子构建只读 PICS SQLite 数据库 (local_db/pics.sqlite)")
    parser.add_argument(
        "--mode",
        choices=["merged", "baseline"],
        required=True,
        help="merged: 读取 merge_output/04_merged/ 三层 CSV；baseline: 读取基线 Excel/JSON",
    )
    parser.add_argument("--merged-dir", type=Path, help="[merged] 三层 CSV 所在目录")
    parser.add_argument("--baseline-species-xlsx", type=Path, help="[baseline] PICS物质清单_393项.xlsx 路径")
    parser.add_argument("--baseline-json-dir", type=Path, help="[baseline] 已验收曲线 JSON 目录")
    parser.add_argument("--baseline-ref-xlsx", type=Path, help="[baseline] PICS参照表.xlsx 路径")
    parser.add_argument("--anchor", type=Path, default=None, help="可选：共享标准物种锚点 JSON")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("local_db/pics.sqlite"),
        help="输出 SQLite 路径（默认 local_db/pics.sqlite）",
    )
    parser.add_argument("--unit-tol", type=float, default=2e-3, help="单位换算一致性相对误差阈值（默认 0.2%%）")
    parser.add_argument("--no-strict", action="store_true", help="非严格模式：负截面标为 validity_flag=0 而不中止")
    parser.add_argument("--no-backup", action="store_true", help="替换旧库时不留存时间戳备份")
    parser.add_argument("--chmod-ro", action="store_true", help="构建完成后将目标 .sqlite 设为只读权限 (0444)")
    parser.add_argument("--notes", type=str, default="", help="写入 db_manifest.notes 的构建备注")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    anchor_map = load_canonical_anchor(args.anchor)

    if args.mode == "merged":
        if not args.merged_dir:
            raise SystemExit("错误: --mode merged 必须指定 --merged-dir")
        species_df, curve_df, point_df, hashes = load_from_merged_csvs(args.merged_dir)
        source_dir = str(args.merged_dir.resolve())
    else:
        if not args.baseline_species_xlsx:
            raise SystemExit("错误: --mode baseline 必须指定 --baseline-species-xlsx")
        species_df, curve_df, point_df, hashes = load_from_baseline(
            species_xlsx=args.baseline_species_xlsx,
            curve_json_dir=args.baseline_json_dir,
            ref_xlsx=args.baseline_ref_xlsx,
        )
        source_dir = str(args.baseline_species_xlsx.resolve().parent)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = args.output.with_name(f".{args.output.name}.tmp.{os.getpid()}")

    try:
        stats, smoke = build_sqlite_database(
            species_df=species_df,
            curve_df=curve_df,
            point_df=point_df,
            source_dir=source_dir,
            source_hashes=hashes,
            tmp_db_path=tmp_db,
            anchor_map=anchor_map,
            unit_tol=args.unit_tol,
            strict=not args.no_strict,
            notes=args.notes or f"mode={args.mode}",
        )
        backup_path = atomic_publish(
            tmp_db=tmp_db,
            target_db=args.output,
            backup=not args.no_backup,
            chmod_ro=args.chmod_ro,
        )
    except Exception:
        if tmp_db.exists():
            tmp_db.unlink()
        raise

    summary = {
        "status": "ok",
        "output_db": str(args.output.resolve()),
        "backup_db": str(backup_path.resolve()) if backup_path else None,
        "smoke_test": smoke,
        "conversions": {
            "computed_energy_from_wl": stats.computed_energy_from_wl,
            "computed_wl_from_energy": stats.computed_wl_from_energy,
            "computed_mb_from_cm2": stats.computed_mb_from_cm2,
            "computed_cm2_from_mb": stats.computed_cm2_from_mb,
        },
        "warnings_count": {
            "unit_mismatch": len(stats.unit_mismatch_warnings),
            "negative_sigma": len(stats.negative_sigma_errors),
            "arbitrary_sigma": len(stats.arbitrary_sigma_warnings),
        },
        "warnings_sample": stats.unit_mismatch_warnings[:5],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())