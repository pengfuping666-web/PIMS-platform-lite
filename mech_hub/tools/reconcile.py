#!/usr/bin/env python
"""Reconcile registry.json with the per-mechanism meta.json / mech.yaml on disk.

Needed when several precompile workers run in parallel (each with --no-registry),
or when a run was interrupted after writing a YAML but before updating meta.

  python tools/reconcile.py [--verify]
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import cantera as ct

HUB = Path(__file__).resolve().parents[1]
REG = HUB / "registry.json"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true",
                    help="load every mech.yaml in Cantera (slow, ~seconds per mechanism)")
    a = ap.parse_args()

    reg = json.loads(REG.read_text(encoding="utf-8"))
    n_ok = n_fail = n_missing = 0
    newly_ok = []
    failures = []

    for e in reg["mechanisms"]:
        d = HUB / e["path"]
        meta_path = HUB / e["meta"]
        yaml_path = d / "mech.yaml"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

        if not yaml_path.exists():
            if meta.get("build", {}).get("status") == "ok":
                meta["build"] = {"status": "failed", "tool": meta["build"].get("tool"),
                                 "cantera": ct.__version__, "yaml_sha256": None,
                                 "on_demand": True, "error": "mech.yaml missing on disk"}
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            e["precompiled"] = False
            e["mech_yaml"] = None
            e["build_status"] = meta.get("build", {}).get("status", "not_built")
            n_missing += 1
            if e["build_status"] == "failed":
                n_fail += 1
                failures.append((e["mech_id"], meta["build"].get("error", "")[:200]))
            continue

        status = meta.get("build", {}).get("status")
        ok = status == "ok"
        ns = nr = None
        verify_error = None
        if not ok or a.verify:
            try:
                gas = ct.Solution(str(yaml_path))
                ns, nr = gas.n_species, gas.n_reactions
                ok = True
            except Exception as exc:  # noqa: BLE001
                ok = False
                verify_error = f"{type(exc).__name__}: {exc}"[:1000]
        if ok:
            if ns is None:
                ns = meta.get("counts", {}).get("n_species_cantera")
                nr = meta.get("counts", {}).get("n_reactions_cantera")
            if status != "ok":
                newly_ok.append(e["mech_id"])
                meta["paths"]["mechanism"] = "mech.yaml"
                meta["format"] = "cantera-yaml"
                meta.setdefault("counts", {})["n_species_cantera"] = ns
                meta["counts"]["n_reactions_cantera"] = nr
                meta["build"] = {"status": "ok", "tool": "reconciled",
                                 "cantera": ct.__version__,
                                 "yaml_sha256": hashlib.sha256(yaml_path.read_bytes()).hexdigest(),
                                 "on_demand": False, "error": None}
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            e["precompiled"] = True
            e["mech_yaml"] = f"{e['path']}/mech.yaml"
            e["build_status"] = "ok"
            e["n_reactions_cantera"] = nr
            n_ok += 1
        else:
            meta["build"] = {"status": "failed", "tool": meta.get("build", {}).get("tool", "ck2yaml"),
                             "cantera": ct.__version__, "yaml_sha256": None,
                             "on_demand": True, "error": verify_error or "failed verification"}
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            e["precompiled"] = False
            e["mech_yaml"] = None
            e["build_status"] = "failed"
            n_fail += 1
            failures.append((e["mech_id"], meta["build"]["error"][:200]))

    reg["stats"]["precompiled"] = n_ok
    reg["stats"]["failed"] = n_fail
    reg["stats"]["not_built"] = n_missing - n_fail
    reg["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    REG.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"ok={n_ok} failed={n_fail} missing={n_missing} recovered={len(newly_ok)}")
    if newly_ok:
        print("recovered:", ", ".join(newly_ok[:20]))
    for mid, err in failures:
        print(f"FAILED {mid}: {err}")


if __name__ == "__main__":
    main()