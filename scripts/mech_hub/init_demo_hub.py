#!/usr/bin/env python
"""Prepare the demo case against the real mechanism hub.

The project uses the real 285-mechanism library directly as ``mech_hub/``.
This script therefore *does not* fabricate a four-entry demo hub.  It

* validates the real registry and prints ready/failed counts,
* writes a methane oxidation demo case driven by a real mechanism,
* writes a label-obvious synthetic experiment CSV (simulation-derived, then
  perturbed), and
* leaves all real mechanism files untouched.

``examples/exp_data_demo.csv`` is SYNTHETIC DEMO DATA, not a measured dataset.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import typer
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.algorithms.quantification import interpolate_pics_sigma  # noqa: E402
from app.data.db import PicsDB  # noqa: E402
from app.tools.db_query_tool import get_curve_with_points  # noqa: E402

DEFAULT_HUB = PROJECT_ROOT / "mech_hub"
DEFAULT_EXAMPLES = PROJECT_ROOT / "examples"
DEFAULT_PICS_DB = PROJECT_ROOT / "local_db" / "pics.sqlite"
DEMO_MECH_ID = "respecth_methane_konnov_2017"
PICS_DEMO_MECH_ID = "galway_butane_2010"
PICS_DEMO_ENERGY_EV = 11.5
PICS_DEMO_SERIES = [
    ("C4H8", "C4H8-1", "PICS_0097_104c7c6a_01", "sig_C4H8"),
    ("C4H8-2", "C4H8-2", "PICS_0098_2a25a905_01", "sig_C4H8_2"),
    ("iC4H8", "IC4H8", "PICS_0100_1714bcd9_01", "sig_iC4H8"),
]
REAL_BUTANE_MECH_ID = "galway_butane_2010"
REAL_BUTANE_SPECIES = [
    "C4H10",
    "O2",
    "C4H8",
    "C3H6",
    "C2H4",
    "HCHO",
    "C2H2",
    "C4H6",
    "C3H4",
    "CH3OH",
    "C2H5OH",
    "C2H3OH/CH3CHO",
    "C2H6",
    "C3H8",
]

app = typer.Typer(add_completion=False)

TARGETS = [
    ("CH4", "VNWKTOKETHGBQD-UHFFFAOYSA-N"),
    ("O2", "MYMOFIZGZYHOMD-UHFFFAOYSA-N"),
    ("CO", "UGFAIRIUMAVXCW-UHFFFAOYSA-N"),
    ("CO2", "CURLTUGMZLYLDI-UHFFFAOYSA-N"),
    ("H2O", "XLYOFNOQVPJJNP-UHFFFAOYSA-N"),
    ("H2", "UFHFLCQGNIYNRP-UHFFFAOYSA-N"),
    ("C2H4", "VGGSQFUCUMXWEO-UHFFFAOYSA-N"),
    ("C2H6", "OTMSDBZUPAUEDD-UHFFFAOYSA-N"),
    ("C3H8", "ATUOYWHBWRKTHZ-UHFFFAOYSA-N"),
    ("CH2O", "WSFSSNUMVMOOMR-UHFFFAOYSA-N"),
]


def _load_species_map(hub: Path, mech_id: str) -> dict:
    path = hub / "mechanisms" / mech_id / "species_map.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _generate_demo_csv(hub: Path, mech_id: str, out_csv: Path) -> dict[str, str]:
    import cantera as ct

    mech_yaml = hub / "mechanisms" / mech_id / "mech.yaml"
    if not mech_yaml.exists():
        raise FileNotFoundError(mech_yaml)
    smap = _load_species_map(hub, mech_id)
    c2i = smap.get("canonical_to_internal", {})

    internal: dict[str, str] = {}
    for name, cid in TARGETS:
        names = c2i.get(cid, [])
        if not names:
            # C3H8 / C2H6 may be absent in some methane mechanisms; skip them.
            continue
        internal[name] = names[0]
    if "CH4" not in internal or "O2" not in internal:
        raise RuntimeError("demo mechanism lacks CH4/O2")

    # Three reactants: 5% CH4, 10% O2, 85% N2.
    reactants = {"CH4": 0.05, "O2": 0.10, "N2": 0.85}
    for key in reactants:
        if key not in smap.get("internal_to_canonical", {}) and key not in ct.Solution(str(mech_yaml)).species_names:
            raise RuntimeError(f"demo mechanism lacks reactant {key}")

    temperatures = [900.0, 1000.0, 1100.0, 1200.0]
    rows: list[dict[str, float]] = []
    for idx, temp in enumerate(temperatures):
        gas = ct.Solution(str(mech_yaml))
        gas.TPX = temp, ct.one_atm, reactants
        reactor = ct.IdealGasConstPressureReactor(gas, energy="on", clone=False)
        network = ct.ReactorNet([reactor])
        network.advance(2.0)
        x = reactor.phase.X
        values: dict[str, float] = {}
        for name, internal_name in internal.items():
            values[name] = float(x[gas.species_index(internal_name)])
        # Deterministic perturbation, then renormalise.  This is synthetic demo
        # data and is labelled as such in examples/README.md and in the CSV.
        perturbed = {}
        for j, (name, value) in enumerate(values.items()):
            factor = 1.0 + 0.08 * math.sin(0.7 * j + temp / 180.0)
            perturbed[name] = max(0.0, value * factor)
        total = sum(perturbed.values()) + (1.0 - sum(values.values()))
        scale = 1.0 / total if total > 0 else 1.0
        row = {"T_K": temp}
        for name, value in perturbed.items():
            row[name] = value * scale
        rows.append(row)

    columns = ["T_K"] + [name for name, _ in TARGETS if name in internal]
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8") as handle:
        handle.write("# SYNTHETIC DEMO DATA: simulation-derived and perturbed; NOT a measured experiment\n")
        handle.write(",".join(columns) + "\n")
        for row in rows:
            handle.write(",".join(str(row.get(c, 0.0)) for c in columns) + "\n")
    return internal


def _demo_case(mech_id: str, csv_rel: str, internal: dict[str, str]) -> dict:
    species_columns = {f"canonical:{cid}": name for name, cid in TARGETS if name in internal}
    reactants = [
        {
            "name": "methane",
            "inchikey": "VNWKTOKETHGBQD-UHFFFAOYSA-N",
            "raw_mech_name": "CH4",
            "mole_fraction": 0.05,
            "role": "fuel",
        },
        {
            "name": "oxygen",
            "inchikey": "MYMOFIZGZYHOMD-UHFFFAOYSA-N",
            "raw_mech_name": "O2",
            "mole_fraction": 0.10,
            "role": "oxidizer",
        },
        {
            "name": "nitrogen",
            "inchikey": "IJGRMHOSHXDMSA-UHFFFAOYSA-N",
            "raw_mech_name": "N2",
            "mole_fraction": 0.85,
            "role": "bath_gas",
        },
    ]
    targets = []
    for name, cid in TARGETS:
        if name not in internal:
            continue
        targets.append(
            {
                "name": name,
                "inchikey": cid,
                "raw_mech_name": internal[name],
                "label": name,
            }
        )
    return {
        "case_id": "demo_methane_realhub",
        "description": (
            "Synthetic, simulation-derived methane oxidation demo on the real mechanism hub. "
            "The CSV is explicitly labelled synthetic and is not a measured experiment."
        ),
        "reactants": reactants,
        "targets": targets,
        "reactor": {"type": "PFR_0D_approx", "residence_time_s": 2.0, "isothermal": True},
        "temperature_K": [900.0, 1000.0, 1100.0, 1200.0],
        "pressure_atm": 1.0,
        "top_k": 1,
        "mech_ids": [mech_id],
        "experiment": {
            "kind": "quantified_csv",
            "csv_path": csv_rel,
            "x_column": "T_K",
            "x_name": "T_K",
            "species_columns": species_columns,
        },
    }


def _generate_pics_demo(hub: Path, examples: Path, pics_db_path: Path) -> dict:
    """Write a synthetic raw-signal demo that exercises PICS inversion + lumping."""

    import cantera as ct

    mech_yaml = hub / "mechanisms" / PICS_DEMO_MECH_ID / "mech.yaml"
    if not mech_yaml.exists():
        raise FileNotFoundError(mech_yaml)
    gas = ct.Solution(str(mech_yaml))
    species_names = set(gas.species_names)
    for required in ("C4H10", "O2", "AR", *[internal for _, internal, _, _ in PICS_DEMO_SERIES]):
        if required not in species_names:
            raise RuntimeError(f"{PICS_DEMO_MECH_ID} lacks {required}")

    db = PicsDB(pics_db_path)
    sigma_at: dict[str, float] = {}
    for pics_key, _, curve_id, _ in PICS_DEMO_SERIES:
        summary, energy, sigma = get_curve_with_points(db, curve_id)
        value = float(interpolate_pics_sigma(energy, sigma, np.array([PICS_DEMO_ENERGY_EV]))[0])
        if not np.isfinite(value) or value <= 0:
            raise RuntimeError(f"curve {curve_id} has no positive sigma at 11.5 eV")
        sigma_at[curve_id] = value

    temperatures = [800.0, 850.0, 900.0, 950.0]
    rows: list[dict[str, float]] = []
    for temp in temperatures:
        gas.TPX = temp, ct.one_atm, {"C4H10": 0.005, "O2": 0.0325, "AR": 0.9625}
        reactor = ct.IdealGasConstPressureReactor(gas, energy="off", clone=False)
        network = ct.ReactorNet([reactor])
        network.advance(2.0)
        row = {"T_K": temp}
        for _, internal, curve_id, column in PICS_DEMO_SERIES:
            mole_fraction = float(reactor.phase.X[gas.species_index(internal)])
            row[column] = mole_fraction * sigma_at[curve_id]
        rows.append(row)

    csv_path = examples / "exp_data_demo_pics.csv"
    columns = ["T_K"] + [column for _, _, _, column in PICS_DEMO_SERIES]
    with csv_path.open("w", encoding="utf-8") as handle:
        handle.write(
            "# SYNTHETIC DEMO DATA: signals generated from a Cantera simulation times real PICS sigma at 11.5 eV; NOT measured\n"
        )
        handle.write(",".join(columns) + "\n")
        for row in rows:
            handle.write(",".join(str(row.get(c, 0.0)) for c in columns) + "\n")

    case = {
        "case_id": "demo_butane_pics_lumped",
        "description": (
            "Synthetic raw-signal demo using real PICS curves for C4H8 isomers and a real butane mechanism. "
            "Signals are simulation-derived and are not measurements."
        ),
        "reactants": [
            {
                "name": "n-butane",
                "inchikey": "IJDNQMDRQITEOD-UHFFFAOYSA-N",
                "raw_mech_name": "C4H10",
                "mole_fraction": 0.005,
                "role": "fuel",
            },
            {
                "name": "oxygen",
                "inchikey": "MYMOFIZGZYHOMD-UHFFFAOYSA-N",
                "raw_mech_name": "O2",
                "mole_fraction": 0.0325,
                "role": "oxidizer",
            },
            {
                "name": "argon",
                "inchikey": "XKRFYHLGVUSROY-UHFFFAOYSA-N",
                "raw_mech_name": "AR",
                "mole_fraction": 0.9625,
                "role": "bath_gas",
            },
        ],
        "targets": [
            {
                "name": "C4H8",
                "inchikey": "VXNZUUAINFGPBY-UHFFFAOYSA-N",
                "label": "C4H8 [lumped]",
            }
        ],
        "reactor": {"type": "PFR_0D_approx", "residence_time_s": 2.0, "isothermal": True},
        "temperature_K": temperatures,
        "pressure_atm": 1.0,
        "top_k": 1,
        "mech_ids": [PICS_DEMO_MECH_ID],
        "experiment": {
            "kind": "raw_signals",
            "csv_path": "examples/exp_data_demo_pics.csv",
            "x_column": "T_K",
            "x_name": "T_K",
            "photon_energy_eV": PICS_DEMO_ENERGY_EV,
            "normalization_mode": "none",
            "normalize": False,
            "selections": [
                {
                    "species_key": pics_key,
                    "curve_id": curve_id,
                    "signal_column": column,
                    "species_label": pics_key,
                }
                for pics_key, _, curve_id, column in PICS_DEMO_SERIES
            ],
        },
        "lumped_groups": [
            {
                "group_label": "C4H8",
                "sim_species_id": "canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N",
                "exp_species_ids": ["pics:C4H8", "pics:C4H8-2", "pics:iC4H8"],
            }
        ],
    }
    case_path = examples / "exp_case_demo_pics.yaml"
    case_path.write_text(yaml.safe_dump(case, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {
        "case": str(case_path),
        "csv": str(csv_path),
        "mech_id": PICS_DEMO_MECH_ID,
        "curve_ids": [curve_id for _, _, curve_id, _ in PICS_DEMO_SERIES],
        "photon_energy_eV": PICS_DEMO_ENERGY_EV,
    }


def _generate_real_butane_demo(hub: Path, examples: Path) -> dict:
    """Convert the processed real butane experiment into a platform case.

    Source: ``mech_hub/cases/butane_flow_2021/experiment.csv``, derived from the
    raw ``温度曲线/9.8-500`` spectra in the supplied archive.  The ordinate is
    a relative ion signal, not an absolute mole fraction.
    """

    source_csv = hub / "cases" / "butane_flow_2021" / "experiment.csv"
    if not source_csv.exists():
        raise FileNotFoundError(source_csv)
    frame = pd.read_csv(source_csv)
    required = {"species", "canonical_id", "temperature_C", "signal_mean"}
    if not required.issubset(frame.columns):
        raise RuntimeError(f"unexpected experiment CSV columns: {list(frame.columns)}")

    selected = frame[frame["species"].isin(REAL_BUTANE_SPECIES)].copy()
    selected = selected[selected["canonical_id"].notna()]
    pivot = selected.pivot_table(
        index="temperature_C",
        columns="species",
        values="signal_mean",
        aggfunc="mean",
    )
    species_map = json.loads(
        (hub / "mechanisms" / REAL_BUTANE_MECH_ID / "species_map.json").read_text(encoding="utf-8")
    )
    c2i = species_map.get("canonical_to_internal", {})
    species_meta = selected.drop_duplicates("species").set_index("species")
    columns = []
    targets = []
    species_columns: dict[str, str] = {}
    for species in REAL_BUTANE_SPECIES:
        if species not in pivot.columns:
            continue
        canonical = str(species_meta.loc[species, "canonical_id"])
        if canonical not in c2i:
            continue
        column = species.replace("/", "_").replace(" ", "_")
        columns.append((species, column, canonical))
        targets.append({"name": species, "inchikey": canonical, "label": species})
        species_columns[f"canonical:{canonical}"] = column

    if not columns:
        raise RuntimeError("no real butane species map to the selected mechanism")

    wide = pd.DataFrame({"T_K": pivot.index.to_numpy(dtype=float) + 273.15})
    for species, column, _ in columns:
        wide[column] = pivot[species].to_numpy(dtype=float)

    csv_path = examples / "exp_data_butane_real.csv"
    with csv_path.open("w", encoding="utf-8") as handle:
        handle.write(
            "# REAL EXPERIMENT DATA: relative VUV TOF-MS ion signal (not absolute mole fraction); "
            "derived from mech_hub/cases/butane_flow_2021/experiment.csv, "
            "which was integrated from 温度曲线/9.8-500 in Data butane oxidation sum.zip\n"
        )
        wide.to_csv(handle, index=False)

    case = {
        "case_id": "butane_flow_2021_real",
        "description": (
            "REAL n-butane oxidation experiment (500-750 °C, atmospheric flow reactor, "
            "synchrotron VUV TOF-MS). The ordinate is a relative ion signal, not an absolute "
            "mole fraction; comparison uses per-species maximum normalization and reports "
            "trend metrics only. Source: mech_hub/cases/butane_flow_2021/experiment.csv, "
            "derived from the supplied 温度曲线/9.8-500 raw spectra."
        ),
        "reactants": [
            {
                "name": "n-butane",
                "inchikey": "IJDNQMDRQITEOD-UHFFFAOYSA-N",
                "raw_mech_name": "C4H10",
                "mole_fraction": 0.005,
                "role": "fuel",
            },
            {
                "name": "oxygen",
                "inchikey": "MYMOFIZGZYHOMD-UHFFFAOYSA-N",
                "raw_mech_name": "O2",
                "mole_fraction": 0.0325,
                "role": "oxidizer",
            },
            {
                "name": "argon",
                "inchikey": "XKRFYHLGVUSROY-UHFFFAOYSA-N",
                "raw_mech_name": "AR",
                "mole_fraction": 0.9625,
                "role": "bath_gas",
            },
        ],
        "targets": targets,
        "reactor": {"type": "PFR_0D_approx", "residence_time_s": 2.0, "isothermal": True},
        "temperature_K": [float(x) for x in wide["T_K"]],
        "pressure_atm": 1.0,
        "top_k": 1,
        "mech_ids": [REAL_BUTANE_MECH_ID],
        "experiment": {
            "kind": "quantified_csv",
            "csv_path": "examples/exp_data_butane_real.csv",
            "quantity": "relative_ion_signal",
            "x_column": "T_K",
            "x_name": "T_K",
            "species_columns": species_columns,
        },
    }
    case_path = examples / "exp_case_butane_real.yaml"
    case_path.write_text(yaml.safe_dump(case, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {
        "case": str(case_path),
        "csv": str(csv_path),
        "mech_id": REAL_BUTANE_MECH_ID,
        "species": [species for species, _, _ in columns],
        "n_temperatures": len(wide),
        "quantity": "relative_ion_signal",
        "source": str(source_csv),
    }


@app.command()
def main(
    hub_dir: Path = typer.Option(DEFAULT_HUB, "--hub-dir"),
    examples_dir: Path = typer.Option(DEFAULT_EXAMPLES, "--examples-dir"),
    pics_db: Path = typer.Option(DEFAULT_PICS_DB, "--pics-db"),
    json_output: bool = typer.Option(False, "--json"),
) -> None:
    hub_dir = Path(hub_dir).resolve()
    examples_dir = Path(examples_dir).resolve()
    registry_path = hub_dir / "registry.json"
    if not registry_path.exists():
        raise typer.BadParameter(f"real hub registry not found: {registry_path}")

    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    mechanisms = registry.get("mechanisms", [])
    ready = sum(1 for m in mechanisms if (m.get("status") or m.get("build_status")) in ("ready", "ok"))
    failed = sum(1 for m in mechanisms if (m.get("status") or m.get("build_status")) == "failed")
    if not any(m.get("mech_id") == DEMO_MECH_ID for m in mechanisms):
        raise typer.BadParameter(f"demo mechanism {DEMO_MECH_ID} not found in real hub")

    csv_path = examples_dir / "exp_data_demo.csv"
    internal = _generate_demo_csv(hub_dir, DEMO_MECH_ID, csv_path)
    case = _demo_case(DEMO_MECH_ID, "examples/exp_data_demo.csv", internal)
    case_path = examples_dir / "exp_case_demo.yaml"
    case_path.write_text(
        yaml.safe_dump(case, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    pics_demo = None
    if Path(pics_db).exists():
        pics_demo = _generate_pics_demo(hub_dir, examples_dir, Path(pics_db))
    real_butane_demo = _generate_real_butane_demo(hub_dir, examples_dir)

    readme = examples_dir / "README.md"
    readme.write_text(
        "# Demo inputs\n\n"
        "- `exp_case_demo.yaml`: methane oxidation on the real mechanism hub.\n"
        "- `exp_data_demo.csv`: **SYNTHETIC DEMO DATA** generated from a Cantera\n"
        "  simulation then deterministically perturbed. It is not a measured\n"
        "  experiment and must not be cited as such.\n"
        "- `exp_case_demo_pics.yaml`: raw-signal demo using real PICS curves for\n"
        "  C4H8 isomers and a real butane mechanism. Its CSV is also\n"
        "  **SYNTHETIC DEMO DATA**, not a measurement. It sets\n"
        "  `normalization_mode: none` so the inversion is compared as an\n"
        "  absolute concentration proxy; use `relative_sum` or\n"
        "  `internal_standard` when no absolute reference exists.\n\n"
        f"Methane mechanism: `{DEMO_MECH_ID}`.\n\n"
        f"PICS demo mechanism: `{PICS_DEMO_MECH_ID}`; photon energy "
        f"{PICS_DEMO_ENERGY_EV} eV.\n"
        "- `exp_case_butane_real.yaml`: **REAL** n-butane oxidation data\n"
        "  (relative VUV TOF-MS ion signal, 500–750 °C) derived from\n"
        "  `温度曲线/9.8-500` in the supplied archive; trend comparison only.\n",
        encoding="utf-8",
    )
    summary = {
        "hub_dir": str(hub_dir),
        "n_mechanisms": len(mechanisms),
        "ready": ready,
        "failed": failed,
        "demo_mech_id": DEMO_MECH_ID,
        "case": str(case_path),
        "csv": str(csv_path),
        "targets": list(internal),
        "synthetic_demo": True,
        "pics_demo": pics_demo,
        "real_butane_demo": real_butane_demo,
    }
    if json_output:
        typer.echo(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        typer.echo(
            f"real hub: {len(mechanisms)} mechanisms, ready={ready}, failed={failed}; "
            f"demo case -> {case_path}"
        )


if __name__ == "__main__":
    app()