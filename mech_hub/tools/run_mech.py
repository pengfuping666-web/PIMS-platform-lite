#!/usr/bin/env python
"""Simulate one arbitrary hub mechanism against a case, independent of selection.

  python tools/run_mech.py --mech galway_alcohols_ethanol_2014 --case cases/butane_flow_2021/case.yaml
  python tools/run_mech.py --mech /path/to/mech.yaml --case ... --out results/adhoc

If the YAML is outside the hub, a species_map.json next to it is used when
present; otherwise a map is built from species_canonical.json on the fly.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

import cantera as ct
import matplotlib
import yaml

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HUB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB / "tools"))
from hubkit.species import load_canonical, map_species  # noqa: E402
from run_case import load_experiment, log_rmse, normalize, simulate, spearman  # noqa: E402


def resolve(arg: str) -> tuple[str, Path, dict]:
    reg = json.loads((HUB / "registry.json").read_text(encoding="utf-8"))
    for e in reg["mechanisms"]:
        if e["mech_id"] == arg:
            yaml_path = HUB / e["mech_yaml"] if e["mech_yaml"] else HUB / e["path"] / "mech.yaml"
            smap_path = HUB / e["species_map"]
            smap = json.loads(smap_path.read_text(encoding="utf-8")) if smap_path.exists() else None
            return e["mech_id"], yaml_path, smap
    p = Path(arg).expanduser().resolve()
    yaml_path = p / "mech.yaml" if p.is_dir() else p
    smap_path = yaml_path.parent / "species_map.json"
    smap = json.loads(smap_path.read_text(encoding="utf-8")) if smap_path.exists() else None
    if smap is None and yaml_path.exists():
        gas = ct.Solution(str(yaml_path))
        canon = load_canonical(HUB / "species_canonical.json")
        smap = map_species(gas.species_names, canon)
    return yaml_path.parent.name, yaml_path, smap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mech", required=True, help="hub mech_id or path to a YAML")
    ap.add_argument("--case", default=str(HUB / "cases" / "butane_flow_2021" / "case.yaml"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    mech_id, yaml_path, smap = resolve(a.mech)
    if not yaml_path.exists():
        raise SystemExit(f"{mech_id}: no {yaml_path}; precompile it first "
                         f"(tools/precompile.py --ids {mech_id} or tools/precompile_all.py)")
    if not smap:
        raise SystemExit(f"{mech_id}: no species_map.json and could not build one")

    case_file = Path(a.case)
    case = yaml.safe_load(case_file.read_text(encoding="utf-8"))
    exp = load_experiment(case_file.parent / case["experiment"]["data_csv"])
    targets = {t["canonical_id"]: t.get("csv_col", t["canonical_id"])
               for t in case["experiment"]["targets"]}

    try:
        prof = simulate(yaml_path, smap, case, label=mech_id)
    except KeyError as exc:
        raise SystemExit(f"{mech_id}: case incompatible with this mechanism: {exc}") from None
    gas = ct.Solution(str(yaml_path))

    rows = []
    for cid, label in targets.items():
        if cid not in exp:
            continue
        ts = sorted(set(exp[cid]) & {t - 273.15 for t in prof})
        if len(ts) < 4:
            continue
        e = [exp[cid][t] for t in ts]
        m = [prof[t + 273.15][cid] for t in ts]
        if max(e) <= 0 or max(m) <= 0:
            continue
        rho = spearman(e, m)
        if math.isnan(rho):
            continue
        rows.append({"mech_id": mech_id, "species": label, "canonical_id": cid,
                     "rho": round(rho, 3), "log_rmse_norm": round(log_rmse(e, m), 3),
                     "exp_peak_T_C": ts[e.index(max(e))], "sim_peak_T_C": ts[m.index(max(m))]})

    outdir = Path(a.out) if a.out else case_file.parent / "results" / f"adhoc_{mech_id}"
    outdir.mkdir(parents=True, exist_ok=True)
    with open(outdir / "comparison.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["mech_id", "species", "canonical_id", "rho",
                                          "log_rmse_norm", "exp_peak_T_C", "sim_peak_T_C"])
        w.writeheader(); w.writerows(rows)

    mean_rho = sum(r["rho"] for r in rows) / len(rows) if rows else None
    lines = [f"# {mech_id}", "",
             f"- Cantera: {gas.n_species} species, {gas.n_reactions} reactions",
             f"- mean Spearman rho: {mean_rho:+.3f}" if mean_rho is not None else "- no comparable species",
             "", "| species | rho | log-RMSE(norm) | exp peak °C | sim peak °C |",
             "|---|---:|---:|---:|---:|"]
    for r in sorted(rows, key=lambda x: -x["rho"]):
        lines.append(f"| {r['species']} | {r['rho']:+.3f} | {r['log_rmse_norm']:.3f} | "
                     f"{r['exp_peak_T_C']:.1f} | {r['sim_peak_T_C']:.1f} |")
    (outdir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    ids = [t["canonical_id"] for t in case["experiment"]["targets"]]
    labels = [t.get("csv_col", t["canonical_id"]) for t in case["experiment"]["targets"]]
    ncol = 3
    nrow = math.ceil(len(ids) / ncol)
    fig, axes = plt.subplots(nrow, ncol, figsize=(11, 3 * nrow), squeeze=False)
    for ax, cid, label in zip(axes.flat, ids, labels):
        if cid not in exp:
            ax.set_visible(False); continue
        ts = sorted(exp[cid])
        ax.plot(ts, normalize([exp[cid][t] for t in ts]), "o-", label="exp (rel.)")
        ms = [t for t in ts if t + 273.15 in prof]
        if ms:
            ax.plot(ms, normalize([prof[t + 273.15][cid] for t in ms]), "s--", label="sim")
        ax.set_title(label); ax.set_xlabel("T (°C)")
    axes.flat[0].legend()
    fig.suptitle(mech_id)
    fig.tight_layout()
    fig.savefig(outdir / "comparison.png", dpi=160)
    plt.close(fig)

    print(json.dumps({"mech_id": mech_id, "n_species_cantera": gas.n_species,
                      "n_reactions_cantera": gas.n_reactions,
                      "mean_rho": None if mean_rho is None else round(mean_rho, 3),
                      "n_compared": len(rows), "out": str(outdir)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()