#!/usr/bin/env python
"""Precompile hub mechanisms to Cantera YAML, with repair and status reporting.

- Prefers an existing Cantera YAML from the ReSpecTh source when available.
- Falls back to ck2yaml (with --permissive).
- Repairs Fortran-style exponents without E (e.g. 1.5270+104 -> 1.5270E+104).
- Adds the Cantera third-body duplicate flag when needed.
- Writes per-mechanism meta.json and one final registry.json update.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import cantera as ct

HUB = Path(__file__).resolve().parents[1]
CK2YAML = Path(sys.executable).parent / "ck2yaml"
DB = HUB / "_build" / "source_index.sqlite"
REG = HUB / "registry.json"
REPAIR = HUB / "_build" / "repair"
LOG = HUB / "reports" / "precompile_report.csv"


def fix_tokens(line: str) -> str:
    """Insert E into numeric tokens like 1.5270+104 (letters untouched)."""
    parts = re.split(r"(\s+)", line)
    for i, tok in enumerate(parts):
        # allow a trailing / , or ; (LOW/ ... 4.8749+04/)
        m = re.fullmatch(r"([+-]?\d*\.\d+)([+-])(\d{1,3})([/,;]?)", tok)
        if m:
            parts[i] = f"{m.group(1)}E{m.group(2)}{m.group(3)}{m.group(4)}"
    return "".join(parts)


def repair_copy(src: Path, dst: Path, kind: str) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    lines = src.read_text(encoding="latin-1", errors="replace").splitlines()
    out = []
    in_thermo = False
    for line in lines:
        u = line.strip().upper()
        # Some Galway thermo files put a blank line between every NASA record
        # line; ck2yaml reads 4-line blocks and fails on the gaps.
        if kind == "thermo" and not line.strip():
            continue
        if u.startswith("THERMO"):
            in_thermo = True
        if u == "END" and in_thermo:
            in_thermo = False
        # Some LLNL thermo files contain two 80-column NASA records joined on
        # one line (missing newline). Split only when the 80th column is a
        # record index, which is the fixed-format signature.
        if kind == "thermo" and len(line) > 80 and line[79:80] in "1234":
            line = "\n".join(line[i:i + 80] for i in range(0, len(line), 80))
        # Truncated last NASA coefficient line (40-79 chars, 2+ exponents):
        # ck2yaml reads fixed 80-column records and otherwise drops the entry.
        elif kind == "thermo" and 40 < len(line) < 80 and line.startswith(" "):
            n_exp = len(re.findall(r"[Ee][+-]?\d", line))
            if n_exp >= 4:
                # truncated 4th NASA line: restore the 80-column record marker
                line = line.ljust(79)[:79] + "4"
        # Numeric tokens like 4.8749+04 can appear on reaction lines, LOW/REV
        # lines, and in thermo/transport data; the regex only matches full
        # numeric tokens, so applying it to every line is safe.
        fixed = fix_tokens(line)
        out.extend(fixed.split("\n"))
    dst.write_text("\n".join(out) + "\n", encoding="latin-1")
    return dst


def eq_key(equation: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Order-insensitive reaction key; Cantera may reverse the two sides."""
    parts = re.split(r"<=>|=>|=|->", equation, maxsplit=1)
    if len(parts) != 2:
        return ((), ())
    def side(s: str) -> tuple[str, ...]:
        toks = [t.strip() for t in re.split(r"\+|\s+", s) if t.strip()]
        return tuple(sorted(t for t in toks if not re.fullmatch(r"\d+(\.\d+)?", t)))
    return side(parts[0]), side(parts[1])


def drop_reaction(yaml_path: Path, equation: str) -> bool:
    """Remove one reaction item whose equation matches (rate is unsound in Cantera)."""
    lines = yaml_path.read_text(encoding="utf-8", errors="replace").splitlines()
    target = eq_key(equation)
    for i, line in enumerate(lines):
        s = line.strip()
        if not s.startswith("- equation:"):
            continue
        eq = s.split("equation:", 1)[1].split("#")[0].strip()
        if eq_key(eq) != target:
            continue
        indent = len(line) - len(line.lstrip())
        j = i + 1
        while j < len(lines):
            s2 = lines[j]
            if s2.strip() and (len(s2) - len(s2.lstrip())) <= indent and s2.lstrip().startswith("- "):
                break
            if s2.strip() and (len(s2) - len(s2.lstrip())) == 0 and not s2.startswith("-"):
                break
            j += 1
        del lines[i:j]
        yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    return False


def mark_all_duplicates(yaml_path: Path) -> bool:
    """Allow duplicate reaction entries; rates are still summed, nothing is dropped."""
    lines = yaml_path.read_text(encoding="utf-8", errors="replace").splitlines()
    out, changed, in_rx, i = [], False, False, 0
    while i < len(lines):
        line = lines[i]
        if line.strip() == "reactions:":
            in_rx = True
        elif in_rx and line and not line.startswith(" ") and line.strip() != "reactions:":
            in_rx = False
        if in_rx and line.strip().startswith("- equation:"):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("- "):
                j += 1
            block = lines[i:j]
            out.extend(block)
            if not any(x.strip().startswith("duplicate:") for x in block):
                out.append("  duplicate: true")
                changed = True
            i = j
            continue
        out.append(line)
        i += 1
    if changed:
        yaml_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return changed


def unmark_duplicate(yaml_path: Path, equation: str) -> bool:
    """Remove a stale 'duplicate: true' from a reaction with no actual duplicate."""
    lines = yaml_path.read_text(encoding="utf-8", errors="replace").splitlines()
    target = eq_key(equation)
    for i, line in enumerate(lines):
        if not line.strip().startswith("- equation:"):
            continue
        eq = line.strip().split("equation:", 1)[1].split("#")[0].strip()
        if eq_key(eq) != target:
            continue
        for j in range(i + 1, min(i + 8, len(lines))):
            if lines[j].strip() == "duplicate: true":
                del lines[j]
                yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                return True
            if lines[j].strip().startswith("- "):
                break
    return False


def strip_transport(yaml_path: Path) -> bool:
    """Remove per-species transport blocks; 0-D reactors do not need them."""
    text = yaml_path.read_text(encoding="utf-8", errors="replace")
    new = re.sub(r"\n  transport:\n(?:    [^\n]*\n)+", "\n", text)
    new = re.sub(r"(?m)^  transport: mixture-averaged$", "  transport: none", new)
    if new == text:
        return False
    yaml_path.write_text(new, encoding="utf-8")
    return True


def load_with_repairs(path: Path, dropped: list[str]) -> tuple[int, int, list[str]]:
    """Load a YAML, applying only local, recorded repairs (never silent).

    Handles three Cantera-3 strictness issues:
    - unsound PLOG rate at an irrelevant low pressure -> drop that reaction
    - undeclared duplicate third-body reactions -> mark-duplicate flag
    - invalid transport geometry for a lumped/condensed species -> drop transport
    """
    flags: list[str] = []
    for _ in range(12):
        try:
            gas = ct.Solution(str(path))
            return gas.n_species, gas.n_reactions, flags
        except ct.CanteraError as exc:
            msg = str(exc)
            if "GasTransportData" in msg and "transport-stripped" not in flags:
                if strip_transport(path):
                    flags.append("transport-stripped")
                    continue
            if "duplicate third body" in msg.lower() and "third-body-flag" not in flags:
                if add_third_body_flag(path):
                    flags.append("third-body-flag")
                    continue
            m = (re.search(r"reaction '([^']+)'", msg)
                 or re.search(r"number \d+ \(([^)]+)\)", msg))
            if "No duplicate found" in msg and m and unmark_duplicate(path, m.group(1)):
                if "duplicate-flag-removed" not in flags:
                    flags.append("duplicate-flag-removed")
                continue
            if ("checkDuplicates" in msg or "duplicate reaction" in msg.lower()) \
                    and "duplicate-marked" not in flags:
                if mark_all_duplicates(path):
                    flags.append("duplicate-marked")
                    continue
            if "Invalid rate coefficient" in msg and m and drop_reaction(path, m.group(1)):
                dropped.append(m.group(1))
                if "dropped-invalid-rate" not in flags:
                    flags.append("dropped-invalid-rate")
                continue
            raise
    ns, nr = load_ok(path)
    return ns, nr, flags


def add_third_body_flag(yaml_path: Path) -> bool:
    text = yaml_path.read_text(encoding="utf-8", errors="replace")
    if "explicit-third-body-duplicates" in text:
        return False
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "kinetics: gas":
            lines.insert(i + 1, line[: len(line) - len(line.lstrip())] +
                         "explicit-third-body-duplicates: mark-duplicate")
            yaml_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return True
    return False


def load_ok(path: Path):
    gas = ct.Solution(str(path))
    return gas.n_species, gas.n_reactions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--shard", default=None, help="i/n: process every n-th target starting at i")
    ap.add_argument("--no-registry", action="store_true",
                    help="only write per-mechanism meta; run tools/reconcile.py afterwards")
    ap.add_argument("--report", default=None, help="CSV report path (default reports/precompile_report.csv)")
    a = ap.parse_args()

    reg = json.loads(REG.read_text(encoding="utf-8"))
    raw_root = (HUB / reg["raw_root"]).resolve()
    REPAIR.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)

    # mechanism relative path -> existing Cantera YAML (ReSpecTh)
    yaml_by_mech = {}
    if DB.exists():
        con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
        for r in con.execute("SELECT mechanism_file, yaml_file FROM mechanisms WHERE yaml_file != ''"):
            try:
                rel = os.path.relpath(r["mechanism_file"], raw_root)
            except ValueError:
                continue
            yaml_by_mech[rel] = r["yaml_file"]
        con.close()

    targets = [e for e in reg["mechanisms"] if not e["precompiled"]]
    if a.ids:
        targets = [e for e in targets if e["mech_id"] in a.ids]
    if a.limit:
        targets = targets[:a.limit]
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        targets = [t for k, t in enumerate(targets) if k % n == i]

    rows = []
    t0 = time.time()
    for k, e in enumerate(targets, 1):
        mid = e["mech_id"]
        d = HUB / e["path"]
        meta_path = HUB / e["meta"]
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        out = d / "mech.yaml"
        status, err = "ok", ""
        repaired = ""
        dropped: list[str] = []
        try:
            # 1) use an existing Cantera YAML if the source provides one
            src_yaml = yaml_by_mech.get(meta["source_files"]["mechanism"])
            used_source = False
            if src_yaml and Path(src_yaml).exists():
                shutil.copy2(src_yaml, out)
                try:
                    ns, nr, flags = load_with_repairs(out, dropped)
                    repaired = "+".join(["source-yaml", *flags])
                    used_source = True
                except Exception:
                    used_source = False
                    out.unlink(missing_ok=True)
            if not used_source:
                mech = raw_root / meta["source_files"]["mechanism"]
                thermo = raw_root / meta["source_files"]["thermo"] if meta["source_files"].get("thermo") else None
                tran = raw_root / meta["source_files"]["transport"] if meta["source_files"].get("transport") else None
                repdir = REPAIR / mid
                mech_use = repair_copy(mech, repdir / mech.name, "mechanism")
                thermo_use = repair_copy(thermo, repdir / thermo.name, "thermo") if thermo and thermo.exists() else None
                tran_use = repair_copy(tran, repdir / tran.name, "transport") if tran and tran.exists() else None
                base = [str(CK2YAML), f"--input={mech_use}", f"--output={out}", "--permissive", "--quiet"]
                if thermo_use:
                    base.append(f"--thermo={thermo_use}")
                cmd = base + ([f"--transport={tran_use}"] if tran_use else [])
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=a.timeout)
                msg = proc.stdout + proc.stderr
                if not out.exists() and tran_use and "No transport data" in msg:
                    # transport is optional for 0-D ignition/flow; retry without it
                    out.unlink(missing_ok=True)
                    proc = subprocess.run(base, capture_output=True, text=True, timeout=a.timeout)
                    msg = proc.stdout + proc.stderr
                    if out.exists():
                        repaired = "transport-omitted"
                if not out.exists():
                    raise RuntimeError(msg[-1200:])
                ns, nr, flags = load_with_repairs(out, dropped)
                repaired = "+".join([p for p in [repaired, *flags] if p])
            meta["paths"]["mechanism"] = "mech.yaml"
            meta["format"] = "cantera-yaml"
            meta["counts"]["n_species_cantera"] = ns
            meta["counts"]["n_reactions_cantera"] = nr
            meta["build"] = {"status": "ok", "tool": "ck2yaml" if not repaired.startswith("source") else "source-yaml",
                             "cantera": ct.__version__,
                             "yaml_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
                             "on_demand": False, "error": None, "repair": repaired,
                             "dropped_reactions": dropped}
            e["precompiled"] = True
            e["mech_yaml"] = f"{e['path']}/mech.yaml"
            e["build_status"] = "ok"
            e["n_reactions_cantera"] = nr
        except Exception as exc:  # noqa: BLE001
            status = "failed"
            err = f"{type(exc).__name__}: {exc}"[:1200]
            if out.exists():
                out.unlink()
            meta["build"] = {"status": "failed", "tool": "ck2yaml", "cantera": ct.__version__,
                             "yaml_sha256": None, "on_demand": True, "error": err}
            e["precompiled"] = False
            e["mech_yaml"] = None
            e["build_status"] = "failed"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        rows.append({"mech_id": mid, "status": status, "n_species": e["n_species"],
                     "n_reactions_cantera": e.get("n_reactions_cantera"),
                     "repair": repaired + (f"+dropped:{len(dropped)}" if dropped else ""),
                     "error": err[:300]})
        if k % 10 == 0 or status != "ok":
            print(f"[{k}/{len(targets)}] {status:6s} {mid} ({time.time()-t0:.0f}s)", flush=True)

    report = Path(a.report) if a.report else LOG
    with open(report, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["mech_id", "status", "n_species",
                                          "n_reactions_cantera", "repair", "error"])
        w.writeheader(); w.writerows(rows)

    if not a.no_registry:
        reg["stats"]["precompiled"] = sum(1 for e in reg["mechanisms"] if e["precompiled"])
        reg["stats"]["failed"] = sum(1 for e in reg["mechanisms"] if e.get("build_status") == "failed")
        REG.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for r in rows if r["status"] == "ok")
    print(f"\ndone: {ok}/{len(rows)} ok in {time.time()-t0:.0f}s; report {report}")


if __name__ == "__main__":
    main()