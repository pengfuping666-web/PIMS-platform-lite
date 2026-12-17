from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import AppSettings
from app.data.mech_store import MechStore
from app.schemas import (
    ExpCaseSpec,
    ReactantSpec,
    ReactorSpec,
    SelectionPrefs,
    TargetSpeciesSpec,
)
from app.services import ServiceContainer
from app.tools.mech_selector import select_mechanisms
from scripts.ingest_mech import reindex_hub

ROOT = Path(__file__).resolve().parents[1]
HUB = ROOT / "mech_hub"
ANCHOR = ROOT / "scripts" / "species_canonical_anchor.json"

CH4 = "VNWKTOKETHGBQD-UHFFFAOYSA-N"
C4H8 = "VXNZUUAINFGPBY-UHFFFAOYSA-N"
BUTANE = "IJDNQMDRQITEOD-UHFFFAOYSA-N"
O2 = "MYMOFIZGZYHOMD-UHFFFAOYSA-N"
N2 = "IJGRMHOSHXDMSA-UHFFFAOYSA-N"
AR = "XKRFYHLGVUSROY-UHFFFAOYSA-N"


def _write_mechanism(
    hub: Path,
    mech_id: str,
    *,
    status: str,
    meta: dict,
    c2i: dict[str, list[str]],
    curated: bool = False,
) -> dict:
    directory = hub / "mechanisms" / mech_id
    directory.mkdir(parents=True)
    yaml_path = directory / "mech.yaml"
    yaml_path.write_text("species:\n- name: CH4\n- name: O2\n- name: N2\n", encoding="utf-8")
    (directory / "species_map.json").write_text(
        json.dumps(
            {
                "canonical_to_internal": c2i,
                "internal_to_canonical": {name: cid for cid, names in c2i.items() for name in names},
                "coverage": {},
                "unmapped_count": 0,
                "unmapped_sample": [],
            }
        ),
        encoding="utf-8",
    )
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return {
        "mech_id": mech_id,
        "display_name": mech_id,
        "path": f"mechanisms/{mech_id}",
        "meta": f"mechanisms/{mech_id}/meta.json",
        "species_map": f"mechanisms/{mech_id}/species_map.json",
        "mech_yaml": f"mechanisms/{mech_id}/mech.yaml" if status == "ok" else None,
        "source": "test",
        "category": "test",
        "year": 2026,
        "n_species": 3,
        "n_reactions_cantera": 1,
        "elements": ["C", "H", "O", "N"],
        "fuels": ["methane"],
        "precompiled": status == "ok",
        "build_status": status,
        "has_transport": False,
        "has_thermo": True,
        "curated": curated,
    }


@pytest.fixture()
def small_hub(tmp_path: Path) -> Path:
    hub = tmp_path / "hub"
    hub.mkdir()
    entries = [
        _write_mechanism(
            hub,
            "ready_full",
            status="ok",
            meta={
                "build": {"status": "ok", "tool": "source-yaml"},
                "regime": "oxidation",
                "T_range_K": [800.0, 1200.0],
                "P_range_atm": [0.5, 2.0],
                "counts": {"n_species": 3},
            },
            c2i={CH4: ["CH4"], C4H8: ["C4H8"]},
            curated=True,
        ),
        _write_mechanism(
            hub,
            "ready_null",
            status="ok",
            meta={"build": {"status": "ok", "tool": "source-yaml"}},
            c2i={CH4: ["CH4"], C4H8: ["C4H8"]},
        ),
        _write_mechanism(
            hub,
            "ready_lumped",
            status="ok",
            meta={"build": {"status": "ok", "tool": "source-yaml"}},
            c2i={CH4: ["CH4"], C4H8: ["C4H8-1", "C4H8-2"]},
        ),
        _write_mechanism(
            hub,
            "failed_one",
            status="failed",
            meta={
                "build": {
                    "status": "failed",
                    "tool": "ck2yaml",
                    "error": "RuntimeError: 1.5270+104 syntax error",
                }
            },
            c2i={},
        ),
    ]
    (hub / "registry.json").write_text(
        json.dumps({"schema_version": "1.0", "mechanisms": entries}, indent=2),
        encoding="utf-8",
    )
    return hub


def _selector_case(**overrides) -> ExpCaseSpec:
    payload = {
        "case_id": "selector_case",
        "regime": "oxidation",
        "reactants": [
            ReactantSpec(name="methane", raw_mech_name="CH4", mole_fraction=0.1, role="fuel"),
            ReactantSpec(name="oxygen", raw_mech_name="O2", mole_fraction=0.2, role="oxidizer"),
            ReactantSpec(name="nitrogen", raw_mech_name="N2", mole_fraction=0.7, role="bath_gas"),
        ],
        "targets": [
            TargetSpeciesSpec(name="CH4", inchikey=CH4),
            TargetSpeciesSpec(name="C4H8", inchikey=C4H8),
        ],
        "reactor": ReactorSpec(type="PFR_0D_approx", residence_time_s=1.0),
        "temperature_K": [1000.0],
        "pressure_atm": 1.0,
    }
    payload.update(overrides)
    return ExpCaseSpec(**payload)


def test_reindex_hub_preserves_counts_and_records_errors(small_hub: Path):
    result = reindex_hub(small_hub, ANCHOR)
    assert result["stats"]["n_mechanisms"] == 4
    assert result["stats"]["ready"] == 3
    assert result["stats"]["failed"] == 1
    assert (small_hub / "registry.source.json").exists()
    payload = json.loads((small_hub / "registry.json").read_text())
    assert payload["schema_version"] == "2.0"
    by_id = {m["mech_id"]: m for m in payload["mechanisms"]}
    assert by_id["ready_full"]["status"] == "ready"
    assert by_id["ready_full"]["T_range_K"] == [800.0, 1200.0]
    assert by_id["ready_null"]["T_range_K"] is None
    assert by_id["failed_one"]["status"] == "failed"
    assert by_id["failed_one"]["error_stage"] == "ck2yaml"
    assert "1.5270+104" in by_id["failed_one"]["error_message"]
    assert by_id["ready_lumped"]["mapped_core_species"][C4H8] == ["C4H8-1", "C4H8-2"]


def test_selector_skips_failed_warns_null_and_marks_lumped(small_hub: Path):
    reindex_hub(small_hub, ANCHOR)
    store = MechStore(small_hub)
    case = _selector_case()
    candidates = select_mechanisms(
        store, case, SelectionPrefs(top_k=5), anchor_path=ANCHOR
    )
    ids = {c.mech_id for c in candidates}
    assert "failed_one" not in ids
    assert {"ready_full", "ready_null", "ready_lumped"}.issubset(ids)
    by_id = {c.mech_id: c for c in candidates}
    assert by_id["ready_full"].registry.curated is True
    assert any("T_range_K metadata is null" in w for w in by_id["ready_null"].warnings)
    assert by_id["ready_lumped"].lumped_targets
    # CH4 exact (1.0) + C4H8 lumped group (0.7) -> weighted 0.85.
    assert by_id["ready_full"].coverage == pytest.approx(0.85)
    assert by_id["ready_full"].fuel_score == pytest.approx(1.0)
    assert candidates[0].mech_id == "ready_full"


def test_missing_reactant_is_hard_filtered(small_hub: Path):
    reindex_hub(small_hub, ANCHOR)
    store = MechStore(small_hub)
    case = _selector_case(
        reactants=[
            ReactantSpec(name="methane", raw_mech_name="CH4", mole_fraction=0.1, role="fuel"),
            ReactantSpec(name="ammonia", raw_mech_name="NH3", mole_fraction=0.2, role="oxidizer"),
            ReactantSpec(name="nitrogen", raw_mech_name="N2", mole_fraction=0.7, role="bath_gas"),
        ]
    )
    assert select_mechanisms(store, case, SelectionPrefs(top_k=5), anchor_path=ANCHOR) == []


def test_allow_lumped_and_allow_unknown_metadata_switches(small_hub: Path):
    reindex_hub(small_hub, ANCHOR)
    store = MechStore(small_hub)
    case = _selector_case()

    strict_lumped = select_mechanisms(
        store,
        case,
        SelectionPrefs(top_k=5, allow_lumped=False),
        anchor_path=ANCHOR,
    )
    by_id = {c.mech_id: c for c in strict_lumped}
    # C4H8 carries no partial credit -> only the exact CH4 target counts.
    assert by_id["ready_full"].coverage == pytest.approx(0.5)
    assert by_id["ready_lumped"].coverage == pytest.approx(0.5)

    strict_meta = select_mechanisms(
        store,
        case,
        SelectionPrefs(top_k=5, allow_unknown_metadata=False),
        anchor_path=ANCHOR,
    )
    assert {c.mech_id for c in strict_meta} == {"ready_full"}

    tiny = select_mechanisms(
        store,
        case,
        SelectionPrefs(top_k=5, max_species=2),
        anchor_path=ANCHOR,
    )
    assert tiny == []


def test_fuel_alias_n_butane_matches_butane_on_real_hub():
    store = MechStore(HUB)
    case = ExpCaseSpec(
        case_id="butane_fuel_alias",
        reactants=[
            ReactantSpec(name="n-butane", inchikey=BUTANE, raw_mech_name="C4H10", mole_fraction=0.005, role="fuel"),
            ReactantSpec(name="oxygen", inchikey=O2, raw_mech_name="O2", mole_fraction=0.0975, role="oxidizer"),
            ReactantSpec(name="argon", inchikey=AR, raw_mech_name="AR", mole_fraction=0.8975, role="bath_gas"),
        ],
        targets=[
            TargetSpeciesSpec(name="C4H10", inchikey=BUTANE),
            TargetSpeciesSpec(name="C4H8", inchikey=C4H8),
        ],
        reactor=ReactorSpec(type="PFR_0D_approx", residence_time_s=0.1),
        temperature_K=[900.0],
    )
    candidates = select_mechanisms(
        store, case, SelectionPrefs(top_k=50), anchor_path=ANCHOR
    )
    by_id = {c.mech_id: c for c in candidates}
    assert "galway_butane_2010" in by_id, sorted(by_id)
    assert by_id["galway_butane_2010"].fuel_score == pytest.approx(1.0)


def test_unmapped_radical_screens_and_simulates_on_real_hub(tmp_path: Path):
    """C4H71-1 exists in the Galway YAML but is not in species_map/anchor."""

    store = MechStore(HUB)
    case = ExpCaseSpec(
        case_id="radical_fallback",
        reactants=[
            ReactantSpec(raw_mech_name="C4H71-1", mole_fraction=0.001, role="fuel"),
            ReactantSpec(name="oxygen", inchikey=O2, raw_mech_name="O2", mole_fraction=0.03, role="oxidizer"),
            ReactantSpec(name="argon", inchikey=AR, raw_mech_name="AR", mole_fraction=0.969, role="bath_gas"),
        ],
        targets=[
            TargetSpeciesSpec(name="CH4", inchikey=CH4),
            TargetSpeciesSpec(name="C4H8", inchikey=C4H8),
        ],
        reactor=ReactorSpec(type="PFR_0D_approx", residence_time_s=0.05, isothermal=True),
        temperature_K=[900.0],
    )
    candidates = select_mechanisms(
        store,
        case,
        SelectionPrefs(top_k=5, max_species=400),
        anchor_path=ANCHOR,
    )
    ids = {c.mech_id for c in candidates}
    assert "galway_butane_2010" in ids, sorted(ids)

    settings = AppSettings(
        mech_hub_dir=HUB,
        pics_db_path=ROOT / "local_db" / "pics.sqlite",
        workspace_dir=tmp_path / "workspace",
        species_anchor_path=ANCHOR,
        app_host="127.0.0.1",
        app_port=0,
        max_workers=1,
    )
    with ServiceContainer.build(settings) as svc:
        run_id, ref = svc.design.run_simulation(
            case, ["galway_butane_2010"], run_id="radical_fallback", timeout=600
        )
        frame = svc.design.load_sim_frame(ref)
    assert run_id == "radical_fallback"
    assert not frame.empty
    assert set(frame["source_id"]) == {"galway_butane_2010"}
    assert frame["mole_fraction"].notna().any()