#!/usr/bin/env python
"""Rank mechanisms using only registry.json + meta.json (no Cantera import)."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]
OTHER_FUELS = ["methane", "ethane", "propane", "isobutane", "pentane", "hexane", "heptane",
               "octane", "isooctane", "decane", "dodecane", "ethylene", "propene", "butene",
               "isobutene", "methanol", "ethanol", "propanol", "butanol", "pentanol",
               "isopentanol", "dimethyl ether", "ammonia", "toluene", "benzene", "cyclohexane",
               "methylcyclohexane", "methyl decanoate", "methyl butanoate", "tnt", "hydrogen",
               "syngas", "furan", "acetone", "pentanone"]


def category_prior(fuel_key: str, text: str) -> float:
    text = text.lower()
    if re.search(r"(?<![a-z0-9])" + re.escape(fuel_key) + r"(?![a-z0-9])", text):
        return 1.0
    if fuel_key == "butane" and re.search(r"natural gas|c1[-_]?c4|c1c4|\bc4\b", text):
        return 0.90
    if fuel_key == "butane" and "alkane" in text:
        return 0.85
    if re.search(r"aramco|nuig|creck|polimi|ramec|gdfkin|san diego|\busc\b|\bllnl\b", text):
        return 0.88
    if re.search(r"butanol|ethanol|methanol|ethylene|ammonia|aromatic|furan|ester|ether|ketone|tnt|organophosphorus|surrogate|cycloalkane|carbonate|hydrogen|syngas|reburning|methane", text):
        return 0.72
    return 0.80


def size_score(n: int, max_species: int | None) -> float:
    if max_species:
        return 1.0 if n <= max_species else max(n, 1) / max_species * 0.3
    if n < 30:
        return 0.5
    if n <= 3000:
        return 1.0
    if n <= 6000:
        return 0.85
    return 0.70


def recency(year: int | None) -> float:
    return max(0.0, min(1.0, ((year or 0) - 1998) / 28.0)) if year else 0.5


def other_fuel_penalty(text: str) -> float:
    text = text.lower()
    return 0.25 if any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text)
                       for w in OTHER_FUELS) else 0.0


def select(registry: dict, fuel_key: str, target: str = "speciation",
           T_range: tuple[float, float] | None = None,
           require_transport: bool | None = None,
           require_nox: bool = False, max_species: int | None = None,
           top_k: int = 10, only_precompiled: bool = False) -> list[dict]:
    need_transport = (target == "flame") if require_transport is None else require_transport
    out = []
    for e in registry["mechanisms"]:
        if fuel_key not in e["fuels"]:
            continue
        if only_precompiled and not e["precompiled"]:
            continue
        meta_path = HUB / e["meta"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        flags = meta["selection"]["variant_flags"]
        if require_nox and not meta["selection"]["has_nitrogen"]:
            continue
        if need_transport and not e["has_transport"]:
            continue
        if "carbonfree" in flags and fuel_key not in ("hydrogen", "ammonia", "syngas"):
            continue
        if "highT" in flags and T_range and T_range[0] < 950:
            continue
        if meta.get("T_range_K"):
            lo, hi = meta["T_range_K"]
            if T_range and (T_range[1] < lo * 0.9 or T_range[0] > hi * 1.1):
                continue

        st = meta["selection"]["fuel_stats"].get(fuel_key, {})
        rx = int(st.get("rx_fuel_reactant", st.get("rx_fuel", 0)))
        spec = int(st.get("specific_count", 0))
        rx_score = min(1.0, rx / 25.0)
        spec_score = 1.0 if not st else min(1.0, spec / 12.0)
        comp = 0.5 + 0.5 * (1 if (e["has_transport"] or not need_transport) else 0)
        text = f"{e['category']} {e['display_name']} {e['path']}"
        cat = category_prior(fuel_key, text)

        score = (0.22 + 0.16 * rx_score + 0.18 * spec_score + 0.10 * size_score(e["n_species"], max_species)
                 + 0.12 * cat + 0.10 * comp + 0.06 * recency(e["year"])
                 + 0.06 * (1.0 if e["source"].startswith("Galway") else 0.95 if e["source"].startswith("LLNL") else 0.90))
        if cat >= 1.0:
            score += 0.04
        score -= other_fuel_penalty(text)
        if rx < 5:
            score -= 0.15
        if "optimized" in flags:
            score -= 0.03
        if "reduced" in flags:
            score -= 0.08
        if "highT" in flags:
            score -= 0.12
        if "lowP" in flags and target != "flame":
            score -= 0.03
        if e["precompiled"]:
            score += 0.03
        out.append({
            "mech_id": e["mech_id"], "display_name": e["display_name"], "source": e["source"],
            "category": e["category"], "year": e["year"], "score": round(min(score, 1.0), 4),
            "n_species": e["n_species"], "n_reactions_chemkin": e["n_reactions_chemkin"],
            "n_reactions_cantera": e["n_reactions_cantera"],
            "has_transport": e["has_transport"], "precompiled": e["precompiled"],
            "build_status": e["build_status"], "variant_flags": flags,
            "rx_fuel_reactant": rx, "specific_count": spec,
            "category_prior": cat, "mech_yaml": e["mech_yaml"],
            "species_map": e["species_map"], "meta": e["meta"],
        })
    return sorted(out, key=lambda x: (-x["score"], x["n_species"]))[:top_k]

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--registry", default=str(HUB / "registry.json"))
    ap.add_argument("--fuel", required=True, help="fuel key, e.g. butane")
    ap.add_argument("--target", default="speciation")
    ap.add_argument("--tmin", type=float, default=None)
    ap.add_argument("--tmax", type=float, default=None)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--max-species", type=int, default=None)
    ap.add_argument("--runnable", action="store_true",
                    help="only mechanisms with a loadable mech.yaml")
    ap.add_argument("--json-out", default=None)
    a = ap.parse_args()
    reg = json.loads(Path(a.registry).read_text(encoding="utf-8"))
    trange = (a.tmin, a.tmax) if (a.tmin is not None and a.tmax is not None) else None
    rows = select(reg, a.fuel, a.target, trange,
                  max_species=a.max_species, top_k=a.top,
                  only_precompiled=a.runnable)
    for x in rows:
        print(f"{x['score']:.3f}  {x['mech_id']:48s} sp={x['n_species']:5d} "
              f"pre={x['precompiled']}  {','.join(x['variant_flags'])}")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
