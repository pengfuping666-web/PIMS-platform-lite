#!/usr/bin/env python
"""One-time migration: SQLite index + YAML cache -> static mech_hub.

Outputs:
  registry.json
  species_canonical.json
  mechanisms/<id>/{mech.yaml,species_map.json,meta.json}
  cases/butane_flow_2021/{case.yaml,experiment.csv,results/...}
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

HUB = Path(__file__).resolve().parents[1]
TOOLS = HUB / "tools"
sys.path.insert(0, str(TOOLS))
from hubkit.species import build_canonical, map_species  # noqa: E402

SRC = Path("/home/scientist/project2133005947957776385/ResearchSpace/mechanism_selector")
DB = HUB / "_build" / "source_index.sqlite"
if not DB.exists():
    DB = SRC / "db" / "mechanisms.sqlite"
CACHE = HUB / "_build" / "yaml_cache"
REPORTS = SRC / "reports"
RAW = Path("/home/scientist/project2133005947957776385/ResearchSpace/_work/mechanism_pkg/Mechanism collection")

CURATED = {
    "Galway_Mechanisms|Galway_Mechanisms/library/Alkanes/Butane_2010/c4_49.dat": "galway_butane_2010",
    "Galway_Mechanisms|Galway_Mechanisms/library/AramcoMech/AramcoMech3.0_2018/AramcoMech3.0.MECH": "galway_aramcomech3p0_2018",
    "Galway_Mechanisms|Galway_Mechanisms/library/AramcoMech/AramcoMech2.0_2016/AramcoMech2.0.mech": "galway_aramcomech2p0_2016",
    "Galway_Mechanisms|Galway_Mechanisms/library/AramcoMech/AramcoMech1.3_2013/AramcoMech_1.3_C4_chem.dat": "galway_aramcomech1p3_2013",
    "Galway_Mechanisms|Galway_Mechanisms/library/NUIGMech1.1/NUIGMech1.1.MECH": "galway_nuigmech1p1_2020",
    "LLNL_Mechanisms|LLNL_Mechanisms/library/alkanes/n-heptane-detailed-mechanism-version-3/nc7_ver3.1_mech.txt": "llnl_nheptane_v3p1",
}

SRC_W = {"Galway_Mechanisms": 3, "LLNL_Mechanisms": 2, "ReSpecTh": 1}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def slug(x: str) -> str:
    x = x.lower().replace("+", "p")
    x = re.sub(r"[^a-z0-9]+", "_", x).strip("_")
    return re.sub(r"_+", "_", x)


def make_id(row: dict, used: set[str]) -> str:
    if row["uid"] in CURATED:
        return CURATED[row["uid"]]
    src = {"Galway_Mechanisms": "galway", "LLNL_Mechanisms": "llnl", "ReSpecTh": "respecth"}[row["source"]]
    cat = slug(row["category"])
    name = slug(row["name"])
    year = str(row["year"] or "")
    parts = [src]
    # avoid repeating the category when the mechanism name already starts with it
    if name.startswith(cat):
        name = name[len(cat):].lstrip("_")
        parts.append(cat)
    else:
        parts.extend([cat, name])
    if year and year not in name:
        parts.append(year)
    base = "_".join(p for p in parts if p)
    base = base[:64].strip("_") or f"{src}_mech"
    cand = base
    n = 2
    while cand in used:
        cand = f"{base}_{n}"
        n += 1
    used.add(cand)
    return cand


def reaction_eqs(path: Path) -> set[str]:
    eqs = set()
    inside = False
    for line in Path(path).read_text(encoding="latin-1", errors="replace").splitlines():
        s = line.split("!")[0].strip()
        if not s:
            continue
        u = s.upper()
        if u.startswith("REACTIONS"):
            inside = True; continue
        if u.startswith("TRANSPORT"):
            break
        if not inside or "=" not in s:
            continue
        m = re.match(r"^(.*?)\s+[+-]?\d*\.?\d+(?:[EeDd][+-]?\d+)?(?:\s|$)", s)
        eq = m.group(1) if m else s
        eq = eq.replace("(+M)", "+M").replace(" ", "").lower()
        eq = re.sub(r"<=>|=>|->", "=", eq)
        eqs.add(eq)
    return eqs


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def dedup(rows: list[dict]) -> tuple[list[dict], dict[str, list[dict]]]:
    parent = list(range(len(rows)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        a, b = find(i), find(j)
        if a != b:
            parent[b] = a

    # exact reaction-set and file duplicates
    for keyf in ("reaction_fingerprint", "sha256"):
        groups = defaultdict(list)
        for i, r in enumerate(rows):
            k = r.get(keyf)
            if k:
                groups[k].append(i)
        for idxs in groups.values():
            for j in idxs[1:]:
                union(idxs[0], j)

    # near duplicates within identical species/reaction counts
    by_shape = defaultdict(list)
    for i, r in enumerate(rows):
        by_shape[(r["n_species"], r["n_reactions_chemkin"])].append(i)
    cache = {}
    for idxs in by_shape.values():
        if len(idxs) < 2:
            continue
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                ia, ib = idxs[a], idxs[b]
                if find(ia) == find(ib):
                    continue
                for i in (ia, ib):
                    if i not in cache:
                        cache[i] = reaction_eqs(Path(rows[i]["mechanism_file"]))
                if jaccard(cache[ia], cache[ib]) >= 0.98:
                    union(ia, ib)

    comps = defaultdict(list)
    for i in range(len(rows)):
        comps[find(i)].append(i)

    reps, dups = [], {}
    for idxs in comps.values():
        idxs.sort(key=lambda i: (
            -(SRC_W.get(rows[i]["source"], 0) * 100
              + (50 if rows[i]["load_status"] == "ok" else 0)
              + rows[i]["has_transport"] * 10
              + rows[i]["has_thermo"] * 5
              + (rows[i]["year"] or 0) / 10000.0
              + min(rows[i]["n_species"], 3000) / 1e6),
            rows[i]["uid"],
        ))
        rep = rows[idxs[0]]
        reps.append(rep)
        dups[rep["uid"]] = [
            {"uid": rows[i]["uid"], "name": rows[i]["name"], "source": rows[i]["source"],
             "n_species": rows[i]["n_species"]}
            for i in idxs[1:]
        ]
    return reps, dups


def main():
    # rebuild from scratch so stale mechanism folders do not linger
    if (HUB / "mechanisms").exists():
        shutil.rmtree(HUB / "mechanisms", ignore_errors=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = []
    for r in con.execute("SELECT * FROM mechanisms"):
        d = dict(r)
        d["species"] = json.loads(d.pop("species_json") or "[]")
        d["fuels"] = json.loads(d.get("fuels") or "[]")
        d["fuel_stats"] = json.loads(d.get("fuel_stats") or "{}")
        d["variant_flags"] = json.loads(d.get("variant_flags") or "[]")
        rows.append(d)
    con.close()

    reps, dups = dedup(rows)
    canon = build_canonical()
    (HUB / "species_canonical.json").write_text(
        json.dumps(canon, ensure_ascii=False, indent=1), encoding="utf-8")

    used: set[str] = set()
    entries = []
    raw_rel = os.path.relpath(RAW, HUB)
    counts = Counter()

    for r in sorted(reps, key=lambda x: (x["source"], x["category"], x["name"])):
        mid = make_id(r, used)
        d = HUB / "mechanisms" / mid
        d.mkdir(parents=True, exist_ok=True)

        smap = map_species(r["species"], canon)
        smap["mechanism_id"] = mid
        smap["canonical_species_file"] = "../../species_canonical.json"
        (d / "species_map.json").write_text(
            json.dumps(smap, ensure_ascii=False, indent=1), encoding="utf-8")

        yaml_src = Path(r["yaml_cache"]) if r.get("yaml_cache") else None
        if yaml_src and not yaml_src.exists():
            yaml_src = CACHE / yaml_src.name
        precompiled = bool(yaml_src and yaml_src.exists() and r["load_status"] == "ok")
        if precompiled:
            shutil.copy2(yaml_src, d / "mech.yaml")
            # ensure Cantera third-body flag survived
            ytext = (d / "mech.yaml").read_text(encoding="utf-8", errors="replace")
            if "explicit-third-body-duplicates" not in ytext and "kinetics: gas" in ytext:
                lines = ytext.splitlines()
                for i, line in enumerate(lines):
                    if line.strip() == "kinetics: gas":
                        lines.insert(i + 1, line[:len(line)-len(line.lstrip())] + "explicit-third-body-duplicates: mark-duplicate")
                        break
                (d / "mech.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
            counts["precompiled"] += 1

        meta = {
            "mech_id": mid,
            "display_name": f"{r['name']} [{r['source'].split('_')[0]}]",
            "source": r["source"],
            "category": r["category"],
            "year": r["year"],
            "format": "cantera-yaml" if precompiled else "chemkin",
            "paths": {
                "mechanism": "mech.yaml" if precompiled else None,
                "species_map": "species_map.json",
                "meta": "meta.json",
            },
            "source_files": {
                "mechanism": os.path.relpath(r["mechanism_file"], RAW),
                "thermo": os.path.relpath(r["thermo_file"], RAW) if r.get("thermo_file") else None,
                "transport": os.path.relpath(r["transport_file"], RAW) if r.get("transport_file") else None,
                "sha256": r.get("sha256"),
            },
            "source_url": r.get("source_url"),
            "counts": {
                "n_species": r["n_species"],
                "n_reactions_chemkin": r["n_reactions_chemkin"],
                "n_reactions_cantera": r["n_reactions_cantera"],
                "n_species_cantera": r["n_species_cantera"],
            },
            "elements": r["elements"].split() if r.get("elements") else [],
            "fuels": r["fuels"],
            "selection": {
                "fuel_stats": r["fuel_stats"],
                "variant_flags": r["variant_flags"],
                "category": r["category"],
                "year": r["year"],
                "source_weight": SRC_W.get(r["source"], 1) / 3.0,
                "has_thermo": bool(r["has_thermo"]),
                "has_transport": bool(r["has_transport"]),
                "has_nitrogen": bool(r["has_nitrogen"]),
                "has_aromatics": bool(r["has_aromatics"]),
            },
            "species_map_coverage": smap["coverage"],
            "regime": None,
            "T_range_K": None,
            "P_range_atm": None,
            "priority": None,
            "build": {
                "status": "ok" if precompiled else "not_built",
                "tool": "ck2yaml" if precompiled else None,
                "cantera": "3.2.0" if precompiled else None,
                "yaml_sha256": sha(d / "mech.yaml") if precompiled else None,
                "on_demand": not precompiled,
                "error": None if precompiled else "precompile on first use",
            },
            "duplicates": dups.get(r["uid"], []),
        }
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

        entries.append({
            "mech_id": mid,
            "display_name": meta["display_name"],
            "path": f"mechanisms/{mid}",
            "meta": f"mechanisms/{mid}/meta.json",
            "species_map": f"mechanisms/{mid}/species_map.json",
            "mech_yaml": f"mechanisms/{mid}/mech.yaml" if precompiled else None,
            "source": r["source"],
            "category": r["category"],
            "year": r["year"],
            "n_species": r["n_species"],
            "n_reactions_chemkin": r["n_reactions_chemkin"],
            "n_reactions_cantera": r["n_reactions_cantera"],
            "elements": meta["elements"],
            "fuels": r["fuels"],
            "precompiled": precompiled,
            "build_status": meta["build"]["status"],
            "has_transport": bool(r["has_transport"]),
            "has_thermo": bool(r["has_thermo"]),
        })

    # fuel index, mapped through canonical IDs
    key_to_cid = {k: v["canonical_id"] for k, v in canon["species"].items()}
    by_fuel = defaultdict(list)
    for e in entries:
        for f in e["fuels"]:
            by_fuel[key_to_cid.get(f, f)].append(e["mech_id"])

    registry = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "hub_root": ".",
        "raw_root": raw_rel,
        "canonical_species": "species_canonical.json",
        "mechanisms": entries,
        "by_fuel": {k: sorted(v) for k, v in sorted(by_fuel.items())},
        "stats": {
            "n_mechanisms": len(entries),
            "precompiled": counts["precompiled"],
            "by_source": dict(Counter(e["source"] for e in entries)),
            "n_duplicate_aliases": sum(len(v) for v in dups.values()),
        },
    }
    (HUB / "registry.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=1), encoding="utf-8")

    build_case(canon)
    print(json.dumps(registry["stats"], indent=1))


def build_case(canon: dict):
    case = HUB / "cases" / "butane_flow_2021"
    case.mkdir(parents=True, exist_ok=True)
    cid = {k: v["canonical_id"] for k, v in canon["species"].items()}

    # experiment: prefer an existing hub CSV, else the old report
    hub_exp = case / "experiment.csv"
    src = hub_exp if hub_exp.exists() else (
        REPORTS / "experiment_signals.csv" if (REPORTS / "experiment_signals.csv").exists()
        else HUB / "_build" / "experiment_signals.csv")
    rows = []
    alias = {}
    for k, v in canon["species"].items():
        for a in v["aliases"]:
            alias[a.upper()] = v["canonical_id"]
    if src.exists():
        for r in csv.DictReader(open(src, encoding="utf-8-sig")):
            if "folder" in r and r.get("folder") != "9.8-500":
                continue
            rows.append({
                "species": r["species"],
                "canonical_id": alias.get(r["species"].upper(), ""),
                "temperature_C": r["temperature_C"],
                "signal_mean": r["signal_mean"],
                "signal_std": r["signal_std"],
                "n": r["n"],
            })
        if not hub_exp.exists():
            with open(case / "experiment.csv", "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader(); w.writerows(rows)

    temps = sorted({float(r["temperature_C"]) + 273.15 for r in rows}) if rows else [773.15, 1023.15]
    case_yaml = {
        "meta": {"case_id": "butane_flow_2021", "regime": "oxidation",
                 "description": "n-butane oxidation in an atmospheric flow reactor; synchrotron VUV TOF-MS"},
        "reactants": [
            {"name": "n-butane", "canonical_id": cid["c4h10"], "smiles": "CCCC",
             "mole_fraction": 0.005, "role": "fuel"},
            {"name": "oxygen", "canonical_id": cid["o2"], "smiles": "O=O",
             "mole_fraction": 0.0325, "role": "oxidizer"},
            {"name": "argon", "canonical_id": cid["ar"], "smiles": "[Ar]",
             "mole_fraction": 0.9625, "role": "bath_gas"},
        ],
        "reactor": {"type": "PFR_0D", "pressure_atm": 1.0, "residence_time_s": 2.0,
                    "temperature_K": {"mode": "sweep", "values": temps}},
        "experiment": {"data_csv": "experiment.csv", "x_column": "temperature_C",
                       "targets": [
                           {"csv_col": "C4H10", "canonical_id": cid["c4h10"]},
                           {"csv_col": "O2", "canonical_id": cid["o2"]},
                           {"csv_col": "C4H8", "canonical_id": cid["c4h8"]},
                           {"csv_col": "C3H6", "canonical_id": cid["c3h6"]},
                           {"csv_col": "C2H4", "canonical_id": cid["c2h4"]},
                           {"csv_col": "HCHO", "canonical_id": cid["hcho"]},
                           {"csv_col": "C2H2", "canonical_id": cid["c2h2"]},
                           {"csv_col": "CH4", "canonical_id": cid["ch4"]},
                           {"csv_col": "C4H6", "canonical_id": cid["c4h6"]},
                           {"csv_col": "C3H4", "canonical_id": cid["c3h4"]},
                           {"csv_col": "CH3OH", "canonical_id": cid["ch3oh"]},
                           {"csv_col": "C2H5OH", "canonical_id": cid["c2h5oh"]},
                           {"csv_col": "C2H3OH/CH3CHO", "canonical_id": cid["ch3cho"]},
                           {"csv_col": "C2H5CHO/CH3COCH3", "canonical_id": cid["c3h6o"]},
                       ]},
        "selection": {"fuel": cid["c4h10"], "fuel_key": "butane", "target": "speciation",
                      "T_range_K": [min(temps), max(temps)], "top_k": 3, "max_species": None},
    }
    (case / "case.yaml").write_text(yaml.safe_dump(case_yaml, allow_unicode=True, sort_keys=False),
                                    encoding="utf-8")

    # results copied from the validated run
    res = case / "results"
    res.mkdir(exist_ok=True)
    for src_name, dst in [
        ("selection_butane.csv", "selection.csv"),
        ("validation.json", "validation.json"),
        ("comparison_spearman.csv", "comparison.csv"),
        ("comparison_top_mechanism.png", "comparison.png"),
    ]:
        p = REPORTS / src_name
        if p.exists() and not (res / dst).exists():
            shutil.copy2(p, res / dst)
    report = """# butane_flow_2021 — results

- Selection: `results/selection.csv` (top 5, structural scoring)
- Validation: `results/validation.json` (5/5 Cantera load; NUIGMech needs third-body flag)
- Comparison: `results/comparison.csv`, `results/comparison.png`
- Filtered summary: `../../mechanism_selector/reports/butane_comparison_filtered.md`

Simulation: isothermal 0-D PFR approximation, 0.5% fuel, Ar balance, tau=2 s.
Experiment: relative VUV-TOF-MS signals; m/z 28/29/30/42/44 overlap; not absolute mole fractions.
"""
    if not (res / "report.md").exists():
        (res / "report.md").write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()