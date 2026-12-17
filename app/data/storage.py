"""Run artifact storage under ``workspace/runs/<run_id>/``.

Writes are atomic (temp file + ``os.replace``) and every artifact is hashed
with SHA-256.  Each artifact is accompanied by a ``<name>.artifact.json``
sidecar that stores the complete ``ArtifactRef`` payload (including
``metadata``), so a process that lists artifacts from disk never loses the
case, ``quantity: relative_ion_signal`` or ``synthetic_demo`` provenance.

This module returns plain dictionaries; L3 wraps them in ``ArtifactRef`` so
that L1 does not depend on the schema layer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SIDECAR_SUFFIX = ".artifact.json"


def _check_token(value: str, label: str) -> str:
    if not _SAFE_TOKEN.match(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


class RunStorage:
    def __init__(self, workspace_dir: Path):
        self.workspace_dir = Path(workspace_dir).resolve()
        self.runs_dir = self.workspace_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)

    def run_dir(self, run_id: str) -> Path:
        return self.runs_dir / _check_token(run_id, "run_id")

    def create_run(self, run_id: str | None = None) -> str:
        if run_id is None:
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            run_id = f"run_{stamp}_{uuid.uuid4().hex[:8]}"
        _check_token(run_id, "run_id")
        directory = self.run_dir(run_id)
        (directory / "jobs").mkdir(parents=True, exist_ok=True)
        (directory / "tmp").mkdir(parents=True, exist_ok=True)
        run_file = directory / "run.json"
        if not run_file.exists():
            self._atomic_write_text(
                run_file,
                json.dumps(
                    {
                        "run_id": run_id,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "workspace_dir": str(self.workspace_dir),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
        return run_id

    def resolve(self, ref: dict[str, Any]) -> Path:
        run_dir = self.run_dir(str(ref["run_id"])).resolve()
        path = (run_dir / str(ref["rel_path"])).resolve()
        if not path.is_relative_to(run_dir):
            raise ValueError("artifact path escapes run directory")
        return path

    @staticmethod
    def sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    @classmethod
    def _atomic_write_text(cls, path: Path, text: str) -> None:
        cls._atomic_write_bytes(path, text.encode("utf-8"))

    def sidecar_path(self, run_id: str, rel_path: str) -> Path:
        return self.run_dir(run_id) / f"{rel_path}{SIDECAR_SUFFIX}"

    def _make_ref(
        self,
        run_id: str,
        artifact_id: str,
        kind: str,
        rel_path: str,
        metadata: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Hash the artifact and persist its sidecar atomically."""

        path = self.run_dir(run_id) / rel_path
        ref = {
            "run_id": run_id,
            "artifact_id": artifact_id,
            "kind": kind,
            "rel_path": rel_path,
            "sha256": self.sha256_file(path),
            "metadata": dict(metadata or {}),
        }
        self._atomic_write_text(
            self.sidecar_path(run_id, rel_path),
            json.dumps(ref, ensure_ascii=False, indent=2, default=str),
        )
        return ref

    def write_parquet(
        self,
        run_id: str,
        artifact_id: str,
        kind: str,
        df: pd.DataFrame,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _check_token(artifact_id, "artifact_id")
        self.run_dir(run_id).mkdir(parents=True, exist_ok=True)
        rel_path = f"{artifact_id}.parquet"
        path = self.run_dir(run_id) / rel_path
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            df.to_parquet(tmp, index=False)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        return self._make_ref(run_id, artifact_id, kind, rel_path, metadata)

    def write_json(
        self,
        run_id: str,
        artifact_id: str,
        kind: str,
        payload: Any,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _check_token(artifact_id, "artifact_id")
        rel_path = f"{artifact_id}.json"
        path = self.run_dir(run_id) / rel_path
        self._atomic_write_text(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        )
        return self._make_ref(run_id, artifact_id, kind, rel_path, metadata)

    def write_text(
        self,
        run_id: str,
        artifact_id: str,
        kind: str,
        text: str,
        filename: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        _check_token(artifact_id, "artifact_id")
        if "/" in filename or "\\" in filename:
            raise ValueError("filename must not contain path separators")
        rel_path = filename
        path = self.run_dir(run_id) / rel_path
        self._atomic_write_text(path, text)
        return self._make_ref(run_id, artifact_id, kind, rel_path, metadata)

    def write_job(self, run_id: str, job_id: str, payload: dict[str, Any]) -> Path:
        _check_token(job_id, "job_id")
        path = self.run_dir(run_id) / "jobs" / f"{job_id}.json"
        self._atomic_write_text(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        )
        return path

    def read_job(self, run_id: str, job_id: str) -> dict[str, Any]:
        path = self.run_dir(run_id) / "jobs" / f"{_check_token(job_id, 'job_id')}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def read_parquet(self, ref: dict[str, Any]) -> pd.DataFrame:
        return pd.read_parquet(self.resolve(ref))

    def read_json(self, ref: dict[str, Any]) -> Any:
        return json.loads(self.resolve(ref).read_text(encoding="utf-8"))

    def read_text(self, ref: dict[str, Any]) -> str:
        return self.resolve(ref).read_text(encoding="utf-8")

    def load_ref(self, run_id: str, rel_path: str) -> dict[str, Any]:
        """Load a stored artifact reference, preferring its sidecar."""

        path = self.run_dir(run_id) / rel_path
        if not path.exists():
            raise FileNotFoundError(path)
        sidecar = self.sidecar_path(run_id, rel_path)
        if sidecar.exists():
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
                if payload.get("rel_path") == rel_path:
                    return payload
            except json.JSONDecodeError:
                pass
        return {
            "run_id": run_id,
            "artifact_id": Path(rel_path).stem,
            "kind": self._infer_kind(rel_path),
            "rel_path": rel_path,
            "sha256": self.sha256_file(path),
            "metadata": {},
        }

    def hydrate_metadata(self, ref: dict[str, Any]) -> dict[str, Any]:
        """Merge sidecar metadata into a possibly metadata-less reference."""

        merged = dict(ref)
        metadata = dict(ref.get("metadata") or {})
        try:
            stored = self.load_ref(str(ref["run_id"]), str(ref["rel_path"]))
        except (FileNotFoundError, ValueError, KeyError):
            merged["metadata"] = metadata
            return merged
        stored_meta = dict(stored.get("metadata") or {})
        stored_meta.update(metadata)  # explicit request metadata wins
        merged["metadata"] = stored_meta
        merged.setdefault("sha256", stored.get("sha256"))
        merged.setdefault("kind", stored.get("kind"))
        return merged

    def list_runs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.runs_dir.exists():
            return out
        for directory in sorted(self.runs_dir.iterdir(), reverse=True):
            if not directory.is_dir() or not (directory / "run.json").exists():
                continue
            try:
                payload = json.loads((directory / "run.json").read_text(encoding="utf-8"))
            except Exception:
                payload = {"run_id": directory.name}
            out.append(payload)
        return out

    @staticmethod
    def _infer_kind(rel_path: str) -> str:
        name = Path(rel_path).name
        suffix = Path(name).suffix
        stem = Path(name).stem
        if suffix == ".parquet":
            if stem == "sim_curves":
                return "sim_curves"
            if stem == "exp_quant":
                return "exp_quant"
            if stem == "compare_aligned":
                return "compare_aligned"
            return "raw_signal"
        if suffix == ".html":
            return "compare_report"
        if suffix == ".json":
            if stem == "compare_metrics":
                return "compare_metrics"
            return "compare_plot"
        return "raw_signal"

    def list_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        """List artifacts, restoring full metadata from sidecars."""

        directory = self.run_dir(run_id)
        if not directory.exists():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.name == "run.json":
                continue
            if path.name.endswith(SIDECAR_SUFFIX):
                continue
            ref = self.load_ref(run_id, path.name)
            # Recompute the digest so tampering is visible to the caller.
            actual = self.sha256_file(path)
            if ref.get("sha256") and ref["sha256"] != actual:
                ref.setdefault("metadata", {})["sha256_mismatch"] = True
            ref["sha256"] = actual
            out.append(ref)
        return out