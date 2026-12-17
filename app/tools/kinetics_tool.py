"""Stateless Cantera reactor wrappers.

Reactor labels are physically explicit and share one thermal-boundary switch
(``ReactorSpec.isothermal`` -> ``energy="off" | "on"``):

* ``PFR_0D_approx``: 0-D constant-pressure batch approximation (not a PFR).
* ``PFR_1D``: ``ct.FlowReactor`` with mass flow, area and axial distance.
* ``JSR``: well-mixed CSTR network with two mass-flow controllers; the loaded
  ``ct.Solution`` is cloned rather than re-parsed from YAML.
* ``Batch``: constant-pressure batch reactor (adiabatic by default when
  ``isothermal=False``).

Units are SI (K, Pa via atm conversion, s, m, kg/s, m^2).
"""

from __future__ import annotations

import hashlib
import json
import traceback
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.schemas import SPECIES_CURVE_COLUMNS


def _energy_flag(isothermal: bool) -> str:
    return "off" if isothermal else "on"


def _new_gas(mech_yaml: str, temperature_K: float, pressure_atm: float, composition: dict[str, float]) -> Any:
    import cantera as ct

    gas = ct.Solution(mech_yaml)
    gas.TPX = float(temperature_K), float(pressure_atm) * ct.one_atm, composition
    return gas


def _reactant_composition(reactants: list[dict[str, Any]]) -> dict[str, float]:
    return {str(r["name"]): float(r["mole_fraction"]) for r in reactants}


def _target_values(gas: Any, target_specs: list[dict[str, Any]]) -> tuple[dict[str, float], list[str]]:
    values: dict[str, float] = {}
    warnings: list[str] = []
    names = set(gas.species_names)
    for target in target_specs:
        species_id = str(target["species_id"])
        internal = [str(x) for x in target.get("mech_names", [])]
        missing = [name for name in internal if name not in names]
        if missing:
            warnings.append(f"target {species_id}: species missing in mechanism: {missing}")
            values[species_id] = float("nan")
            continue
        values[species_id] = float(sum(gas.X[gas.species_index(name)] for name in internal))
    return values, warnings


def _state_rows(
    *,
    target_specs: list[dict[str, Any]],
    temperature: float,
    pressure: float,
    composition: np.ndarray,
    x_name: str,
    x_value: float,
    source_id: str,
    gas_names: list[str],
    species_index: dict[str, int],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build long-format rows plus mapping warnings from a raw state vector."""

    values: dict[str, float] = {}
    warnings: list[str] = []
    for target in target_specs:
        species_id = str(target["species_id"])
        internal = [str(x) for x in target.get("mech_names", [])]
        missing = [name for name in internal if name not in species_index]
        if missing:
            warnings.append(f"target {species_id}: species missing in mechanism: {missing}")
            values[species_id] = float("nan")
            continue
        values[species_id] = float(sum(float(composition[species_index[name]]) for name in internal))
    rows = []
    for target in target_specs:
        species_id = str(target["species_id"])
        rows.append(
            {
                "x_name": x_name,
                "x_value": float(x_value),
                "species_id": species_id,
                "species_label": str(target.get("species_label") or species_id),
                "mapping_type": str(target.get("mapping_type") or "exact"),
                "mole_fraction": float(values.get(species_id, np.nan)),
                "source_id": source_id,
                "pics_curve_id": None,
            }
        )
    return rows, warnings


def _reset_gas(gas: Any, temperature_K: float, pressure_atm: float, composition: dict[str, float]) -> None:
    """Reset a previously loaded phase to the inlet state (no YAML re-parse)."""

    import cantera as ct

    gas.TPX = float(temperature_K), float(pressure_atm) * ct.one_atm, composition


def _gas_index(gas: Any) -> tuple[list[str], dict[str, int]]:
    names = list(gas.species_names)
    return names, {name: i for i, name in enumerate(names)}


def _snapshot_state(phase: Any) -> tuple[float, float, np.ndarray]:
    return float(phase.T), float(phase.P), np.array(phase.X, copy=True)


def _run_zero_d(
    gas: Any,
    tau: float,
    *,
    energy: str,
    time_series: bool,
    sample_points: int,
) -> list[tuple[float, float, float, np.ndarray]]:
    """Constant-pressure 0-D reactor; returns (t, T, P, X) snapshots."""

    import cantera as ct

    reactor = ct.IdealGasConstPressureReactor(gas, energy=energy, clone=False)
    network = ct.ReactorNet([reactor])
    if not time_series:
        # Outlet mode: exactly one state, at t=tau.  Emitting the initial state
        # here would duplicate the x point and halve the apparent conversion.
        network.advance(float(tau))
        return [(float(tau), *_snapshot_state(reactor.phase))]

    snapshots: list[tuple[float, float, float, np.ndarray]] = [(0.0, *_snapshot_state(reactor.phase))]
    times = np.linspace(0.0, float(tau), max(2, int(sample_points)))
    for time in times[1:]:
        network.advance(float(time))
        snapshots.append((float(time), *_snapshot_state(reactor.phase)))
    return snapshots


def _run_pfr_1d(
    gas: Any,
    *,
    mass_flow_kg_s: float,
    area_m2: float,
    length_m: float,
    sample_points: int,
    energy: str,
) -> list[tuple[float, float, float, np.ndarray]]:
    """``ct.FlowReactor`` axial profile; returns (z, T, P, X) snapshots."""

    import cantera as ct

    reactor = ct.FlowReactor(gas, energy=energy, clone=False)
    reactor.mass_flow_rate = float(mass_flow_kg_s)
    reactor.area = float(area_m2)
    network = ct.ReactorNet([reactor])
    z_values = np.linspace(0.0, float(length_m), max(2, int(sample_points)))
    snapshots: list[tuple[float, float, float, np.ndarray]] = [(0.0, *_snapshot_state(reactor.phase))]
    for z in z_values[1:]:
        network.advance(float(z))
        snapshots.append((float(z), *_snapshot_state(reactor.phase)))
    return snapshots


def _jsr_network(
    *,
    mech_yaml: str,
    inlet_temperature: float,
    inlet_pressure_atm: float,
    inlet_composition: dict[str, float],
    tau: float,
    energy: str,
    volume_m3: float,
    loaded_gas: Any | None = None,
) -> tuple[Any, Any, float]:
    """Build a CSTR network by cloning an already loaded ``ct.Solution``.

    ``clone=True`` lets Cantera copy the loaded phase internally; the YAML file
    is never parsed a second time.
    """

    import cantera as ct

    if loaded_gas is None:  # only used by callers without a prepared gas object
        loaded_gas = _new_gas(mech_yaml, inlet_temperature, inlet_pressure_atm, inlet_composition)
        loaded_gas.TPX = inlet_temperature, inlet_pressure_atm * ct.one_atm, inlet_composition

    upstream = ct.Reservoir(loaded_gas, clone=True)
    downstream = ct.Reservoir(loaded_gas, clone=True)
    reactor = ct.IdealGasConstPressureReactor(loaded_gas, energy=energy, clone=True)
    mass_flow = float(loaded_gas.density) * volume_m3 / float(tau)
    inlet = ct.MassFlowController(upstream, reactor)
    inlet.mass_flow_coeff = mass_flow
    outlet = ct.MassFlowController(reactor, downstream)
    outlet.mass_flow_coeff = mass_flow
    return ct.ReactorNet([reactor]), reactor, mass_flow


def _advance_to_steady_state(network: Any) -> None:
    """Indirection so the fallback path can be exercised in tests."""

    network.advance_to_steady_state()


def _run_jsr(
    gas: Any,
    *,
    tau: float,
    mech_yaml: str,
    temperature: float,
    pressure_atm: float,
    composition: dict[str, float],
    energy: str,
) -> tuple[tuple[float, float, np.ndarray], list[str]]:
    """Steady CSTR with a clean-network ``20 * tau`` fallback."""

    warnings: list[str] = []
    volume_m3 = 1.0e-4
    network, reactor, _ = _jsr_network(
        mech_yaml=mech_yaml,
        inlet_temperature=temperature,
        inlet_pressure_atm=pressure_atm,
        inlet_composition=composition,
        tau=tau,
        energy=energy,
        volume_m3=volume_m3,
        loaded_gas=gas,
    )
    try:
        _advance_to_steady_state(network)
        state = _snapshot_state(reactor.phase)
    except Exception as exc:  # noqa: BLE001 - documented fallback
        warnings.append(
            f"JSR steady-state solver failed ({type(exc).__name__}: {exc}); "
            f"rebuilt a clean network and advanced 20*tau"
        )
        network, reactor, _ = _jsr_network(
            mech_yaml=mech_yaml,
            inlet_temperature=temperature,
            inlet_pressure_atm=pressure_atm,
            inlet_composition=composition,
            tau=tau,
            energy=energy,
            volume_m3=volume_m3,
            loaded_gas=gas,
        )
        # Fresh network starts at t=0, so this cannot regress the clock.
        network.advance(20.0 * float(tau))
        state = _snapshot_state(reactor.phase)
    return state, warnings


def simulate_mechanism(
    mech_yaml: str,
    case: dict[str, Any],
    target_specs: list[dict[str, Any]],
    *,
    sample_points: int = 50,
) -> pd.DataFrame:
    """Run one mechanism and return a long table with the shared contract."""

    mech_id = str(case.get("mech_id") or Path(mech_yaml).parent.name)
    composition = _reactant_composition(case["reactants"])
    pressure_atm = float(case.get("pressure_atm", 1.0))
    temperatures = [float(t) for t in case.get("temperature_K", [])]
    if not temperatures:
        raise ValueError("case temperature_K is empty")

    reactor_spec = dict(case["reactor"])
    reactor_type = str(reactor_spec["type"])
    isothermal = bool(reactor_spec.get("isothermal", True))
    output_mode = str(reactor_spec.get("output_mode", "outlet"))
    energy = _energy_flag(isothermal)

    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    gas = _new_gas(mech_yaml, temperatures[0], pressure_atm, composition)
    gas_names, gas_index = _gas_index(gas)

    if reactor_type == "PFR_1D":
        mass_flow = float(reactor_spec["mass_flow_kg_s"])
        area = float(reactor_spec["area_m2"])
        length = float(reactor_spec["length_m"])
        if len(temperatures) > 1:
            # Multi-temperature sweep: report the reactor outlet at each T.
            for temperature in temperatures:
                _reset_gas(gas, temperature, pressure_atm, composition)
                snapshots = _run_pfr_1d(
                    gas,
                    mass_flow_kg_s=mass_flow,
                    area_m2=area,
                    length_m=length,
                    sample_points=2,
                    energy=energy,
                )
                _, t_final, p_final, x_final = snapshots[-1]
                state_rows, state_warnings = _state_rows(
                    target_specs=target_specs,
                    temperature=t_final,
                    pressure=p_final,
                    composition=x_final,
                    x_name="T_K",
                    x_value=temperature,
                    source_id=mech_id,
                    gas_names=gas_names,
                    species_index=gas_index,
                )
                rows.extend(state_rows)
                warnings.extend(state_warnings)
        else:
            snapshots = _run_pfr_1d(
                gas,
                mass_flow_kg_s=mass_flow,
                area_m2=area,
                length_m=length,
                sample_points=sample_points,
                energy=energy,
            )
            for z, temperature, pressure, xvec in snapshots:
                state_rows, state_warnings = _state_rows(
                    target_specs=target_specs,
                    temperature=temperature,
                    pressure=pressure,
                    composition=xvec,
                    x_name="z_m",
                    x_value=z,
                    source_id=mech_id,
                    gas_names=gas_names,
                    species_index=gas_index,
                )
                rows.extend(state_rows)
                warnings.extend(state_warnings)
    elif reactor_type in ("PFR_0D_approx", "Batch"):
        tau = float(reactor_spec["residence_time_s"])
        time_series = output_mode == "time_series"
        if time_series and len(temperatures) > 1:
            warnings.append(
                "time_series output uses the first temperature; additional temperatures ignored"
            )
            temperatures = temperatures[:1]
        for temperature in temperatures:
            # Reuse the phase parsed above; only reset the inlet state.
            _reset_gas(gas, temperature, pressure_atm, composition)
            snapshots = _run_zero_d(
                gas,
                tau,
                energy=energy,
                time_series=time_series,
                sample_points=sample_points,
            )
            for time, t_state, p_state, xvec in snapshots:
                state_rows, state_warnings = _state_rows(
                    target_specs=target_specs,
                    temperature=t_state,
                    pressure=p_state,
                    composition=xvec,
                    x_name="time_s" if time_series else "T_K",
                    x_value=time if time_series else temperature,
                    source_id=mech_id,
                    gas_names=gas_names,
                    species_index=gas_index,
                )
                rows.extend(state_rows)
                warnings.extend(state_warnings)
    elif reactor_type == "JSR":
        tau = float(reactor_spec["residence_time_s"])
        if output_mode == "time_series":
            warnings.append("JSR ignores output_mode=time_series; steady outlet is reported")
        for temperature in temperatures:
            _reset_gas(gas, temperature, pressure_atm, composition)
            (t_state, p_state, xvec), jsr_warnings = _run_jsr(
                gas,
                tau=tau,
                mech_yaml=mech_yaml,
                temperature=temperature,
                pressure_atm=pressure_atm,
                composition=composition,
                energy=energy,
            )
            warnings.extend(jsr_warnings)
            state_rows, state_warnings = _state_rows(
                target_specs=target_specs,
                temperature=t_state,
                pressure=p_state,
                composition=xvec,
                x_name="T_K",
                x_value=temperature,
                source_id=mech_id,
                gas_names=gas_names,
                species_index=gas_index,
            )
            rows.extend(state_rows)
            warnings.extend(state_warnings)
    else:
        raise ValueError(f"unsupported reactor type: {reactor_type}")

    df = pd.DataFrame.from_records(rows)
    if df.empty:
        raise RuntimeError("simulation produced no rows")
    df = df.loc[:, list(SPECIES_CURVE_COLUMNS)]
    df.attrs["warnings"] = list(dict.fromkeys(warnings))
    df.attrs["reactor_type"] = reactor_type
    df.attrs["isothermal"] = isothermal
    df.attrs["x_name"] = str(df["x_name"].iloc[0])
    df.attrs["mech_id"] = mech_id
    return df


def simulate_mechanism_worker(payload: dict[str, Any]) -> dict[str, Any]:
    """Top-level picklable ProcessPool worker.

    Returns ``ArtifactRef``-shaped dictionaries so the generic runner does not
    need to know anything about kinetics.
    """

    mech_id = str(payload.get("mech_id", "unknown"))
    try:
        df = simulate_mechanism(
            str(payload["mech_yaml"]),
            dict(payload["case"]),
            list(payload["target_specs"]),
            sample_points=int(payload.get("sample_points", 50)),
        )
        output_path = Path(str(payload["output_path"]))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(output_path, index=False)
        digest = hashlib.sha256(output_path.read_bytes()).hexdigest()
        run_dir = Path(str(payload["run_dir"])).resolve()
        try:
            rel_path = output_path.resolve().relative_to(run_dir).as_posix()
        except ValueError:
            rel_path = output_path.name
        warnings = list(df.attrs.get("warnings", [])) + list(payload.get("build_warnings", []))
        artifact = {
            "run_id": str(payload["run_id"]),
            "artifact_id": f"sim_{mech_id}",
            "kind": "sim_curves",
            "rel_path": rel_path,
            "sha256": digest,
            "metadata": {
                "mech_id": mech_id,
                "n_rows": int(len(df)),
                "warnings": list(dict.fromkeys(warnings)),
                "reactor_type": df.attrs.get("reactor_type"),
                "isothermal": df.attrs.get("isothermal"),
                "x_name": df.attrs.get("x_name"),
            },
        }
        # Persist the sidecar in the worker so a crashed parent never leaves a
        # hashable artifact without provenance.
        sidecar = output_path.with_name(f"{output_path.name}.artifact.json")
        sidecar.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "mech_id": mech_id, "artifacts": [artifact], "warnings": warnings}
    except Exception:  # noqa: BLE001 - full traceback is persisted
        return {
            "ok": False,
            "mech_id": mech_id,
            "error": traceback.format_exc(),
            "warnings": [],
        }