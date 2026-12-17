# PICS Kinetics Platform

A pure-Python, single-machine platform that joins:

1. tolerant static mechanism-hub management,
2. two-stage mechanism screening,
3. Cantera reactor simulation with explicit reactor labels,
4. PICS cross-section lookup, interpolation and signal inversion,
5. experiment–simulation comparison with N-to-1 lumping, and
6. a standalone HTML report containing full PICS reference and licence provenance.

No Celery, Redis, RabbitMQ, PostgreSQL, React/Vue build chain or microservice is used.

## Quick start

```bash
cd <project>/ResearchSpace
/home/scientist/.venv/bin/python -m app.interface.cli pics manifest --json
/home/scientist/.venv/bin/python -m app.interface.cli pipeline run \
  --case examples/exp_case_demo.yaml --run-id demo --json

# Full PICS line: raw synthetic signals -> PICS inversion -> C4H8 lumped compare
/home/scientist/.venv/bin/python -m app.interface.cli pipeline run \
  --case examples/exp_case_demo_pics.yaml --run-id demo_pics --json

# Real n-butane oxidation experiment (relative ion signal, 500-750 °C)
/home/scientist/.venv/bin/python -m app.interface.cli pipeline run \
  --case examples/exp_case_butane_real.yaml --run-id demo_real_butane --json
```

GUI:

```bash
cd <project>/ResearchSpace
APP_HOST=0.0.0.0 APP_PORT=5005 /home/scientist/.venv/bin/python -m app.interface.gui.main
```

Tests:

```bash
cd <project>/ResearchSpace
/home/scientist/.venv/bin/pytest -v
```

## Project layout

```text
ResearchSpace/
├── app/
│   ├── config.py              # environment-driven AppSettings
│   ├── schemas.py             # Pydantic v2 contracts + long-table validator
│   ├── runner.py              # LocalRunner (ProcessPoolExecutor, spawn)
│   ├── services/              # design / signal / quant / compare orchestration
│   ├── tools/                 # db query, selector, Cantera, Plotly, HTML report
│   ├── algorithms/            # pure functions: no I/O, no SQL, no Cantera, no UI
│   ├── data/                  # read-only SQLite, read-only mechanism hub, artifacts
│   └── interface/             # Typer CLI, NiceGUI pages, MCP stub
├── scripts/
│   ├── species_canonical_anchor.json
│   ├── ingest_mech.py
│   └── init_demo_hub.py
├── examples/
│   ├── exp_case_demo.yaml
│   ├── exp_data_demo.csv          # SYNTHETIC DEMO DATA
│   ├── exp_case_demo_pics.yaml    # raw signals -> PICS inversion -> lumped compare
│   ├── exp_data_demo_pics.csv     # SYNTHETIC DEMO DATA
│   ├── exp_case_butane_real.yaml  # REAL experiment, relative ion signal
│   ├── exp_data_butane_real.csv   # REAL, derived from the supplied archive
│   └── README.md
├── data_raw/
│   └── Data butane oxidation sum.zip   # supplied raw real-experiment archive
├── mech_hub/                  # real 285-mechanism library (read-only at runtime)
├── local_db/pics.sqlite       # copy of the supplied PICS database (read-only at runtime)
├── workspace/runs/            # Parquet / JSON / HTML artifacts
├── figures/                   # five supplementary PNGs
├── reproduce/                 # figure regeneration and acceptance notes
└── tests/
```

## Data volumes and integrity

### PICS database

The supplied database was copied into the project for portability:

```text
source:  Data/local_db/pics.sqlite
target:  ResearchSpace/local_db/pics.sqlite
sha256:  0d585fe1393a21739cc8383dcd8659262f99586b67e531f9517bac3860464040
```

Both source and copy had the same SHA-256 at the time of construction. The
original file was not modified. Runtime access always uses:

```text
file:<absolute-path>?mode=ro
```

and `PRAGMA query_only=ON`.

Real-database facts relevant to interpretation:

- 393 species, 1401 curves, 119,451 points.
- All species have `identity_status='pending'` and `canonical_identity=NULL`.
- All curves are `photoionisation` and `absolute`.
- 203 curves have `estimated_flag=1`; 1198 have `estimated_flag=0`.
- 77 points have `validity_flag=0`; there are 31,163 explicit `sigma_mb=0.0`
  points and zero SQL `NULL` sigma values.
- `uncertainty_class` and `license` are NULL for every curve.
- There are no `relative` or `arbitrary` curves in the real database, so the
  safety-view isolation tests use a temporary SQLite fixture with the exact DDL.

Consequences:

- Quantified experiment rows use `pics:<species_key>`, because no species is
  verified.
- `0.0` is preserved as a measured value; only `NULL`/`NaN` is missing.
- Missing licence metadata is reported as “not recorded”, never guessed.
- The HTML report lists every used `curve_id`, reference and licence.

### Real butane oxidation archive

The supplied archive is kept at:

```text
data_raw/Data butane oxidation sum.zip
sha256: 4c95e65b5709405adeb2d054c627fdc19b0d317db36fb96940c0948474132472
```

Archive audit:

- 220 data files: 51 `pie/` files, 14 `标气定标/` calibration files and 154
  `温度曲线/` files.
- Each file is a 10-line header (`Energy`, `IO`, `Beam Current`, `Undulator
  Offset`, `Time`, `Burner Position`, `Temperature`, ...) followed by 34,977
  single-column values. The raw files do **not** carry an explicit m/z axis.
- The usable processed real dataset is
  `mech_hub/cases/butane_flow_2021/experiment.csv`:
  74 species × 11 temperatures (500–750 °C), two repeats, columns
  `species, canonical_id, temperature_C, signal_mean, signal_std, n`.
  Its own README states it was integrated from `温度曲线/9.8-500`.
- The peak-integration workbook (`丁烷卡峰积分物种表.xlsm`) and the m/z
  calibration are **not** in the archive, so complete raw re-reduction is not
  reproducible from the zip alone. The platform therefore uses the supplied
  processed real dataset and records that provenance.

Real-data demo:

```text
examples/exp_case_butane_real.yaml
examples/exp_data_butane_real.csv
```

- 14 species mapped into `galway_butane_2010`.
- 11 temperatures, 773.15–1023.15 K.
- The ordinate is a **relative VUV TOF-MS ion signal**, not an absolute mole
  fraction. Both experiment and simulation are normalized per species to their
  maximum; a 1% detection floor excludes non-detects.
- Metrics are trend metrics: log-RMSE ≈ 0.561, Spearman ρ ≈ 0.288, R² is
  negative for this 0-D isothermal mechanism comparison. The negative R² is
  reported, not hidden; the original case README also recommends trend
  comparison rather than absolute quantitative error claims.

### Mechanism hub

`mech_hub/` is the real 285-mechanism library supplied in `Data/mech_hub.zip`:

```text
285 mechanisms
264 ready (mech.yaml loads in Cantera 3.2)
 21 failed (original Chemkin defects; errors preserved)
 89 MB
 76 canonical species anchors
```

`registry.json` was reindexed to schema 2.0. The original index is preserved as
`registry.source.json`. Failed mechanisms keep `status=failed`,
`error_stage` and the full `error_message`.

## Registry schema 2.0 (deviations noted)

The reindexed registry is a superset of the prompt's proposed schema:

```json
{
  "mech_id": "...",
  "display_name": "...",
  "path": "mechanisms/...",
  "mech_yaml": "mechanisms/.../mech.yaml",
  "species_map": "mechanisms/.../species_map.json",
  "meta": "mechanisms/.../meta.json",
  "status": "ready | failed",
  "error_stage": "ck2yaml | cantera_load | null",
  "error_message": "... | null",
  "curated": false,
  "regimes": null,
  "T_range_K": null,
  "P_range_atm": null,
  "mapped_core_species": {"<InChIKey>": ["INTERNAL", "..."]},
  "n_species": 243,
  "source": "Galway_Mechanisms",
  "category": "Alcohols",
  "year": 2010,
  "fuels": ["methane", "..."],
  "precompiled": true
}
```

Design choices:

- `status` is the canonical field; `build_status` is still accepted when
  reading an external v1 hub.
- `mapped_core_species` is restricted to anchor species, so the registry stays
  slim and does not contain the full unmapped species list.
- Nullable metadata is preserved. The selector passes null metadata with a
  warning and applies a 10% tolerance only when metadata exists.
- `curated` is not fabricated. The real hub has no manual curation flag, so all
  real entries are `curated=false`; the test fixture covers the curated path.

## Mechanism selection

Two-stage funnel:

**Stage 1 (hard filter).** Only `status=ready`; optional `max_species`; the
nullable-metadata policy (10% tolerance when present, `allow_unknown_metadata`
decides nulls); and **full reactant coverage** — every reactant must map via
`mapped_core_species`, `species_map`, or an explicit `raw_mech_name` that is
present in the mechanism YAML (fast name scan, `raw_names` preferred).

**Stage 2 (scoring).** Target coverage, fuel specialisation (aliases such as
`n-butane` → `butane`; multi-fuel cases use the best match), compactness and
curation, over the survivors.

Score:

```text
0.55 * weighted target coverage
+ 0.20 * fuel specialization
+ 0.15 * size efficiency
+ 0.10 * curated / known-condition bonus
```

Coverage quality: exact = 1.0, lumped group = 0.7 (0 when
`allow_lumped=False`), raw-name fallback = 0.7. Compactness is monotone
decreasing in species count and is also the tie-break (fewer species first).

## Reactor semantics

| Label | Implementation | Meaning |
|---|---|---|
| `PFR_0D_approx` | `IdealGasConstPressureReactor`, advance `tau` | 0-D approximation; **never labelled PFR** |
| `PFR_1D` | `ct.FlowReactor`, mass flow + area, advance to `length_m` | steady 1-D plug-flow, x-axis `z_m` |
| `JSR` | `IdealGasConstPressureReactor` + two `MassFlowController`s + steady-state solve | well-mixed CSTR; the loaded `Solution` is cloned (`clone=True`), and a failure rebuilds a clean network and advances `20*tau` |
| `Batch` | `IdealGasConstPressureReactor` | constant-pressure batch |

Outlet mode emits exactly one state per temperature and target; the merged
simulation table is validated against the natural key
`(source_id, species_id, x_name, x_value)` with a single `x_name`, so a duplicate
t=0/outlet row fails loudly instead of biasing the comparison.

`ReactorSpec.isothermal` is the single thermal-boundary switch for all four
models: `True` → Cantera `energy="off"`, `False` → `energy="on"`. The 0-D models
also support `output_mode: "outlet" | "time_series"` (`time_series` gives
`x_name="time_s"`). `PFR_1D` reports an axial profile for one temperature and
the outlet for a temperature sweep (`x_name="T_K"`).

`PFR_1D` requires `mass_flow_kg_s`, `area_m2` and `length_m`; the other reactor
types require `residence_time_s`. This is enforced by `ReactorSpec`.

## PICS quantification rules

- Interpolation is linear and **strictly non-extrapolating**; outside the
  measured grid returns `NaN`.
- If either bracketing cross section is `NaN`, the result is `NaN`.
- Explicit `0.0` stays `0.0` and participates normally.
- `c_i ∝ S_i / (σ_i · k_i)`; `σ_i` `NaN` or `≤ 0` yields `NaN`.
- Normalisation is explicit: `normalization_mode` is one of `relative_sum`,
  `internal_standard` or `none`. In `internal_standard` mode the service applies
  `X_i = X_ref · (S_i/(σ_i k_i)) / (S_ref/(σ_ref k_ref))` exactly once; it does
  **not** layer a second sum normalisation that would cancel the standard.
- `selection.species_key` must equal the curve's `species_key`; mismatches are
  rejected instead of silently quantifying the wrong species.
- Estimated curves are opt-in and are flagged in the table, metrics and HTML
  report. Missing licences are listed explicitly.

## Experiment–simulation comparison

- `exact`: same species id after bridging.
- `raw_fallback`: `pics:<key>` matches `raw:<key>` in the simulation.
- `lumped_sum`: several experiment isomer rows are summed at the same
  `(x_name, x_value)` and compared with one mechanism lumped species.
- Species bridging uses `scripts/species_canonical_anchor.json`. The anchor
  includes 76 species (the real hub's full canonical set), not the 50–60
  suggested in the prompt. Group entries such as `C4H8` are marked
  `is_group=true`; their `canonical_id` is a group anchor, not a claim that all
  isomers are chemically identical.
- **Interpolation direction:** simulation curves are interpolated onto the
  experiment sampling points; the experiment grid is never densified onto the
  simulation grid. Values outside the simulated range are `NaN`.
- Alignment and metrics are grouped by `(source_id, species_id)`, so a
  multi-mechanism run produces one curve set per mechanism. `compute_metrics`
  returns `per_mechanism[mech_id].per_species`, `.overall` and a `ranking`
  sorted by overall log-RMSE.
- Metrics: log-RMSE, MAE, R² and Spearman ρ per species; fewer than two finite
  points gives `None`. For relative ion signals, both sides are max-normalised
  per `(source_id, species_id)` with a 1% detection floor.

### Full PICS demo

`examples/exp_case_demo_pics.yaml` exercises the complete PICS path:

- real butane mechanism `galway_butane_2010`;
- synthetic raw signals at 11.5 eV built from real PICS curves for `C4H8`
  (1-butene), `C4H8-2` (cis-2-butene) and `iC4H8` (isobutene);
- PICS inversion to three experiment rows;
- `lumped_sum` of the three isomers compared with the mechanism's C4H8 group;
- HTML provenance table containing all three `curve_id`s, the Koizumi
  reference and the explicit “not recorded” licence status.

The signals are synthetic and labelled as such; the comparison metrics are a
round-trip check of the inversion/lumping chain, not a validation of a
mechanism against measured data.

## CLI

All commands accept `--json`; in that mode stdout is pure JSON and warnings/logs
go to stderr.

```bash
python -m app.interface.cli pics manifest --json
python -m app.interface.cli pics search --mz 56 --energy 11.5 --json
python -m app.interface.cli pics species butene --json

python -m app.interface.cli design select --case examples/exp_case_demo.yaml \
  --top-k 3 --max-species 1500 --allow-lumped --allow-unknown-metadata --json
python -m app.interface.cli design sim --case examples/exp_case_demo.yaml \
  --mechs respecth_methane_konnov_2017 --run-id demo_sim --wait --json

python -m app.interface.cli quant import-csv --case examples/exp_case_demo.yaml --run-id demo_exp --json
python -m app.interface.cli quant run --request request.yaml --json

python -m app.interface.cli compare \
  --sim-ref sim_ref.json --exp-ref exp_ref.json --run-id demo_compare --json

python -m app.interface.cli pipeline run --case examples/exp_case_demo.yaml --json
```

`compare --sim-ref/--exp-ref` accepts an `ArtifactRef` JSON file or a JSON
string. `--lumped-groups` accepts a JSON list of
`{"group_label", "sim_species_id", "exp_species_ids"}`.

## GUI

Three pages:

- `/design`: YAML editor, reactor-field switcher including the `isothermal`
  toggle and `output_mode`, candidate table, asynchronous polling and Plotly
  simulation curves with a log-Y switch.
- `/pics`: m/z **and** species-name/alias search, estimated-curve highlighting,
  multi-curve overlay, a multi-curve inversion list (signal column, calibration
  factor, label), explicit `normalization_mode`, reference species/fraction and
  quantified-CSV import.
- `/compare`: run/artifact selection through `CompareService` (sidecar metadata
  restored), N-to-1 lumped group JSON, linear/log Y toggle, per-mechanism
  ranking, metrics, PICS provenance and HTML report download.

The GUI calls only L3 services. It does not import `app.tools`,
`app.algorithms` or `app.data`.

## Supplementary figures

`figures/` contains five regeneration scripts' outputs:

- mechanism candidate scores;
- simulation species curves;
- PICS C4H8 isomer cross sections at 11.5 eV;
- lumped experiment–simulation comparison;
- real butane oxidation trend comparison (max-normalized).

Regenerate with:

```bash
/home/scientist/.venv/bin/python reproduce/make_figures.py
```

## Configuration

| Variable | Default |
|---|---|
| `MECH_HUB_DIR` | `<project>/mech_hub` |
| `PICS_DB_PATH` | `<project>/local_db/pics.sqlite` |
| `WORKSPACE_DIR` | `<project>/workspace` |
| `SPECIES_ANCHOR_PATH` | `<project>/scripts/species_canonical_anchor.json` |
| `APP_HOST` | `127.0.0.1` |
| `APP_PORT` | `8080` |
| `MAX_WORKERS` | `max(1, min(4, cpu_count))` |
| `PICS_ALLOW_EXTERNAL_WORKSPACE` | unset |

`WORKSPACE_DIR` is ignored if it points outside the project unless
`PICS_ALLOW_EXTERNAL_WORKSPACE=1`, so this runtime's generic `WORKSPACE_DIR`
cannot redirect artifacts outside `ResearchSpace/`. For Docker-style external
volumes, set the opt-in flag.

## Process pool

`LocalRunner` is generic: `submit(run_id, callable, kwargs)` accepts any
top-level picklable function, so the same scheduler serves kinetics now and 4-D
spectral processing later. It does not import `app.tools`. The executor is
created **lazily** on the first `submit`, with the `spawn` context; pure-query
commands never start a worker. `poll()` wraps `future.result()` so a crashed
child (`BrokenProcessPool`) is persisted as `status="failed"` instead of
escaping. `ServiceContainer` is a context manager and shuts the pool down.

## Artifact persistence and metadata

Every artifact write (`.parquet`, `.json`, `.html`) atomically writes a
`<name>.artifact.json` sidecar containing the full `ArtifactRef`, including
`metadata`. `RunStorage.list_artifacts(run_id)` restores that metadata and
recomputes the SHA-256, so reloading a run from disk keeps `case`,
`quantity: relative_ion_signal`, `synthetic_demo` and the mechanism list. This is
what lets the GUI comparison page and the standalone `compare` CLI reproduce a
report without the in-memory request.

## Acceptance results

`pytest` runs 63 tests; the three acceptance pipelines produce:

| Case | Run id | Mechanism | Species | log-RMSE | R² | Spearman ρ | Notes |
|---|---|---|---|---|---|---|---|
| `exp_case_demo.yaml` | `final_acceptance` | konnov_2017 | 10 | 0.535 | 0.374 | 0.840 | synthetic demo, mole fraction |
| `exp_case_demo_pics.yaml` | `final_pics_acceptance` | galway_butane_2010 | 1 | 0.0 | 1.000 | 1.000 | real PICS curves, 3-curve `lumped_sum` (exact round-trip) |
| `exp_case_butane_real.yaml` | `final_real_butane` | galway_butane_2010 | 14 | 0.561 | -5.077 | 0.288 | real relative ion signal, trend only |

The negative R² of the real-butane trend comparison is reported as-is; the
experiment is an uncalibrated relative ion signal, so absolute mole-fraction
error claims are not made.

## Tests

```bash
/home/scientist/.venv/bin/pytest -v
```

Coverage includes:

- no-extrapolation, exact-node `0.0`/`NaN`, `relative_sum` and
  `internal_standard` recovery, lumped summation with `min_count=1` and child
  `pics_curve_id`s;
- safe-view isolation of `arbitrary`/non-photoionisation rows and an unchanged
  real `pics.sqlite` SHA-256;
- PICS provenance and missing-licence reporting;
- reactant hard filtering, null-metadata policy, `allow_lumped`,
  `max_species`, `n-butane → butane` fuel aliasing and an unmapped radical
  screened/simulated through `raw_mech_name`;
- the shared `isothermal` switch on all four reactors, time-series output,
  multi-temperature PFR_1D, and the JSR clean-network fallback;
- lazy process pool, sidecar metadata round-trip, `top_k=2` end-to-end
  comparison and `compare_plot.json < 200 KB`;
- static architecture boundaries (AST), container context management and a
  pure-query CLI that never creates a `ProcessPoolExecutor`;
- CLI JSON purity, all three acceptance pipelines, MCP schema/handler alignment
  and NiceGUI page builds.

## Deviations from the original prompt

1. **Real library instead of a four-entry demo hub.** `mech_hub/` is the real
   285-mechanism library, per the user's decision. `scripts/init_demo_hub.py`
   validates the real hub and writes a demo case; it does not fabricate
   `demo_gri30_*` mechanisms. The acceptance counts are therefore
   `ready=264 / failed=21`, not `ready=3 / failed=1`. Failed/null/lumped
   boundary cases are covered by temporary test fixtures.
2. **No `scripts/build_pics_db.py`.** The PICS database is an externally built,
   read-only artifact. Creating a rebuild script would risk the supplied data.
3. **Anchor size.** The anchor contains 76 species from the real hub's
   canonical set, rather than 50–60.
4. **Registry schema 2.0.** A normalized superset is used; `build_status` is
   still accepted for external v1 hubs.
5. **`lumped_sum` mapping type.** Added to the long-table enum because the
   prompt's own N-to-1 aggregation requires it.
6. **Demo data mix.** `examples/exp_data_demo.csv` is simulation-derived and
   perturbed; `examples/exp_data_demo_pics.csv` is simulation-derived times real
   PICS cross sections. Both are labelled as synthetic in the file, README and
   HTML report. `examples/exp_data_butane_real.csv` is **real** experimental
   data (relative ion signal) derived from the supplied archive.
7. **Real data are relative ion signals.** They are not absolute mole
   fractions. The comparison normalizes both sides per species and reports a
   1% detection-floor trend comparison (log-RMSE, MAE, R², Spearman ρ), with
   explicit warnings. Negative R² values are reported as-is.
8. **Raw reduction is not fully reproducible from the zip alone.** The archive
   lacks the peak-integration workbook and m/z calibration, so the platform
   starts from the processed real CSV supplied with `mech_hub`; the raw zip is
   retained for provenance.
9. **PICS database copy.** The supplied database is copied into the project for
   portability and hashed; the source is untouched.
10. **Safety-view tests use fixtures.** The real database has no relative or
    arbitrary rows, so isolation is tested against a DDL-identical temporary
    database.
11. **JSR model.** A well-mixed CSTR network is used, not an idealized algebraic
    PSR; the fallback to a long transient is recorded as a warning.
12. **Workspace safety guard.** External `WORKSPACE_DIR` values require
    `PICS_ALLOW_EXTERNAL_WORKSPACE=1` in this runtime.