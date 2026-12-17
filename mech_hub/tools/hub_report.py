#!/usr/bin/env python
"""Write a status table for every hub mechanism from meta.json (authoritative)."""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]


def main():
    reg = json.loads((HUB / "registry.json").read_text(encoding="utf-8"))
    rows = []
    reasons = Counter()
    for e in reg["mechanisms"]:
        meta = json.loads((HUB / e["meta"]).read_text(encoding="utf-8"))
        build = meta.get("build") or {}
        err = (build.get("error") or "").strip().splitlines()
        reason = ""
        if err:
            reason = next((x.strip() for x in err if x.strip()), "")[:160]
            reasons[reason] += 1
        rows.append({
            "mech_id": e["mech_id"],
            "display_name": e.get("display_name", ""),
            "source": e["source"],
            "category": e.get("category", ""),
            "year": e.get("year") or "",
            "status": build.get("status", "not_built"),
            "n_species": e.get("n_species", ""),
            "n_reactions_cantera": e.get("n_reactions_cantera") or "",
            "repair": build.get("repair") or "",
            "n_dropped_reactions": len(build.get("dropped_reactions") or []),
            "transport": "yes" if e.get("has_transport") else "no",
            "error": reason,
        })

    out = HUB / "reports" / "mechanism_status.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)

    by_status = Counter(r["status"] for r in rows)
    repairs = Counter()
    for r in rows:
        if r["repair"]:
            for tag in r["repair"].split("+"):
                repairs[tag] += 1
    print("status:", dict(by_status))
    print("repairs:", dict(repairs))
    print("wrote", out)
    if reasons:
        print("top failure reasons:")
        for k, v in reasons.most_common(8):
            print(f"  {v:2d}  {k}")


if __name__ == "__main__":
    main()