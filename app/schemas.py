"""Cross-layer data contracts (Pydantic v2).

This module is deliberately dependency-free with respect to the rest of the
application: it imports only Pydantic and pandas.  L2, L3 and L4 may import it;
it must never import services, tools, data access or UI code.

The module is also the single source of truth for the Agent/MCP tool schemas:
``app.interface.mcp_stub.tool_manifest()`` exports ``model_json_schema()`` of
the request models defined here, so field names can never drift from the
handlers.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

SPECIES_CURVE_COLUMNS: tuple[str, ...] = (
    "x_name",
    "x_value",
    "species_id",
    "species_label",
    "mapping_type",
    "mole_fraction",
    "source_id",
    "pics_curve_id",
)

ALIGNED_COLUMNS: tuple[str, ...] = (
    "source_id",
    "x_name",
    "x_value",
    "species_id",
    "species_label",
    "mole_fraction_sim",
    "mole_fraction_exp",
    "pics_curve_id",
    "sim_mapping_type",
    "exp_mapping_type",
    "mapping_type",
)

X_NAMES = ("T_K", "time_s", "z_m")
MAPPING_TYPES = ("exact", "lumped", "raw_fallback", "experiment", "lumped_sum")
REACTOR_TYPES = ("PFR_0D_approx", "PFR_1D", "JSR", "Batch")
NORMALIZATION_MODES = ("relative_sum", "internal_standard", "none")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def validate_curve_frame(
    df: pd.DataFrame,
    *,
    allow_empty: bool = False,
    check_unique: bool = False,
) -> pd.DataFrame:
    """Validate and reorder a simulation/experiment long table.

    Missing values in ``mole_fraction`` are allowed and must be ``NaN``; they
    are never silently replaced by zero.  ``pics_curve_id`` may be ``None`` for
    simulation rows and must remain traceable for experiment rows.

    With ``check_unique=True`` the natural key
    ``(source_id, species_id, x_name, x_value)`` must be unique and a single
    ``x_name`` must be used across the table.  Merged simulation tables enable
    this so an accidental duplicate state (for example a 0-D outlet row at both
    t=0 and t=tau) fails loudly instead of biasing the comparison.
    """

    missing = [c for c in SPECIES_CURVE_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"curve table missing columns: {missing}")
    if df.empty and not allow_empty:
        raise ValueError("curve table is empty")

    bad_x = sorted(set(df["x_name"].dropna().astype(str)) - set(X_NAMES))
    if bad_x:
        raise ValueError(f"invalid x_name values: {bad_x}")
    bad_mapping = sorted(set(df["mapping_type"].dropna().astype(str)) - set(MAPPING_TYPES))
    if bad_mapping:
        raise ValueError(f"invalid mapping_type values: {bad_mapping}")
    if not pd.api.types.is_numeric_dtype(df["x_value"]):
        raise ValueError("x_value must be numeric")
    if not pd.api.types.is_numeric_dtype(df["mole_fraction"]):
        raise ValueError("mole_fraction must be numeric")

    if check_unique:
        if df["x_name"].nunique(dropna=False) != 1:
            raise ValueError(
                f"x_name must be unique across a merged table, got {sorted(df['x_name'].unique())}"
            )
        key = ["source_id", "species_id", "x_name", "x_value"]
        duplicated = df.duplicated(key, keep=False)
        if duplicated.any():
            sample = df.loc[duplicated, key].head(3).to_dict("records")
            raise ValueError(
                f"duplicate curve rows for key {key}: {int(duplicated.sum())} rows, e.g. {sample}"
            )

    out = df.loc[:, list(SPECIES_CURVE_COLUMNS)].copy()
    return out


def validate_aligned_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Validate the aligned experiment/simulation table by contract."""

    missing = [c for c in ALIGNED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"aligned table missing columns: {missing}")
    if df.empty:
        raise ValueError("aligned table is empty")
    for column in ("mole_fraction_sim", "mole_fraction_exp"):
        if not pd.api.types.is_numeric_dtype(df[column]):
            raise ValueError(f"{column} must be numeric")
    return df.loc[:, list(ALIGNED_COLUMNS)].copy()


class ArtifactRef(BaseModel):
    """A persisted artifact inside ``workspace/runs/<run_id>/``."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(description="Run identifier owning the artifact")
    artifact_id: str = Field(description="Stable artifact identifier inside the run")
    kind: Literal[
        "sim_curves",
        "exp_quant",
        "compare_plot",
        "compare_metrics",
        "compare_report",
        "compare_aligned",
        "raw_signal",
    ] = Field(description="Artifact semantic type")
    rel_path: str = Field(description="Path relative to workspace/runs/<run_id>")
    sha256: str = Field(description="SHA-256 of the persisted bytes")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Free-form provenance metadata")


class JobRecord(BaseModel):
    """Persistent state of one asynchronous worker job."""

    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(description="Job identifier")
    run_id: str = Field(description="Run identifier")
    status: Literal["queued", "running", "succeeded", "failed"] = Field(description="Job state")
    created_at: datetime = Field(default_factory=utcnow, description="Creation time (UTC)")
    updated_at: datetime = Field(default_factory=utcnow, description="Last update time (UTC)")
    progress: float = Field(default=0.0, ge=0.0, le=1.0, description="Progress in [0, 1]")
    result_refs: list[ArtifactRef] = Field(default_factory=list, description="Artifacts produced by the job")
    error: str | None = Field(default=None, description="Full traceback when the job failed")


class ReactantSpec(BaseModel):
    """A reactant or bath gas with at least one identity anchor."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Human-readable name")
    smiles: str | None = Field(default=None, description="Canonical SMILES")
    inchikey: str | None = Field(default=None, description="InChIKey")
    raw_mech_name: str | None = Field(default=None, description="Species name inside a mechanism")
    pics_species_key: str | None = Field(default=None, description="PICS species_key")
    mole_fraction: float = Field(gt=0, le=1, description="Inlet mole fraction")
    role: Literal["fuel", "oxidizer", "bath_gas", "other"] = Field(default="other")

    @model_validator(mode="after")
    def _require_identity(self) -> "ReactantSpec":
        if not any([self.smiles, self.inchikey, self.raw_mech_name, self.pics_species_key]):
            raise ValueError("reactant needs smiles, inchikey, raw_mech_name or pics_species_key")
        return self


class TargetSpeciesSpec(BaseModel):
    """A species to extract from a simulation."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, description="Human-readable name")
    smiles: str | None = Field(default=None, description="Canonical SMILES")
    inchikey: str | None = Field(default=None, description="InChIKey")
    raw_mech_name: str | None = Field(default=None, description="Species name inside a mechanism")
    pics_species_key: str | None = Field(default=None, description="PICS species_key")
    label: str | None = Field(default=None, description="Legend label")
    weight: float = Field(default=1.0, gt=0, description="Selection weight")

    @model_validator(mode="after")
    def _require_identity(self) -> "TargetSpeciesSpec":
        if not any([self.smiles, self.inchikey, self.raw_mech_name, self.pics_species_key]):
            raise ValueError("target needs smiles, inchikey, raw_mech_name or pics_species_key")
        return self


class ReactorSpec(BaseModel):
    """Reactor configuration with explicit physical requirements per type.

    ``isothermal`` is the single thermal-boundary switch shared by all four
    reactor models: ``True`` -> Cantera ``energy="off"``, ``False`` ->
    ``energy="on"``.  ``output_mode`` only applies to the zero-dimensional
    models (``PFR_0D_approx`` and ``Batch``).
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["PFR_0D_approx", "PFR_1D", "JSR", "Batch"] = Field(description="Reactor model")
    residence_time_s: float | None = Field(default=None, gt=0, description="Residence / final time [s]")
    mass_flow_kg_s: float | None = Field(default=None, gt=0, description="PFR_1D mass flow [kg/s]")
    area_m2: float | None = Field(default=None, gt=0, description="PFR_1D cross-section [m^2]")
    length_m: float | None = Field(default=None, gt=0, description="PFR_1D length [m]")
    isothermal: bool = Field(default=True, description="True: energy=off (isothermal); False: adiabatic")
    output_mode: Literal["outlet", "time_series"] = Field(
        default="outlet",
        description="PFR_0D_approx/Batch: 'outlet' sweep or 'time_series' single-point evolution",
    )

    @model_validator(mode="after")
    def _check_required_fields(self) -> "ReactorSpec":
        if self.type in ("PFR_0D_approx", "JSR", "Batch"):
            if self.residence_time_s is None:
                raise ValueError(f"{self.type} requires residence_time_s")
        if self.type == "PFR_1D":
            missing = [
                name
                for name, value in (
                    ("mass_flow_kg_s", self.mass_flow_kg_s),
                    ("area_m2", self.area_m2),
                    ("length_m", self.length_m),
                )
                if value is None
            ]
            if missing:
                raise ValueError(f"PFR_1D requires {missing}")
        return self


class PicsCurveSelection(BaseModel):
    """Select one PICS curve and one signal column for quantification."""

    model_config = ConfigDict(extra="forbid")

    species_key: str = Field(description="PICS species key")
    curve_id: str = Field(description="PICS curve identifier")
    signal_column: str = Field(description="CSV column containing the signal")
    calibration_factor: float = Field(default=1.0, description="Instrument calibration factor")
    species_label: str | None = Field(default=None, description="Optional label")


class ExperimentInput(BaseModel):
    """Experiment input attached to a case YAML."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["quantified_csv", "raw_signals"] = "quantified_csv"
    csv_path: str = Field(description="CSV path, relative to project root or absolute")
    quantity: Literal["mole_fraction", "relative_ion_signal"] = Field(
        default="mole_fraction",
        description="Physical meaning of the quantified ordinate; relative ion signals require trend normalization",
    )
    x_column: str = Field(description="Independent-variable column")
    x_name: Literal["T_K", "time_s", "z_m"] = "T_K"
    species_columns: dict[str, str] = Field(
        default_factory=dict, description="species_id -> CSV column for quantified CSV"
    )
    selections: list[PicsCurveSelection] = Field(default_factory=list)
    photon_energy_eV: float | None = Field(default=None, ge=0)
    energy_column: str | None = None
    reference_species_key: str | None = None
    reference_mole_fraction: float | None = Field(default=None, gt=0)
    normalization_mode: Literal["relative_sum", "internal_standard", "none"] = "relative_sum"
    normalize: bool = True
    pics_curve_ids: dict[str, str] = Field(default_factory=dict)


class ExpCaseSpec(BaseModel):
    """Single-file experiment/simulation design case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(description="Unique case identifier")
    description: str | None = Field(default=None)
    regime: str | None = Field(default=None, description="Optional regime label, e.g. oxidation/pyrolysis")
    reactants: list[ReactantSpec] = Field(min_length=1)
    targets: list[TargetSpeciesSpec] = Field(min_length=1)
    reactor: ReactorSpec
    temperature_K: list[float] = Field(min_length=1, description="Temperature sweep / inlet temperature [K]")
    pressure_atm: float = Field(default=1.0, gt=0)
    top_k: int = Field(default=3, ge=1, le=50)
    max_species: int | None = Field(default=1500, ge=1)
    allow_lumped: bool = True
    allow_unknown_metadata: bool = True
    mech_ids: list[str] = Field(default_factory=list, description="Optional explicit mechanism whitelist")
    experiment: ExperimentInput | None = None
    lumped_groups: list["LumpedGroupSpec"] = Field(
        default_factory=list, description="Optional N-to-1 experiment lumping rules for compare"
    )

    @model_validator(mode="after")
    def _check_and_normalize_mole_fractions(self) -> "ExpCaseSpec":
        total = sum(r.mole_fraction for r in self.reactants)
        if not (0.99 < total < 1.01):
            raise ValueError(f"reactant mole fractions must sum to ~1.0, got {total:.6f}")
        for r in self.reactants:
            r.mole_fraction = r.mole_fraction / total
        return self


class MechRegistryEntry(BaseModel):
    """Normalized mechanism registry entry."""

    model_config = ConfigDict(extra="forbid")

    mech_id: str
    display_name: str | None = None
    path: str
    mech_yaml: str | None = None
    species_map: str | None = None
    meta: str | None = None
    status: Literal["ready", "failed"]
    error_stage: str | None = None
    error_message: str | None = None
    curated: bool = False
    regimes: list[str] | None = None
    T_range_K: tuple[float, float] | None = None
    P_range_atm: tuple[float, float] | None = None
    mapped_core_species: dict[str, list[str]] = Field(default_factory=dict)
    n_species: int | None = None
    n_reactions_cantera: int | None = None
    n_reactions_chemkin: int | None = None
    source: str | None = None
    category: str | None = None
    year: int | None = None
    fuels: list[str] = Field(default_factory=list)
    elements: list[str] = Field(default_factory=list)
    precompiled: bool = False
    has_transport: bool | None = None
    has_thermo: bool | None = None


class MechCandidate(BaseModel):
    """Scored mechanism candidate."""

    model_config = ConfigDict(extra="forbid")

    mech_id: str
    display_name: str
    score: float = Field(ge=0, le=1)
    coverage: float = Field(ge=0, le=1)
    fuel_score: float | None = Field(default=None, ge=0, le=1, description="Fuel specialisation score")
    size_score: float | None = Field(default=None, ge=0, le=1, description="Compactness score (smaller is better)")
    exact_targets: list[str] = Field(default_factory=list)
    lumped_targets: dict[str, str] = Field(default_factory=dict)
    fallback_targets: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    registry: MechRegistryEntry


class SelectionPrefs(BaseModel):
    """Mechanism-screening preferences shared by the CLI, GUI and services."""

    model_config = ConfigDict(extra="forbid")

    top_k: int = Field(default=10, ge=1, le=50)
    max_species: int | None = Field(default=1500, ge=1)
    allow_lumped: bool = Field(default=True, description="Count lumped canonical groups as partial coverage")
    allow_unknown_metadata: bool = Field(
        default=True, description="Keep mechanisms whose T/P/regime metadata is null (with warnings)"
    )


class PicsCurveSummary(BaseModel):
    """PICS curve metadata, including literature and licence provenance."""

    model_config = ConfigDict(extra="forbid")

    curve_id: str
    dataset: str
    species_key: str
    species_name: str
    formula: str
    canonical_identity: str | None = None
    identity_status: str | None = None
    process_type: str
    channel: str
    mz_value: float | None = None
    absolute_or_relative: str
    estimated_flag: bool
    energy_min_eV: float | None = None
    energy_max_eV: float | None = None
    uncertainty_class: str | None = None
    reference: str
    license: str | None = None
    point_count: int = 0
    source_uri: str | None = None


class QuantFromSignalsRequest(BaseModel):
    """Request to quantify raw signal CSV columns with PICS cross sections.

    ``internal_standard`` applies
    ``X_i = X_ref * (S_i / (sigma_i k_i)) / (S_ref / (sigma_ref k_ref))``
    exactly once; no additional sum normalisation is layered on top.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: str
    case_id: str
    signal_csv_path: str
    x_column: str
    x_name: Literal["T_K", "time_s", "z_m"] = "T_K"
    photon_energy_eV: float | None = Field(default=None, ge=0)
    energy_column: str | None = None
    reference_species_key: str | None = None
    reference_mole_fraction: float | None = Field(default=None, gt=0)
    normalization_mode: Literal["relative_sum", "internal_standard", "none"] = "relative_sum"
    selections: list[PicsCurveSelection] = Field(min_length=1)
    normalize: bool = True

    @model_validator(mode="after")
    def _check_energy_and_normalization(self) -> "QuantFromSignalsRequest":
        if self.photon_energy_eV is None and self.energy_column is None:
            raise ValueError("provide photon_energy_eV or energy_column")
        if self.normalization_mode == "internal_standard":
            if not self.reference_species_key:
                raise ValueError("internal_standard requires reference_species_key")
            if self.reference_mole_fraction is None:
                raise ValueError("internal_standard requires reference_mole_fraction")
            if self.reference_species_key not in {s.species_key for s in self.selections}:
                raise ValueError(
                    f"reference_species_key {self.reference_species_key!r} is not among the selections"
                )
        return self


class ExperimentCsvImportSpec(BaseModel):
    """Import an already-quantified experiment CSV as exp_quant.parquet."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    csv_path: str
    x_column: str
    x_name: Literal["T_K", "time_s", "z_m"] = "T_K"
    quantity: Literal["mole_fraction", "relative_ion_signal"] = "mole_fraction"
    species_columns: dict[str, str] = Field(min_length=1, description="species_id -> CSV column")
    pics_curve_ids: dict[str, str] = Field(default_factory=dict)
    source_id: str | None = None
    provenance_note: str | None = None
    synthetic_demo: bool | None = Field(
        default=None, description="Override synthetic-data detection (None: detect from CSV header)"
    )


class SignalProcessRequest(BaseModel):
    """Minimal raw-signal processing request (calibration / deconvolution skeleton)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    csv_path: str
    x_column: str
    y_columns: list[str] = Field(min_length=1)
    reference_peaks: list[float] = Field(default_factory=list)
    tolerance_eV: float = 0.1


class LumpedGroupSpec(BaseModel):
    """N-to-1 isomer lumping rule for comparison."""

    model_config = ConfigDict(extra="forbid")

    group_label: str
    sim_species_id: str
    exp_species_ids: list[str] = Field(min_length=1)


class CompareRequest(BaseModel):
    """Experiment-vs-simulation comparison request."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    sim_ref: ArtifactRef
    exp_ref: ArtifactRef
    species_ids: list[str] | None = None
    lumped_groups: list[LumpedGroupSpec] = Field(default_factory=list)


class CompareResult(BaseModel):
    """Comparison summary and artifact references."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    metrics: dict[str, Any]
    pics_provenance: list[PicsCurveSummary]
    warnings: list[str] = Field(default_factory=list)
    plot_ref: ArtifactRef | None = None
    metrics_ref: ArtifactRef | None = None
    report_ref: ArtifactRef | None = None
    aligned_ref: ArtifactRef | None = None


# ---------------------------------------------------------------------------
# Agent / MCP request models.  Their ``model_json_schema()`` is exported by
# ``app.interface.mcp_stub.tool_manifest()``; handler parameter names mirror
# the fields exactly.
# ---------------------------------------------------------------------------


class PicsSearchRequest(BaseModel):
    """Parameters of the ``pics_search`` Agent tool."""

    model_config = ConfigDict(extra="forbid")

    mz: float = Field(description="Nominal m/z")
    energy_eV: float | None = Field(default=None, description="Photon energy [eV]")
    tol_mz: float = Field(default=0.1, ge=0, description="m/z half-window")
    allow_estimated: bool = Field(default=False, description="Include estimated_flag=1 curves")
    include_non_quant: bool = Field(default=False, description="Bypass the quantitative safety view")


class DesignSelectRequest(BaseModel):
    """Parameters of the ``design_select`` Agent tool."""

    model_config = ConfigDict(extra="forbid")

    case_yaml: str = Field(description="Full case YAML text")
    top_k: int = Field(default=5, ge=1, le=50, description="Number of candidates")
    max_species: int | None = Field(default=1500, ge=1)
    allow_lumped: bool = True
    allow_unknown_metadata: bool = True


class DesignSimRequest(BaseModel):
    """Parameters of the ``design_sim`` Agent tool."""

    model_config = ConfigDict(extra="forbid")

    case_yaml: str = Field(description="Full case YAML text")
    mech_ids: list[str] | None = Field(default=None, description="Explicit mechanism ids; else select top_k")
    top_k: int = Field(default=1, ge=1, le=50)
    run_id: str | None = None
    wait: bool = Field(default=True, description="Block until all simulations finish")


# Resolve forward references.
ExpCaseSpec.model_rebuild()