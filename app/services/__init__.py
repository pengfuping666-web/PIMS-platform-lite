"""Business services and the shared dependency-injection container.

``ServiceContainer`` is the only composition root.  It owns the read-only
PICS database handle, the mechanism store, run storage and the lazy process
pool, and it is a context manager so callers can guarantee that worker
processes are shut down.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.config import AppSettings
from app.data.db import PicsDB
from app.data.mech_store import MechStore
from app.data.storage import RunStorage
from app.runner import LocalRunner
from app.services.compare_service import CompareService
from app.services.design_service import DesignService
from app.services.quant_service import QuantService
from app.services.signal_service import SignalService


@dataclass
class ServiceContainer:
    settings: AppSettings
    storage: RunStorage
    store: MechStore
    db: PicsDB
    runner: LocalRunner
    design: DesignService
    quant: QuantService
    compare: CompareService
    signal: SignalService
    _closed: bool = field(default=False, repr=False)

    @classmethod
    def build(cls, settings: AppSettings | None = None) -> "ServiceContainer":
        settings = settings or AppSettings.from_env()
        settings.ensure_workspace()
        storage = RunStorage(settings.workspace_dir)
        store = MechStore(settings.mech_hub_dir)
        db = PicsDB(settings.pics_db_path)  # read-only URI + PRAGMA query_only
        runner = LocalRunner(settings, storage)
        return cls(
            settings=settings,
            storage=storage,
            store=store,
            db=db,
            runner=runner,
            design=DesignService(settings, store, storage, runner),
            quant=QuantService(settings, storage, db),
            compare=CompareService(settings, storage, db),
            signal=SignalService(settings, storage),
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.runner.shutdown()

    def __enter__(self) -> "ServiceContainer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()