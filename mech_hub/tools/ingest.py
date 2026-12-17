#!/usr/bin/env python
"""Add one mechanism to the hub.

Example:
  python tools/ingest.py --id my_fuel_2024 \
      --mechanism /path/mech.inp --thermo /path/therm.dat --transport /path/tran.dat \
      --display-name "My fuel mechanism (2024)" --source custom --category test \
      --year 2024 --fuel-key butane
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import cantera as ct

HUB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB / "tools"))
from hubkit.species import load_canonical, map_species  # noqa: E402

SRC_W = {"Galway_Mechanisms": 1.0, "LLNL_Mechanisms": 0.95, "ReSpecTh": 0.90}


def reaction_lines(path: Path) -> list[str]:
    out, inside = [], False
    for line in Path(path).read_text(encoding="latin-1", errors="replace").splitlines():
        s = line.split("!")[0].strip()
        if not s:
            continue
        u = s.upper()
        if u.startswith("REACTIONS"):
            inside = True; continue
        if u.startswith("TRANSPORT"):
            break
        if inside and "=" in s:
            out.append(s)
    return out


def fuel_stats(species: list[str], reactions: list[str], canon: dict, fuel_key: str) -> dict:
    entry = None
    for k, e in canon["species"].items():
        if k == fuel_key or fuel_key in [a.lower() for a in e["aliases"]]:
            entry = e; break
    if not entry:
        return {}
    names = [s for s in species if any(re.fullmatch(p, s, re.I) for p in entry["patterns"])] or \
            [s for s in species if s.upper() in {a.upper() for a in entry["aliases"]}]
    if not names:
        return {}
    pat = re.compile(r"(?<![A-Z0-9])(" + "|".join(re.escape(n) for n in names) + r")(?![A-Z0-9])", re.I)
    rx = rx_react = 0
    for line in reactions:
        if not pat.search(line):
            continue
        rx += 1
        parts = re.split(r"<=>|=>|=|->", line, maxsplit=1)
        if pat.search(parts[0]):
            rx_react += 1
    specific = sum(1 for s in species
                   if any(re.fullmatch(p, s, re.I) or re.search(p, s, re.I)
                          for p in entry.get("patterns", [])))
    return {"n_fuel_species": len(names), "rx_fuel": rx,
            "rx_fuel_reactant": rx_react, "rx_fuel_product": rx - rx_react,
            "specific_count": specific}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--mechanism", required=True)
    ap.add_argument("--thermo", default=None)
    ap.add_argument("--transport", default=None)
    ap.add_argument("--display-name", default=None)
    ap.add_argument("--source", default="custom")
    ap.add_argument("--category", default="imported")
    ap.add_argument("--year", type=int, default=None)
    ap.add_argument("--fuel-key", default=None, help="canonical key, e.g. c4h10 or butane")
    a = ap.parse_args()

    mid = re.sub(r"[^a-z0-9_]+", "_", a.id.lower()).strip("_")
    d = HUB / "mechanisms" / mid
    d.mkdir(parents=True, exist_ok=True)
    out = d / "mech.yaml"
    cmd = [str(Path(sys.executable).parent / "ck2yaml"), f"--input={a.mechanism}",
           f"--output={out}", "--permissive", "--quiet"]
    if a.thermo:
        cmd.append(f"--thermo={a.thermo}")
    if a.transport:
        cmd.append(f"--transport={a.transport}")
    subprocess.run(cmd, check=True)

    gas = ct.Solution(str(out))
    canon = load_canonical(HUB / "species_canonical.json")
    smap = map_species(gas.species_names, canon)
    smap.update({"mechanism_id": mid, "canonical_species_file": "../../species_canonical.json"})
    (d / "species_map.json").write_text(json.dumps(smap, ensure_ascii=False, indent=1), encoding="utf-8")

    fs = fuel_stats(gas.species_names, reaction_lines(Path(a.mechanism)), canon, a.fuel_key) if a.fuel_key else {}
    meta = {
        "mech_id": mid,
        "display_name": a.display_name or mid,
        "source": a.source, "category": a.category, "year": a.year,
        "format": "cantera-yaml",
        "paths": {"mechanism": "mech.yaml", "species_map": "species_map.json", "meta": "meta.json"},
        "source_files": {"mechanism": str(Path(a.mechanism).resolve()),
                         "thermo": str(Path(a.thermo).resolve()) if a.thermo else None,
                         "transport": str(Path(a.transport).resolve()) if a.transport else None,
                         "sha256": None},
        "source_url": None,
        "counts": {"n_species": gas.n_species, "n_reactions_chemkin": gas.n_reactions,
                   "n_reactions_cantera": gas.n_reactions, "n_species_cantera": gas.n_species},
        "elements": list(gas.element_names),
        "fuels": [a.fuel_key] if a.fuel_key else [],
        "selection": {"fuel_stats": {a.fuel_key: fs} if a.fuel_key else {},
                      "variant_flags": [], "category": a.category, "year": a.year,
                      "source_weight": SRC_W.get(a.source, 0.8),
                      "has_thermo": True, "has_transport": bool(a.transport),
                      "has_nitrogen": "N" in gas.element_names,
                      "has_aromatics": False},
        "species_map_coverage": smap["coverage"],
        "regime": None, "T_range_K": None, "P_range_atm": None, "priority": None,
        "build": {"status": "ok", "tool": "ck2yaml", "cantera": ct.__version__,
                  "yaml_sha256": None, "on_demand": False, "error": None},
        "duplicates": [],
    }
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    reg_path = HUB / "registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    reg["mechanisms"] = [e for e in reg["mechanisms"] if e["mech_id"] != mid]
    reg["mechanisms"].append({
        "mech_id": mid, "display_name": meta["display_name"], "path": f"mechanisms/{mid}",
        "meta": f"mechanisms/{mid}/meta.json", "species_map": f"mechanisms/{mid}/species_map.json",
        "mech_yaml": f"mechanisms/{mid}/mech.yaml", "source": a.source, "category": a.category,
        "year": a.year, "n_species": gas.n_species, "n_reactions_chemkin": gas.n_reactions,
        "n_reactions_cantera": gas.n_reactions, "elements": meta["elements"],
        "fuels": meta["fuels"], "precompiled": True, "build_status": "ok",
        "has_transport": bool(a.transport), "has_thermo": True,
    })
    # keep by_fuel consistent (map fuel key to its canonical ID where possible)
    cid = None
    for k, ent in canon["species"].items():
        if k == a.fuel_key or (a.fuel_key and a.fuel_key.lower() in [x.lower() for x in ent["aliases"]]):
            cid = ent["canonical_id"]; break
    if a.fuel_key:
        key = cid or a.fuel_key
        reg.setdefault("by_fuel", {}).setdefault(key, [])
        if mid not in reg["by_fuel"][key]:
            reg["by_fuel"][key].append(mid)
    reg["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    reg["stats"]["n_mechanisms"] = len(reg["mechanisms"])
    reg["stats"]["precompiled"] = sum(1 for e in reg["mechanisms"] if e["precompiled"])
    reg_path.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"added {mid}: {gas.n_species} species, {gas.n_reactions} reactions")


if __name__ == "__main__":
    main()