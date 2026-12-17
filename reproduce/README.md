# Reproduction notes

All commands assume the project root is the current directory (the folder that
contains `app/`, `mech_hub/` and `local_db/`).

```bash
cd <project>/ResearchSpace
PY=/home/scientist/.venv/bin/python
```

The real data volumes are read-only:

- `local_db/pics.sqlite` — supplied PICS database, SHA-256 pinned by a test;
- `mech_hub/` — supplied 285-mechanism library (`ready=264 / failed=21`).

Neither is rebuilt or reindexed by the test suite. Boundary cases (failed
mechanisms, null metadata, lumped groups, unmapped radicals) use temporary
fixtures or the real hub's own unmapped species.

## 1. (Optional) Validate the demo inputs

```bash
$PY scripts/init_demo_hub.py --json
```

This validates the real hub and rewrites the synthetic demo CSVs with the
`SYNTHETIC DEMO DATA` header. It does not modify `mech_hub/` or `local_db/`.

## 2. Run the three acceptance pipelines

```bash
$PY -m app.interface.cli pipeline run \
  --case examples/exp_case_demo.yaml --run-id final_acceptance --json

$PY -m app.interface.cli pipeline run \
  --case examples/exp_case_demo_pics.yaml --run-id final_pics_acceptance --json

$PY -m app.interface.cli pipeline run \
  --case examples/exp_case_butane_real.yaml --run-id final_real_butane --json
```

Row counts are 40 / 4 / 154 for the three runs; the outlet mode must not emit a
duplicate t=0 row. Each run directory contains `sim_curves.parquet`, `exp_quant.parquet`,
`compare_aligned.parquet`, `compare_plot.json`, `compare_metrics.json`,
`compare_report.html` and a `.artifact.json` sidecar for every file.

Expected headline results (also in `README.md`):

| Run | Ranking | Species | log-RMSE | R² | Spearman ρ |
|---|---|---|---|---|---|
| `final_acceptance` | `respecth_methane_konnov_2017` | 10 | 0.535 | 0.374 | 0.840 |
| `final_pics_acceptance` | `galway_butane_2010` | 1 | 0.0 | 1.000 | 1.000 |
| `final_real_butane` | `galway_butane_2010` | 14 | 0.561 | -5.077 | 0.288 |

## 3. Re-run the comparison from disk (sidecar metadata)

```bash
$PY -m app.interface.cli compare \
  --sim-ref workspace/runs/final_real_butane/sim_curves.parquet.artifact.json \
  --exp-ref workspace/runs/final_real_butane/exp_quant.parquet.artifact.json \
  --run-id final_real_butane_reload --json
```

The report must still say `REAL EXPERIMENT — relative ion signal`; the sidecar
restores `quantity` and `case` without the original request object.

## 4. Regenerate the figures

```bash
$PY reproduce/make_figures.py
```

Outputs `figures/fig01…fig05` from the acceptance runs and the real PICS curves.

## 5. Full test suite

```bash
$PY -m pytest -v
```

Expected: 63 tests, including architecture boundaries, lazy-pool checks, the
four-reactor thermal switch, PICS read-only integrity, sidecar round-trips,
`top_k=2` comparison, all three pipelines and the NiceGUI page builds.
