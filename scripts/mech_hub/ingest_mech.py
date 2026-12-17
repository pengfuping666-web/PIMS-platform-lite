#!/usr/bin/env python
"""Tolerant mechanism ingestion and registry reindexing.

Modes
-----
* ``--from-hub``  reindex an existing hub (preserves ``registry.source.json``)
* ``--mech``      ingest one Chemkin/YAML mechanism
* ``--batch-dir`` ingest every ``*.inp`` / ``*.dat`` / ``*.yaml`` / ``*.yml``

Failures are recorded as ``status=failed`` with ``error_stage`` and
``error_message``; they are never presented as ready mechanisms.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import typer
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HUB = PROJECT_ROOT / "mech_hub"
DEFAULT_ANCHOR = PROJECT_ROOT / "scripts" / "species_canonical_anchor.json"

app = typer.Typer(add_completion=False)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_anchor(path: Path = DEFAULT_ANCHOR) -> dict[str, Any]:
    payload = _load_json(path)
    species = payload.get("species", [])
    by_id = {s["canonical_id"]: s for s in species}
    by_alias: dict[str, dict[str, Any]] = {}
    for entry in species:
        aliases = [entry.get("name", ""), *entry.get("aliases", [])]
        for alias in aliases:
            if alias:
                by_alias[str(alias).strip().lower()] = entry
    return {"payload": payload, "species": species, "by_id": by_id, "by_alias": by_alias}


def _meta_for(hub_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    rel = entry.get("meta")
    if not rel:
        path = hub_dir / str(entry.get("path", "")) / "meta.json"
    else:
        path = hub_dir / str(rel)
    if path.exists():
        try:
            return _load_json(path)
        except Exception:
            return {}
    return {}


def _species_map_for(hub_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    rel = entry.get("species_map")
    path = hub_dir / str(rel) if rel else hub_dir / str(entry.get("path", "")) / "species_map.json"
    if path.exists():
        try:
            return _load_json(path)
        except Exception:
            return {}
    return {}


def _as_range(value: Any) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return [float(value[0]), float(value[1])]
        except (TypeError, ValueError):
            return None
    return None


def normalize_entry(hub_dir: Path, entry: dict[str, Any], anchor_ids: set[str]) -> dict[str, Any]:
    meta = _meta_for(hub_dir, entry)
    smap = _species_map_for(hub_dir, entry)
    raw_status = entry.get("status") or entry.get("build_status")
    build = meta.get("build", {}) if isinstance(meta.get("build"), dict) else {}
    mech_yaml = entry.get("mech_yaml")
    if not mech_yaml:
        candidate = hub_dir / str(entry.get("path", "")) / "mech.yaml"
        mech_yaml = str(candidate.relative_to(hub_dir)) if candidate.exists() else None
    status = "ready" if raw_status in ("ready", "ok", "success") and mech_yaml else "failed"

    error_stage = entry.get("error_stage")
    error_message = entry.get("error_message")
    if status == "failed":
        error_stage = error_stage or build.get("tool") or "ck2yaml"
        error_message = error_message or build.get("error") or entry.get("error") or "mechanism build failed"

    mapped = entry.get("mapped_core_species") or {}
    if not mapped and smap:
        c2i = smap.get("canonical_to_internal", {})
        mapped = {cid: list(names) for cid, names in c2i.items() if cid in anchor_ids}

    regimes = entry.get("regimes", meta.get("regime"))
    if isinstance(regimes, str):
        regimes = [regimes]
    if regimes is not None and not isinstance(regimes, list):
        regimes = None

    return {
        "mech_id": entry["mech_id"],
        "display_name": entry.get("display_name"),
        "path": entry.get("path", ""),
        "mech_yaml": mech_yaml,
        "species_map": entry.get("species_map"),
        "meta": entry.get("meta"),
        "status": status,
        "error_stage": error_stage,
        "error_message": error_message,
        "curated": bool(entry.get("curated", meta.get("curated", False))),
        "regimes": regimes,
        "T_range_K": _as_range(entry.get("T_range_K", meta.get("T_range_K"))),
        "P_range_atm": _as_range(entry.get("P_range_atm", meta.get("P_range_atm"))),
        "mapped_core_species": mapped,
        "n_species": entry.get("n_species", meta.get("counts", {}).get("n_species")),
        "n_reactions_cantera": entry.get(
            "n_reactions_cantera", meta.get("counts", {}).get("n_reactions_cantera")
        ),
        "n_reactions_chemkin": entry.get(
            "n_reactions_chemkin", meta.get("counts", {}).get("n_reactions_chemkin")
        ),
        "source": entry.get("source", meta.get("source")),
        "category": entry.get("category", meta.get("category")),
        "year": entry.get("year", meta.get("year")),
        "fuels": entry.get("fuels", meta.get("fuels", [])) or [],
        "elements": entry.get("elements", meta.get("elements", [])) or [],
        "precompiled": bool(entry.get("precompiled", status == "ready")),
        "has_transport": entry.get("has_transport", meta.get("has_transport")),
        "has_thermo": entry.get("has_thermo", meta.get("has_thermo")),
    }


def reindex_hub(hub_dir: Path = DEFAULT_HUB, anchor_path: Path = DEFAULT_ANCHOR) -> dict[str, Any]:
    hub_dir = Path(hub_dir).resolve()
    registry_path = hub_dir / "registry.json"
    if not registry_path.exists():
        raise FileNotFoundError(f"registry not found: {registry_path}")
    source_path = hub_dir / "registry.source.json"
    if not source_path.exists():
        shutil.copy2(registry_path, source_path)
    source = _load_json(source_path)
    entries = source.get("mechanisms", source if isinstance(source, list) else [])
    anchor = load_anchor(anchor_path)
    anchor_ids = set(anchor["by_id"])

    normalized = [normalize_entry(hub_dir, e, anchor_ids) for e in entries]
    ready = sum(1 for e in normalized if e["status"] == "ready")
    failed = sum(1 for e in normalized if e["status"] == "failed")
    by_source: dict[str, int] = {}
    for e in normalized:
        by_source[str(e.get("source"))] = by_source.get(str(e.get("source")), 0) + 1

    payload = {
        "schema_version": "2.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "hub_root": ".",
        "raw_root": source.get("raw_root"),
        "canonical_species": "species_canonical.json",
        "by_fuel": source.get("by_fuel", {}),
        "stats": {
            "n_mechanisms": len(normalized),
            "ready": ready,
            "failed": failed,
            "precompiled": sum(1 for e in normalized if e.get("precompiled")),
            "by_source": by_source,
        },
        "mechanisms": normalized,
    }
    _atomic_json(registry_path, payload)
    return {"hub_dir": str(hub_dir), "registry": str(registry_path), "stats": payload["stats"]}


def _sanitize_id(value: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in value.strip().lower())
    cleaned = cleaned.strip("._-")
    if not cleaned:
        raise ValueError("empty mechanism id")
    return cleaned[:120]


def _build_species_map(gas_names: Iterable[str], anchor: dict[str, Any]) -> dict[str, Any]:
    names = list(gas_names)
    lower_to_name = {n.lower(): n for n in names}
    c2i: dict[str, list[str]] = {}
    i2c: dict[str, str] = {}
    for entry in anchor["species"]:
        canonical = entry["canonical_id"]
        aliases = [entry.get("name", ""), *entry.get("aliases", [])]
        matched: list[str] = []
        for alias in aliases:
            internal = lower_to_name.get(str(alias).strip().lower())
            if internal and internal not in matched:
                matched.append(internal)
        if matched:
            c2i[canonical] = matched
            for internal in matched:
                i2c.setdefault(internal, canonical)
    mapped_internal = len(i2c)
    return {
        "canonical_to_internal": c2i,
        "internal_to_canonical": i2c,
        "coverage": {
            "mapped_internal": mapped_internal,
            "total_internal": len(names),
            "mapped_canonical": len(c2i),
            "total_canonical": len(anchor["species"]),
        },
        "unmapped_count": max(0, len(names) - mapped_internal),
        "unmapped_sample": [n for n in names if n not in i2c][:50],
        # Full internal name list: lets the selector honour raw_mech_name for
        # species that the canonical anchor cannot map (e.g. radicals).
        "raw_names": list(names),
        "mechanism_id": None,
        "canonical_species_file": str(DEFAULT_ANCHOR.name),
    }


def ingest_single(
    input_path: Path,
    hub_dir: Path = DEFAULT_HUB,
    anchor_path: Path = DEFAULT_ANCHOR,
    mech_id: str | None = None,
    display_name: str | None = None,
    permissive: bool = True,
) -> dict[str, Any]:
    input_path = Path(input_path).resolve()
    hub_dir = Path(hub_dir).resolve()
    if not input_path.exists():
        raise FileNotFoundError(input_path)
    mid = _sanitize_id(mech_id or input_path.stem)
    mech_dir = hub_dir / "mechanisms" / mid
    mech_dir.mkdir(parents=True, exist_ok=True)
    mech_yaml = mech_dir / "mech.yaml"
    anchor = load_anchor(anchor_path)
    meta: dict[str, Any] = {
        "mech_id": mid,
        "display_name": display_name or input_path.stem,
        "source": "local_ingest",
        "category": None,
        "year": None,
        "format": "cantera-yaml" if input_path.suffix.lower() in (".yaml", ".yml") else "chemkin",
        "paths": {"mechanism": "mech.yaml", "species_map": "species_map.json", "meta": "meta.json"},
        "source_files": {"mechanism": input_path.name},
        "counts": {},
        "elements": [],
        "fuels": [],
        "selection": {},
        "regime": None,
        "T_range_K": None,
        "P_range_atm": None,
        "priority": None,
        "build": {"status": "failed", "tool": "ck2yaml", "cantera": None, "error": None},
    }
    error_stage: str | None = None
    error_message: str | None = None

    try:
        if input_path.suffix.lower() in (".yaml", ".yml"):
            shutil.copy2(input_path, mech_yaml)
            meta["build"]["tool"] = "source-yaml"
        else:
            cmd = ["ck2yaml", "--input", str(input_path), "--output", str(mech_yaml)]
            if permissive:
                cmd.append("--permissive")
            proc = subprocess.run(cmd, cwd=str(mech_dir), capture_output=True, text=True, timeout=600)
            if proc.returncode != 0 or not mech_yaml.exists():
                raise RuntimeError((proc.stderr or proc.stdout or "ck2yaml failed").strip())

        import cantera as ct

        gas = ct.Solution(str(mech_yaml))
        meta["build"].update(
            {
                "status": "ok",
                "cantera": ct.__version__,
                "yaml_sha256": None,
                "repair": meta["build"].get("tool"),
                "dropped_reactions": [],
            }
        )
        meta["counts"] = {
            "n_species": gas.n_species,
            "n_reactions_cantera": gas.n_reactions,
            "n_reactions_chemkin": None,
        }
        meta["elements"] = list(gas.element_names)
        smap = _build_species_map(gas.species_names, anchor)
        smap["mechanism_id"] = mid
        _atomic_json(mech_dir / "species_map.json", smap)
        meta["species_map_coverage"] = smap["coverage"]
    except Exception as exc:  # noqa: BLE001 - failure is recorded, not hidden
        error_message = f"{type(exc).__name__}: {exc}"
        error_stage = "cantera_load" if mech_yaml.exists() else "ck2yaml"
        meta["build"]["status"] = "failed"
        meta["build"]["error"] = error_message
        if mech_yaml.exists():
            mech_yaml.unlink(missing_ok=True)

    _atomic_json(mech_dir / "meta.json", meta)
    entry = {
        "mech_id": mid,
        "display_name": meta["display_name"],
        "path": f"mechanisms/{mid}",
        "meta": f"mechanisms/{mid}/meta.json",
        "species_map": f"mechanisms/{mid}/species_map.json",
        "mech_yaml": f"mechanisms/{mid}/mech.yaml" if mech_yaml.exists() else None,
        "source": meta["source"],
        "category": meta["category"],
        "year": meta["year"],
        "n_species": meta["counts"].get("n_species"),
        "n_reactions_cantera": meta["counts"].get("n_reactions_cantera"),
        "n_reactions_chemkin": None,
        "elements": meta["elements"],
        "fuels": meta["fuels"],
        "precompiled": meta["build"]["status"] == "ok",
        "build_status": "ok" if meta["build"]["status"] == "ok" else "failed",
        "has_transport": None,
        "has_thermo": None,
        "error_stage": error_stage,
        "error_message": error_message,
        "curated": False,
        "T_range_K": None,
        "P_range_atm": None,
        "regimes": None,
    }

    registry_path = hub_dir / "registry.json"
    if registry_path.exists():
        payload = _load_json(registry_path)
        mechanisms = payload.get("mechanisms", payload if isinstance(payload, list) else [])
    else:
        payload = {"schema_version": "2.0", "mechanisms": []}
        mechanisms = []
    mechanisms = [m for m in mechanisms if m.get("mech_id") != mid] + [entry]
    payload["mechanisms"] = mechanisms
    payload["stats"] = {
        "n_mechanisms": len(mechanisms),
        "ready": sum(1 for m in mechanisms if (m.get("status") or m.get("build_status")) in ("ready", "ok")),
        "failed": sum(1 for m in mechanisms if (m.get("status") or m.get("build_status")) == "failed"),
    }
    _atomic_json(registry_path, payload)
    return normalize_entry(hub_dir, entry, set(anchor["by_id"]))


@app.command()
def main(
    mech: Path | None = typer.Option(None, "--mech", help="single mechanism file"),
    batch_dir: Path | None = typer.Option(None, "--batch-dir", help="directory of mechanism files"),
    from_hub: bool = typer.Option(False, "--from-hub", help="reindex an existing hub"),
    hub_dir: Path = typer.Option(DEFAULT_HUB, "--hub-dir"),
    anchor: Path = typer.Option(DEFAULT_ANCHOR, "--anchor"),
    mech_id: str | None = typer.Option(None, "--mech-id"),
    permissive: bool = typer.Option(True, "--permissive/--strict"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    if from_hub:
        result = reindex_hub(hub_dir, anchor)
        if json_output:
            typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            typer.echo(f"reindexed {result['stats']['n_mechanisms']} mechanisms: {result['stats']}")
        return

    inputs: list[Path] = []
    if mech:
        inputs.append(mech)
    if batch_dir:
        for suffix in ("*.inp", "*.dat", "*.yaml", "*.yml"):
            inputs.extend(sorted(Path(batch_dir).glob(suffix)))
    if not inputs:
        raise typer.BadParameter("provide --mech, --batch-dir or --from-hub")

    results = []
    for path in inputs:
        results.append(
            ingest_single(
                path,
                hub_dir=hub_dir,
                anchor_path=anchor,
                mech_id=mech_id if len(inputs) == 1 else None,
                permissive=permissive,
            )
        )
    if json_output:
        typer.echo(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            typer.echo(f"{r['mech_id']}: {r['status']} {r.get('error_stage') or ''}")


if __name__ == "__main__":
    app()