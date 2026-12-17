"""Read-only mechanism hub access.

The hub is a static data volume.  This module never writes to it.  It also
accepts the legacy v1 registry shape (``build_status`` / ``precompiled``) so
external hub copies remain readable after the in-project registry is reindexed.

``species_map.json`` may carry the full internal species list under
``raw_names`` (written by ``scripts/ingest_mech.py``).  When that key is
absent (the shipped 285-mechanism hub predates it), a fast, name-only scan of
the mechanism YAML provides the same fallback without a full Cantera parse.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

_SPECIES_HEADER = re.compile(r"^species:\s*$")
_TOP_LEVEL = re.compile(r"^\S")
_NAME_LINE = re.compile(r"^\s*-\s*name:\s*([^\s#]+)")


class MechStore:
    def __init__(self, hub_dir: Path):
        self.hub_dir = Path(hub_dir).resolve()
        self.registry_path = self.hub_dir / "registry.json"
        if not self.registry_path.exists():
            raise FileNotFoundError(f"mechanism registry not found: {self.registry_path}")
        self._entries: dict[str, dict[str, Any]] | None = None
        self._species_names: dict[str, set[str]] = {}
        self._species_maps: dict[str, dict[str, Any]] = {}
        self._names_stamp: dict[str, tuple[int, int]] = {}

    def _safe_path(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        path = (self.hub_dir / rel).resolve()
        if not path.is_relative_to(self.hub_dir):
            raise ValueError(f"path escapes mechanism hub: {rel}")
        return path

    @staticmethod
    def _normalize(entry: dict[str, Any]) -> dict[str, Any]:
        out = dict(entry)
        raw_status = out.get("status") or out.get("build_status")
        out["status"] = "ready" if raw_status in ("ready", "ok", "success") else "failed"
        if out.get("curated") is None:
            out["curated"] = bool(entry.get("curated", False))
        if out.get("mapped_core_species") is None:
            out["mapped_core_species"] = {}
        if out.get("fuels") is None:
            out["fuels"] = []
        if out.get("elements") is None:
            out["elements"] = []
        out.setdefault("precompiled", out["status"] == "ready")
        return out

    def load_registry(self, include_failed: bool = False) -> list[dict[str, Any]]:
        if self._entries is None:
            payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
            entries = payload.get("mechanisms", payload if isinstance(payload, list) else [])
            self._entries = {str(e["mech_id"]): self._normalize(e) for e in entries}
        values = list(self._entries.values())
        if include_failed:
            return values
        return [e for e in values if e.get("status") == "ready"]

    def get_entry(self, mech_id: str) -> dict[str, Any]:
        if self._entries is None:
            self.load_registry(include_failed=True)
        assert self._entries is not None
        try:
            return self._entries[mech_id]
        except KeyError as exc:
            raise KeyError(f"unknown mech_id: {mech_id}") from exc

    def stats(self) -> dict[str, Any]:
        entries = self.load_registry(include_failed=True)
        ready = sum(1 for e in entries if e.get("status") == "ready")
        failed = sum(1 for e in entries if e.get("status") == "failed")
        return {"n_mechanisms": len(entries), "ready": ready, "failed": failed}

    def resolve_mech_yaml(self, mech_id: str) -> Path:
        entry = self.get_entry(mech_id)
        path = self._safe_path(entry.get("mech_yaml"))
        if path is None or not path.exists():
            raise FileNotFoundError(f"mechanism YAML missing for {mech_id}")
        return path

    def resolve_species_map(self, mech_id: str) -> Path | None:
        entry = self.get_entry(mech_id)
        path = self._safe_path(entry.get("species_map"))
        return path if path is not None and path.exists() else None

    def load_species_map(self, mech_id: str) -> dict[str, Any]:
        if mech_id in self._species_maps:
            return self._species_maps[mech_id]
        path = self.resolve_species_map(mech_id)
        payload = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
        self._species_maps[mech_id] = payload
        return payload

    def load_meta(self, mech_id: str) -> dict[str, Any]:
        entry = self.get_entry(mech_id)
        path = self._safe_path(entry.get("meta"))
        if path is None or not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _scan_yaml_species_names(path: Path) -> set[str]:
        """Extract ``- name:`` entries from the species block without parsing."""

        text = path.read_text(encoding="utf-8", errors="replace")
        names: set[str] = set()
        in_species = False
        for line in text.splitlines():
            if not in_species:
                if _SPECIES_HEADER.match(line):
                    in_species = True
                continue
            stripped = line.lstrip()
            if _TOP_LEVEL.match(line) and not stripped.startswith("-"):
                break
            match = _NAME_LINE.match(line)
            if match:
                names.add(match.group(1).strip("'\""))
        return names

    def load_species_names(self, mech_id: str) -> set[str]:
        """All internal species names, preferring ``species_map.raw_names``."""

        path = self.resolve_mech_yaml(mech_id)
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._species_names.get(mech_id)
        if cached is not None and self._names_stamp.get(mech_id) == stamp:
            return cached

        species_map = self.load_species_map(mech_id)
        raw_names = species_map.get("raw_names") or []
        if raw_names:
            names = {str(name) for name in raw_names}
        else:
            names = self._scan_yaml_species_names(path)
            if not names:
                payload = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
                names = set()
                for item in (payload or {}).get("species", []) or []:
                    if isinstance(item, str):
                        names.add(item)
                    elif isinstance(item, dict) and "name" in item:
                        names.add(str(item["name"]))
        self._species_names[mech_id] = names
        self._names_stamp[mech_id] = stamp
        return names

    def list_mech_ids(self, include_failed: bool = False) -> list[str]:
        return [e["mech_id"] for e in self.load_registry(include_failed=include_failed)]