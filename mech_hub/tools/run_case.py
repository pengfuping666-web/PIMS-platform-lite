#!/usr/bin/env python
"""Run a case.yaml: select mechanisms, simulate, compare with experiment."""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import cantera as ct
import matplotlib
import yaml

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

HUB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HUB / "tools"))
from selector import select as select_mechanisms  # noqa: E402


def rank(v: list[float]) -> list[float]:
    order = sorted(range(len(v)), key=lambda i: v[i])
    out = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[order[k]] = avg
        i = j + 1
    return out


def spearman(a: list[float], b: list[float]) -> float:
    if len(a) < 4:
        return float("nan")
    ra, rb = rank(a), rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    den = math.sqrt(sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb))
    return num / den if den else float("nan")


def normalize(v: list[float]) -> list[float]:
    lo, hi = min(v), max(v)
    return [0.0] * len(v) if hi <= lo else [(x - lo) / (hi - lo) for x in v]


def log_rmse(a: list[float], b: list[float]) -> float:
    aa, bb = normalize(a), normalize(b)
    eps = 1e-3
    return math.sqrt(sum((math.log10(x + eps) - math.log10(y + eps)) ** 2
                         for x, y in zip(aa, bb)) / len(aa))


def load_experiment(path: Path) -> dict[str, dict[float, float]]:
    out = defaultdict(dict)
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        cid = (r.get("canonical_id") or "").strip()
        if cid:
            out[cid][float(r["temperature_C"])] = float(r["signal_mean"])
    return dict(out)


def simulate(yaml_path: Path, smap: dict, case: dict, label: str = "") -> dict[float, dict[str, float]]:
    gas = ct.Solution(str(yaml_path))
    c2i = smap["canonical_to_internal"]

    mf = {}
    balance = None
    for r in case["reactants"]:
        cid = r["canonical_id"]
        names = c2i.get(cid)
        if not names:
            raise KeyError(f"reactant {r['name']} ({cid}) not mapped in {label or yaml_path}")
        frac = r["mole_fraction"]
        if frac == "balance":
            balance = names[0]
        else:
            mf[names[0]] = float(frac)
    if balance:
        mf[balance] = 1.0 - sum(mf.values())

    P = float(case["reactor"]["pressure_atm"]) * ct.one_atm
    tau = float(case["reactor"]["residence_time_s"])
    temps = case["reactor"]["temperature_K"]["values"]
    targets = [t["canonical_id"] for t in case["experiment"]["targets"]]

    out = {}
    for T in temps:
        gas.TPX = float(T), P, mf
        reactor = ct.IdealGasConstPressureReactor(gas, energy="off", clone=False)
        net = ct.ReactorNet([reactor])
        net.rtol, net.atol = 1e-6, 1e-14
        net.max_time_step = min(0.05, tau / 20)
        net.advance(tau)
        y = {name: reactor.phase.Y[i] for i, name in enumerate(gas.species_names)}
        out[float(T)] = {cid: sum(y.get(n, 0.0) for n in c2i.get(cid, [])) for cid in targets}
    return out


def main(case_path: str, output_dir: str | None = None):
    case_file = Path(case_path)
    case = yaml.safe_load(case_file.read_text(encoding="utf-8"))
    outdir = Path(output_dir) if output_dir else case_file.parent / "results"
    outdir.mkdir(parents=True, exist_ok=True)

    registry = json.loads((HUB / "registry.json").read_text(encoding="utf-8"))
    sel_cfg = case["selection"]
    T = sel_cfg.get("T_range_K")
    if not T:
        temps = case["reactor"]["temperature_K"]["values"]
        T = [min(temps), max(temps)]
    selected = select_mechanisms(registry, sel_cfg["fuel_key"], sel_cfg.get("target", "speciation"),
                      tuple(T), max_species=sel_cfg.get("max_species"),
                      top_k=int(sel_cfg.get("top_k", 3)), only_precompiled=True)
    (outdir / "selection.json").write_text(
        json.dumps(selected, ensure_ascii=False, indent=1), encoding="utf-8")

    exp = load_experiment(case_file.parent / case["experiment"]["data_csv"])
    targets = {t["canonical_id"]: t.get("csv_col", t["canonical_id"])
               for t in case["experiment"]["targets"]}
    rows, summary, profiles = [], [], {}

    for s in selected:
        meta = json.loads((HUB / s["meta"]).read_text(encoding="utf-8"))
        if not s["mech_yaml"]:
            summary.append({"mech_id": s["mech_id"], "status": "not_precompiled", "mean_rho": None})
            continue
        smap = json.loads((HUB / s["species_map"]).read_text(encoding="utf-8"))
        try:
            prof = simulate(HUB / s["mech_yaml"], smap, case)
        except Exception as e:  # noqa: BLE001
            summary.append({"mech_id": s["mech_id"], "status": f"failed: {e}", "mean_rho": None})
            continue
        profiles[s["mech_id"]] = prof
        rhos = []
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
            rhos.append(rho)
            rows.append({"mech_id": s["mech_id"], "species": label, "canonical_id": cid,
                         "rho": round(rho, 3), "log_rmse_norm": round(log_rmse(e, m), 3),
                         "exp_peak_T_C": ts[e.index(max(e))],
                         "sim_peak_T_C": ts[m.index(max(m))]})
        summary.append({"mech_id": s["mech_id"], "status": "ok",
                        "mean_rho": round(sum(rhos) / len(rhos), 3) if rhos else None,
                        "n_species": len(rhos)})

    with open(outdir / "comparison.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["mech_id", "species", "canonical_id", "rho",
                                          "log_rmse_norm", "exp_peak_T_C", "sim_peak_T_C"])
        w.writeheader(); w.writerows(rows)

    ok = [s for s in summary if s["status"] == "ok" and s["mean_rho"] is not None]
    lines = ["# Case results", "", "| mechanism | status | mean Spearman rho | species |",
             "|---|---|---:|---:|"]
    for s in summary:
        rho = "" if s["mean_rho"] is None else f"{s['mean_rho']:+.3f}"
        lines.append(f"| {s['mech_id']} | {s['status']} | {rho} | {s.get('n_species', '')} |")
    (outdir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if ok and profiles:
        best = max(ok, key=lambda s: s["mean_rho"])
        prof = profiles[best["mech_id"]]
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
        fig.suptitle(f"best: {best['mech_id']}")
        fig.tight_layout()
        fig.savefig(outdir / "comparison.png", dpi=160)
        plt.close(fig)

    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print("wrote", outdir)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default=str(HUB / "cases" / "butane_flow_2021" / "case.yaml"))
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    main(a.case, a.out)