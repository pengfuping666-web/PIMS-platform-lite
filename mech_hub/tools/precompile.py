#!/usr/bin/env python
"""Convert selected hub mechanisms from Chemkin to mech.yaml.

Thin wrapper around precompile_all.py so that one-time and batch conversion
use exactly the same repair logic and provenance fields.

  python tools/precompile.py --ids galway_alkanes_natural_gas_to_including_nc5_2010
  python tools/precompile.py --all --limit 20
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()

    cmd = [sys.executable, "-I", str(HUB / "tools" / "precompile_all.py")]
    if a.ids:
        cmd += ["--ids", *a.ids]
    elif not a.all:
        ap.error("pass --ids or --all")
    if a.limit:
        cmd += ["--limit", str(a.limit)]
    raise SystemExit(subprocess.call(cmd))


if __name__ == "__main__":
    main()