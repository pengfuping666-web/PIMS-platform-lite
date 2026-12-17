"""Local ProcessPoolExecutor job runner with persistent JobRecord state.

The runner is deliberately generic: it accepts a top-level, picklable
callable plus keyword arguments and never imports ``app.tools``.  This keeps
the same scheduler usable for Cantera simulations and (future) 4-D spectral
processing without a dependency inversion.

The executor is created lazily on the first ``submit`` with the ``spawn``
context, so pure-query commands (for example ``pics manifest --json``) never
start a worker process.
"""

from __future__ import annotations

import multiprocessing
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Any

from app.config import AppSettings
from app.data.storage import RunStorage
from app.schemas import ArtifactRef, JobRecord


class LocalRunner:
    def __init__(self, settings: AppSettings, storage: RunStorage):
        self.settings = settings
        self.storage = storage
        self._executor: ProcessPoolExecutor | None = None
        self._futures: dict[str, Future] = {}
        self._jobs: dict[str, JobRecord] = {}

    @property
    def executor_created(self) -> bool:
        return self._executor is not None

    def _ensure_executor(self) -> ProcessPoolExecutor:
        if self._executor is None:
            # spawn avoids forking a process that may already contain Cantera
            # or NiceGUI threads.  Worker payloads are plain data only.
            context = multiprocessing.get_context("spawn")
            self._executor = ProcessPoolExecutor(
                max_workers=max(1, int(self.settings.max_workers)),
                mp_context=context,
            )
        return self._executor

    def _persist(self, record: JobRecord) -> None:
        self.storage.write_job(
            record.run_id,
            record.job_id,
            record.model_dump(mode="json"),
        )

    def submit(
        self,
        run_id: str,
        fn: Callable[..., dict[str, Any]],
        kwargs: dict[str, Any],
        *,
        job_id: str | None = None,
    ) -> JobRecord:
        """Submit one picklable callable and persist its initial JobRecord."""

        job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
        record = JobRecord(
            job_id=job_id,
            run_id=run_id,
            status="queued",
            progress=0.0,
            result_refs=[],
            error=None,
        )
        self._jobs[job_id] = record
        self._persist(record)
        try:
            executor = self._ensure_executor()
            self._futures[job_id] = executor.submit(fn, kwargs)
        except BaseException:  # noqa: BLE001 - executor may be broken
            record.status = "failed"
            record.error = traceback.format_exc()
            record.updated_at = datetime.now(timezone.utc)
            record.progress = 1.0
            self._finish_executor()
            self._persist(record)
        return record

    def submit_many(
        self,
        run_id: str,
        items: list[tuple[Callable[..., dict[str, Any]], dict[str, Any]]],
    ) -> list[JobRecord]:
        return [self.submit(run_id, fn, kwargs) for fn, kwargs in items]

    def get_job(self, job_id: str) -> JobRecord:
        if job_id in self._jobs:
            return self._jobs[job_id]
        for run in self.storage.list_runs():
            path = self.storage.run_dir(run["run_id"]) / "jobs" / f"{job_id}.json"
            if path.exists():
                record = JobRecord.model_validate_json(path.read_text(encoding="utf-8"))
                self._jobs[job_id] = record
                return record
        raise KeyError(job_id)

    def _finish_executor(self) -> None:
        executor, self._executor = self._executor, None
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except BaseException:  # noqa: BLE001 - already broken
                pass

    def poll(self, job_id: str) -> JobRecord:
        record = self.get_job(job_id)
        if record.status in ("succeeded", "failed"):
            return record

        future = self._futures.get(job_id)
        if future is None:
            record.status = "failed"
            record.error = "job has no live future (process restart?); resubmit required"
            record.updated_at = datetime.now(timezone.utc)
            record.progress = 1.0
            self._persist(record)
            return record

        try:
            if not future.done():
                record.status = "running"
                record.progress = 0.5
                record.updated_at = datetime.now(timezone.utc)
                self._persist(record)
                return record
            result = future.result()
        except BaseException:  # noqa: BLE001 - BrokenProcessPool, worker crash, ...
            record.status = "failed"
            record.error = traceback.format_exc()
            record.updated_at = datetime.now(timezone.utc)
            record.progress = 1.0
            record.result_refs = []
            self._finish_executor()
            self._persist(record)
            return record

        record.updated_at = datetime.now(timezone.utc)
        record.progress = 1.0
        if isinstance(result, dict) and result.get("ok"):
            try:
                refs = [ArtifactRef.model_validate(item) for item in result.get("artifacts", [])]
            except Exception:  # noqa: BLE001 - malformed worker result
                record.status = "failed"
                record.error = traceback.format_exc()
                record.result_refs = []
                self._persist(record)
                return record
            record.status = "succeeded"
            record.result_refs = refs
            record.error = None
        else:
            record.status = "failed"
            record.result_refs = []
            record.error = str(
                (result or {}).get("error") if isinstance(result, dict) else result
            ) or "worker failed"
        self._persist(record)
        return record

    def wait(self, job_id: str, timeout: float | None = None) -> JobRecord:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            record = self.poll(job_id)
            if record.status in ("succeeded", "failed"):
                return record
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"job {job_id} did not finish within {timeout}s")
            time.sleep(0.05)

    def wait_all(self, job_ids: list[str], timeout: float | None = None) -> list[JobRecord]:
        deadline = None if timeout is None else time.monotonic() + timeout
        out: list[JobRecord] = []
        for job_id in job_ids:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            out.append(self.wait(job_id, timeout=remaining))
        return out

    def shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=False)
            self._executor = None