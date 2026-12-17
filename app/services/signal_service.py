"""Raw spectral signal processing skeleton."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from app.algorithms.spectral import calibrate_spectrum
from app.config import AppSettings, PROJECT_ROOT
from app.data.storage import RunStorage
from app.schemas import ArtifactRef, SignalProcessRequest


class SignalService:
    def __init__(self, settings: AppSettings, storage: RunStorage):
        self.settings = settings
        self.storage = storage

    def process_raw_signal(self, req: SignalProcessRequest) -> ArtifactRef:
        run_id = self.storage.create_run(req.run_id)
        path = Path(req.csv_path).expanduser()
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        frame = pd.read_csv(path, comment="#")
        if req.x_column not in frame.columns:
            raise ValueError(f"CSV lacks x column {req.x_column!r}")
        x = pd.to_numeric(frame[req.x_column], errors="coerce").to_numpy(dtype=float)
        rows: list[pd.DataFrame] = []
        for column in req.y_columns:
            if column not in frame.columns:
                raise ValueError(f"CSV lacks signal column {column!r}")
            y = pd.to_numeric(frame[column], errors="coerce").to_numpy(dtype=float)
            shifted, meta = calibrate_spectrum(x, y, req.reference_peaks, req.tolerance_eV)
            rows.append(
                pd.DataFrame(
                    {
                        "x_value": shifted,
                        "column": column,
                        "value": y,
                        "shift_eV": meta["shift_eV"],
                    }
                )
            )
        df = pd.concat(rows, ignore_index=True)
        ref = self.storage.write_parquet(
            run_id,
            "raw_signal",
            "raw_signal",
            df,
            metadata={
                "source": str(path),
                "x_column": req.x_column,
                "reference_peaks_eV": req.reference_peaks,
                "tolerance_eV": req.tolerance_eV,
                "n_rows": int(len(df)),
            },
        )
        return ArtifactRef.model_validate(ref)