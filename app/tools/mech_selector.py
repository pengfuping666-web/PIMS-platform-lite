"""Two-stage mechanism funnel with nullable metadata support.

Stage 1 is a hard filter: ready status, optional species-count cap, nullable
metadata policy, and **full reactant coverage** (every reactant must map to
the mechanism, through ``mapped_core_species``/``species_map`` or through an
explicit ``raw_mech_name``).  Stage 2 scores the survivors by target
coverage, fuel specialisation, compactness and curation.

``raw_mech_name`` is honoured even when the registry index has no entry: the
species map's ``raw_names`` (or a fast YAML scan fallback) decides.  This is
what lets an unmapped radical still be screened and simulated.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from app.data.mech_store import MechStore
from app.schemas import (
    ExpCaseSpec,
    MechCandidate,
    MechRegistryEntry,
    SelectionPrefs,
    TargetSpeciesSpec,
)

# Variants that denote the same fuel family.  Do **not** collapse iso-butane
# into butane: they are distinct fuels.
FUEL_ALIASES: dict[str, str] = {
    "n-butane": "butane",
    "normal-butane": "butane",
    "n-pentane": "pentane",
    "normal-pentane": "pentane",
    "n-hexane": "hexane",
    "normal-hexane": "hexane",
    "n-heptane": "heptane",
    "normal-heptane": "heptane",
    "n-octane": "octane",
    "normal-octane": "octane",
    "n-decane": "decane",
    "n-dodecane": "dodecane",
    "1-butene": "butene",
    "2-butene": "butene",
    "iso-butene": "butene",
    "i-butene": "butene",
    "1-pentene": "pentene",
    "propylene": "propene",
    "ethene": "ethylene",
}


def normalize_fuel(name: str | None) -> str:
    if not name:
        return ""
    value = str(name).strip().lower().replace("_", "-").replace(" ", "-")
    return FUEL_ALIASES.get(value, value)


def load_species_anchor(path: Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    species = payload.get("species", [])
    by_id: dict[str, dict[str, Any]] = {}
    by_alias: dict[str, dict[str, Any]] = {}
    by_smiles: dict[str, dict[str, Any]] = {}
    by_pics: dict[str, dict[str, Any]] = {}
    for entry in species:
        by_id[str(entry["canonical_id"])] = entry
        for alias in [entry.get("name", ""), *entry.get("aliases", [])]:
            if alias:
                by_alias[str(alias).strip().lower()] = entry
        if entry.get("smiles"):
            by_smiles[str(entry["smiles"]).strip()] = entry
        for key in entry.get("pics_species_keys", []) or []:
            by_pics[str(key).strip().lower()] = entry
    return {
        "payload": payload,
        "species": species,
        "by_id": by_id,
        "by_alias": by_alias,
        "by_smiles": by_smiles,
        "by_pics": by_pics,
    }


def _identity_entry(
    *,
    inchikey: str | None,
    smiles: str | None,
    pics_species_key: str | None,
    name: str | None,
    anchor: dict[str, Any],
) -> dict[str, Any] | None:
    entry = anchor["by_id"].get(inchikey) if inchikey else None
    if entry is None and smiles:
        entry = anchor["by_smiles"].get(smiles.strip())
    if entry is None and pics_species_key:
        entry = anchor["by_pics"].get(pics_species_key.strip().lower())
    if entry is None and name:
        entry = anchor["by_alias"].get(name.strip().lower())
    return entry


def _target_identity(
    target: TargetSpeciesSpec, anchor: dict[str, Any]
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    entry = _identity_entry(
        inchikey=target.inchikey,
        smiles=target.smiles,
        pics_species_key=target.pics_species_key,
        name=target.name,
        anchor=anchor,
    )
    canonical = str(entry["canonical_id"]) if entry is not None else target.inchikey
    return canonical, target.raw_mech_name, entry


def _target_label(target: TargetSpeciesSpec) -> str:
    return target.label or target.name or target.raw_mech_name or target.inchikey or target.pics_species_key or "target"


def resolve_target_identity(
    target: TargetSpeciesSpec, anchor: dict[str, Any]
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """Public wrapper for target identity resolution."""
    return _target_identity(target, anchor)


def _size_score(n_species: int | None) -> float:
    """Monotone compactness score: fewer species always scores higher."""

    if not n_species or n_species <= 0:
        return 0.5
    return float(math.exp(-0.25 * math.log10(max(int(n_species), 10))))


def _fuel_score(entry: dict[str, Any], case: ExpCaseSpec) -> tuple[float, list[str]]:
    fuels = {normalize_fuel(f) for f in entry.get("fuels", []) or [] if str(f).strip()}
    fuel_reactants = [r for r in case.reactants if r.role == "fuel"]
    if not fuel_reactants:
        return 0.5, ["case has no fuel reactant; fuel specialization neutral"]
    if not fuels:
        return 0.6, ["mechanism fuel metadata missing; fuel specialization reduced"]

    warnings: list[str] = []
    scores: list[float] = []
    for fuel in fuel_reactants:
        candidates = {
            normalize_fuel(value)
            for value in (fuel.name, fuel.raw_mech_name, fuel.smiles, fuel.inchikey, fuel.pics_species_key)
            if value
        }
        score = 1.0 if candidates & fuels else 0.0
        scores.append(score)
        if score == 0.0:
            warnings.append(
                f"mechanism does not list fuel {sorted(c for c in candidates if c)} (registry fuels: {sorted(fuels)})"
            )
    # Multi-fuel cases: best match wins; the mean is reported when it differs.
    best = max(scores)
    if len(scores) > 1 and best != sum(scores) / len(scores):
        warnings.append(
            f"multi-fuel scoring uses the best match ({best:.2f}); mean was {sum(scores)/len(scores):.2f}"
        )
    return best, warnings


def _metadata_check(
    entry: dict[str, Any], case: ExpCaseSpec, allow_unknown: bool
) -> tuple[bool, list[str]]:
    """Nullable metadata policy: present -> 10% tolerance; null -> policy."""

    warnings: list[str] = []
    t_range = entry.get("T_range_K")
    if t_range is None:
        if not allow_unknown:
            return False, ["T_range_K metadata is null and allow_unknown_metadata=False"]
        warnings.append("T_range_K metadata is null; temperature hard filter skipped")
    else:
        lo, hi = float(t_range[0]), float(t_range[1])
        tol = max(0.1 * (hi - lo), 1e-9)
        case_lo, case_hi = min(case.temperature_K), max(case.temperature_K)
        if case_lo < lo - tol or case_hi > hi + tol:
            return False, [f"case T range exceeds mechanism range {t_range}"]

    p_range = entry.get("P_range_atm")
    if p_range is None:
        if not allow_unknown:
            return False, ["P_range_atm metadata is null and allow_unknown_metadata=False"]
        warnings.append("P_range_atm metadata is null; pressure hard filter skipped")
    else:
        lo, hi = float(p_range[0]), float(p_range[1])
        tol = max(0.1 * (hi - lo), 1e-9)
        if not (lo - tol <= case.pressure_atm <= hi + tol):
            return False, [f"case pressure {case.pressure_atm} atm outside mechanism range {p_range}"]

    regimes = entry.get("regimes")
    if case.regime is not None:
        if regimes is None:
            if not allow_unknown:
                return False, ["regimes metadata is null and allow_unknown_metadata=False"]
            warnings.append("regimes metadata is null; regime hard filter skipped")
        elif str(case.regime).lower() not in {str(r).lower() for r in regimes}:
            return False, [f"case regime {case.regime!r} not in mechanism regimes {regimes}"]
    return True, warnings


def _name_in(values: list[str], raw: str) -> bool:
    lowered = raw.lower()
    return any(str(value).lower() == lowered for value in values)


class _MechanismIndex:
    """Lazy per-mechanism species lookups shared by both stages."""

    def __init__(self, store: MechStore):
        self.store = store
        self._maps: dict[str, dict[str, Any]] = {}
        self._names: dict[str, set[str]] = {}
        self._lower_names: dict[str, set[str]] = {}

    def species_map(self, mech_id: str) -> dict[str, Any]:
        if mech_id not in self._maps:
            try:
                self._maps[mech_id] = self.store.load_species_map(mech_id)
            except Exception:  # noqa: BLE001 - missing map is treated as empty
                self._maps[mech_id] = {}
        return self._maps[mech_id]

    def species_names(self, mech_id: str) -> set[str]:
        if mech_id not in self._names:
            try:
                self._names[mech_id] = self.store.load_species_names(mech_id)
            except Exception:  # noqa: BLE001 - unreadable YAML is treated as empty
                self._names[mech_id] = set()
            self._lower_names[mech_id] = {name.lower() for name in self._names[mech_id]}
        return self._names[mech_id]

    def has_raw(self, mech_id: str, raw: str) -> bool:
        species_map = self.species_map(mech_id)
        internal = species_map.get("internal_to_canonical") or {}
        if raw in internal:
            return True
        return raw.lower() in self._lower_names_for(mech_id)

    def _lower_names_for(self, mech_id: str) -> set[str]:
        if mech_id not in self._lower_names:
            self.species_names(mech_id)
        return self._lower_names.get(mech_id, set())


def _reactant_covered(
    entry: dict[str, Any],
    reactant: Any,
    anchor: dict[str, Any],
    index: _MechanismIndex,
) -> tuple[bool, str | None]:
    mech_id = str(entry["mech_id"])
    mapped = entry.get("mapped_core_species") or {}
    identity = _identity_entry(
        inchikey=reactant.inchikey,
        smiles=reactant.smiles,
        pics_species_key=reactant.pics_species_key,
        name=reactant.name,
        anchor=anchor,
    )
    canonical = str(identity["canonical_id"]) if identity is not None else reactant.inchikey
    if canonical and mapped.get(canonical):
        return True, None

    raw = reactant.raw_mech_name
    if raw:
        for names in mapped.values():
            if _name_in(list(names), raw):
                return True, None
        species_map = index.species_map(mech_id)
        if raw in (species_map.get("internal_to_canonical") or {}):
            return True, None
        if index.has_raw(mech_id, raw):
            return True, None

    label = reactant.name or reactant.raw_mech_name or reactant.inchikey or reactant.smiles
    return False, f"reactant {label!r} is not covered by {mech_id}"


def _target_coverage(
    entry: dict[str, Any],
    targets: list[TargetSpeciesSpec],
    anchor: dict[str, Any],
    index: _MechanismIndex,
    allow_lumped: bool,
) -> tuple[float, list[str], dict[str, str], list[str], list[str]]:
    mech_id = str(entry["mech_id"])
    mapped = entry.get("mapped_core_species") or {}
    c2i = index.species_map(mech_id).get("canonical_to_internal") or {}
    total = sum(t.weight for t in targets)
    gained = 0.0
    exact: list[str] = []
    lumped: dict[str, str] = {}
    fallback: list[str] = []
    warnings: list[str] = []

    for target in targets:
        canonical, raw, anchor_entry = _target_identity(target, anchor)
        label = _target_label(target)
        names: list[str] = []
        if canonical:
            names = list(c2i.get(canonical) or mapped.get(canonical) or [])
        quality = 0.0
        if names:
            if anchor_entry is not None and anchor_entry.get("is_group"):
                if allow_lumped:
                    lumped[label] = ",".join(names)
                    quality = 0.7
                else:
                    warnings.append(f"target {label}: lumped group skipped (allow_lumped=False)")
            else:
                exact.append(label)
                quality = 1.0
        elif raw and index.has_raw(mech_id, raw):
            fallback.append(label)
            quality = 0.7
        if quality == 0.0:
            warnings.append(f"target {label} is not present/mapped in mechanism")
        gained += target.weight * quality

    return (gained / total if total else 0.0), exact, lumped, fallback, warnings


def _to_entry(entry: dict[str, Any]) -> MechRegistryEntry:
    allowed = set(MechRegistryEntry.model_fields)
    return MechRegistryEntry.model_validate({k: v for k, v in entry.items() if k in allowed})


def select_mechanisms(
    store: MechStore,
    case: ExpCaseSpec,
    prefs: SelectionPrefs | None = None,
    *,
    anchor_path: Path,
    top_k: int | None = None,
) -> list[MechCandidate]:
    """Return the top-K mechanisms surviving the two-stage funnel."""

    if prefs is None:
        prefs = SelectionPrefs(
            top_k=top_k or case.top_k,
            max_species=case.max_species,
            allow_lumped=case.allow_lumped,
            allow_unknown_metadata=case.allow_unknown_metadata,
        )
    elif top_k is not None:
        prefs = prefs.model_copy(update={"top_k": top_k})

    anchor = load_species_anchor(anchor_path)
    index = _MechanismIndex(store)
    entries = [e for e in store.load_registry(include_failed=False) if e.get("status") == "ready"]

    candidates: list[MechCandidate] = []
    for entry in entries:
        n_species = entry.get("n_species")
        if prefs.max_species is not None and n_species is not None and int(n_species) > prefs.max_species:
            continue
        ok, meta_warnings = _metadata_check(entry, case, prefs.allow_unknown_metadata)
        if not ok:
            continue

        reactant_failures: list[str] = []
        for reactant in case.reactants:
            covered, reason = _reactant_covered(entry, reactant, anchor, index)
            if not covered and reason:
                reactant_failures.append(reason)
        if reactant_failures:
            continue

        coverage, exact, lumped, fallback, warnings = _target_coverage(
            entry, case.targets, anchor, index, prefs.allow_lumped
        )
        fuel_score, fuel_warnings = _fuel_score(entry, case)
        size_score = _size_score(n_species)
        score = (
            0.55 * coverage
            + 0.20 * fuel_score
            + 0.15 * size_score
            + 0.10 * (1.0 if entry.get("curated") else 0.0)
        )
        candidates.append(
            MechCandidate(
                mech_id=str(entry["mech_id"]),
                display_name=str(entry.get("display_name") or entry["mech_id"]),
                score=min(1.0, max(0.0, float(score))),
                coverage=float(coverage),
                fuel_score=float(fuel_score),
                size_score=float(size_score),
                exact_targets=exact,
                lumped_targets=lumped,
                fallback_targets=fallback,
                warnings=list(
                    dict.fromkeys([*meta_warnings, *warnings, *fuel_warnings])
                ),
                registry=_to_entry(entry),
            )
        )

    # Compactness is also the tie-break: fewer species wins.
    candidates.sort(
        key=lambda c: (-c.score, c.registry.n_species or 10**9, c.mech_id)
    )
    return candidates[: prefs.top_k]