"""Canonical species dictionary and per-mechanism name translation.

Canonical IDs are InChIKeys where a unique structure exists.  Combustion
mechanisms contain species that have no unique InChI (excited states such as
CH2(S), and lumped groups such as C4H8), so those use ``name:<KEY>`` and are
flagged ``is_group`` or ``note``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")

# Compact seed dictionary.  Extend this list; the builder regenerates
# species_canonical.json and every species_map.json.
CANON = [
    # key, name, smiles, formula, aliases, patterns, is_group, note
    ("h2", "H2", "[H][H]", "H2", ["H2", "HYDROGEN"], [], False, ""),
    ("o2", "O2", "O=O", "O2", ["O2", "OXYGEN"], [], False, ""),
    ("n2", "N2", "N#N", "N2", ["N2", "NITROGEN"], [], False, ""),
    ("ar", "Ar", "[Ar]", "Ar", ["AR", "ARGON"], [], False, ""),
    ("he", "He", "[He]", "He", ["HE", "HELIUM"], [], False, ""),
    ("h2o", "H2O", "O", "H2O", ["H2O", "WATER"], [], False, ""),
    ("h", "H", "[H]", "H", ["H"], [], False, ""),
    ("o", "O", "[O]", "O", ["O"], [], False, ""),
    ("oh", "OH", "[OH]", "HO", ["OH", "HYDROXYL"], [], False, ""),
    ("ho2", "HO2", "O[O]", "HO2", ["HO2", "HYDROPEROXYL"], [], False, ""),
    ("h2o2", "H2O2", "OO", "H2O2", ["H2O2", "HYDROGENPEROXIDE"], [], False, ""),
    ("co", "CO", "[C-]#[O+]", "CO", ["CO", "CARBONMONOXIDE"], [], False, ""),
    ("co2", "CO2", "O=C=O", "CO2", ["CO2", "CARBONDIOXIDE"], [], False, ""),
    ("ch4", "CH4", "C", "CH4", ["CH4", "METHANE"], [], False, ""),
    ("ch3", "CH3", "[CH3]", "CH3", ["CH3", "METHYL"], [], False, ""),
    ("ch2", "CH2", "[CH2]", "CH2", ["CH2", "METHYLENE"], [], False, ""),
    ("ch2s", "CH2(S)", None, "CH2", ["CH2(S)", "CH2S", "CH2-S"], [], False, "excited singlet state"),
    ("ch", "CH", "[CH]", "CH", ["CH", "CHX"], [], False, ""),
    ("c", "C", "[C]", "C", ["C", "CX"], [], False, ""),
    ("c2h2", "C2H2", "C#C", "C2H2", ["C2H2", "ACETYLENE", "ETHYNE"], [], False, ""),
    ("c2h4", "C2H4", "C=C", "C2H4", ["C2H4", "ETHYLENE", "ETHENE"], [], False, ""),
    ("c2h6", "C2H6", "CC", "C2H6", ["C2H6", "ETHANE"], [], False, ""),
    ("c2h3", "C2H3", "C=[CH]", "C2H3", ["C2H3", "VINYL"], [], False, ""),
    ("c2h5", "C2H5", "[CH2]C", "C2H5", ["C2H5", "ETHYL"], [], False, ""),
    ("c2h5o2", "C2H5O2", "[CH2]COO", "C2H5O2", ["C2H5O2"], [], False, ""),
    ("c3h8", "C3H8", "CCC", "C3H8", ["C3H8", "PROPANE"], [], False, ""),
    ("c3h6", "C3H6", "C=CC", "C3H6", ["C3H6", "PROPENE", "PROPYLENE"], [], False, ""),
    ("c3h4", "C3H4", "C#CC", "C3H4", ["C3H4", "C3H4-P", "C3H4-A", "PROPYNE", "ALLENE"], [], True, "propyne/allene group"),
    ("c3h5", "C3H5", "[CH2]C=C", "C3H5", ["C3H5", "C3H5-A", "C3H5-S", "C3H5-T", "ALLYL"], [r"^C3H5"], True, "allyl isomers"),
    ("c3h7", "C3H7", "[CH2]CC", "C3H7", ["C3H7", "NC3H7", "IC3H7"], [], True, "n-/i-propyl"),
    ("c4h10", "n-butane", "CCCC", "C4H10", ["C4H10", "NC4H10", "N-C4H10", "C4H10-1", "BUTANE", "NBUTANE", "N-BUTANE"], [], False, ""),
    ("ic4h10", "i-butane", "CC(C)C", "C4H10", ["IC4H10", "I-C4H10", "C4H10-2", "ISOBUTANE"], [], False, ""),
    ("c4h8", "C4H8", "C=CCC", "C4H8", ["C4H8", "C4H8-1", "C4H8-2", "C4H8-3", "IC4H8", "1-C4H8", "2-C4H8", "ISOBUTENE", "BUTENE"], [r"^C4H8"], True, "butene isomers"),
    ("c4h6", "C4H6", "C=CC=C", "C4H6", ["C4H6", "C4H6-1", "C4H6-2", "C4H6-3", "BUTADIENE"], [r"^C4H6"], True, "butadiene/butyne group"),
    ("c4h9", "C4H9", "[CH2]CCC", "C4H9", ["C4H9", "C4H9-1", "C4H9-2", "IC4H9", "SC4H9", "TC4H9"], [r"^C4H9(?!O)"], True, "butyl radicals"),
    ("c4h7", "C4H7", "[CH2]C=CC", "C4H7", ["C4H7"], [r"^C4H7"], True, "butenyl radicals"),
    ("c4h9o2", "C4H9O2", "[CH2]CCCOO", "C4H9O2", ["C4H9O2"], [r"^C4H9O2"], True, "butylperoxy"),
    ("c4h9ooh", "C4H9OOH", "CCCCOO", "C4H10O2", ["C4H9OOH"], [r"^C4H9OOH"], True, "butyl hydroperoxide"),
    ("c4h8ooh", "C4H8OOH", "[CH]CCCOO", "C4H9O2", ["C4H8OOH"], [r"^C4H8OOH"], True, "butylperoxy radical isomer"),
    ("c4h8o", "C4H8O", "C=CCCO", "C4H8O", ["C4H8O"], [r"^C4H8O"], True, "butanal/butanone/butenol group"),
    ("c4h9o", "C4H9O", "[CH]CCCO", "C4H9O", ["C4H9O"], [r"^C4H9O(?!O)"], True, "butoxy radicals"),
    ("hcho", "HCHO", "C=O", "CH2O", ["HCHO", "CH2O", "FORMALDEHYDE"], [], False, ""),
    ("hco", "HCO", "[CH]=O", "CHO", ["HCO", "FORMLY"], [], False, ""),
    ("ch3oh", "CH3OH", "CO", "CH4O", ["CH3OH", "METHANOL"], [], False, ""),
    ("ch3o", "CH3O", "C[O]", "CH3O", ["CH3O", "METHOXY"], [], False, ""),
    ("ch3o2", "CH3O2", "CO[O]", "CH3O2", ["CH3O2"], [], False, ""),
    ("c2h5oh", "C2H5OH", "CCO", "C2H6O", ["C2H5OH", "ETHANOL"], [], False, ""),
    ("ch3cho", "CH3CHO", "CC=O", "C2H4O", ["CH3CHO", "ACETALDEHYDE", "C2H3OH", "C2H3OH/CH3CHO"], [], False, ""),
    ("c3h6o", "C3H6O", None, "C3H6O", ["C3H6O", "C2H5CHO/CH3COCH3"], [r"^C3H6O"], True, "propanal/acetone group"),
    ("ch3coch3", "CH3COCH3", "CC(=O)C", "C3H6O", ["CH3COCH3", "ACETONE"], [], False, ""),
    ("c2h5cho", "C2H5CHO", "CCC=O", "C3H6O", ["C2H5CHO", "PROPANAL"], [], False, ""),
    ("hcooh", "HCOOH", "O=CO", "CH2O2", ["HCOOH", "FORMICACID"], [], False, ""),
    ("ch3cooh", "CH3COOH", "CC(=O)O", "C2H4O2", ["CH3COOH", "ACETICACID"], [], False, ""),
    ("ch3och3", "CH3OCH3", "COC", "C2H6O", ["CH3OCH3", "DME", "DIMETHYLETHER"], [], False, ""),
    ("c6h6", "C6H6", "c1ccccc1", "C6H6", ["C6H6", "BENZENE", "A1"], [], False, ""),
    ("c6h5", "C6H5", "[c]1ccccc1", "C6H5", ["C6H5", "PHENYL", "A1-"], [], False, ""),
    ("c7h8", "C7H8", "Cc1ccccc1", "C7H8", ["C7H8", "TOLUENE"], [], False, ""),
    ("c7h7", "C7H7", "[CH2]c1ccccc1", "C7H7", ["C7H7", "BENZYL"], [], False, ""),
    ("c5h12", "C5H12", "CCCCC", "C5H12", ["C5H12", "NC5H12", "PENTANE"], [], False, ""),
    ("c6h14", "C6H14", "CCCCCC", "C6H14", ["C6H14", "NC6H14", "HEXANE"], [], False, ""),
    ("c7h16", "C7H16", "CCCCCCC", "C7H16", ["C7H16", "NC7H16", "HEPTANE"], [], False, ""),
    ("c8h18", "C8H18", "CCCCCCCC", "C8H18", ["C8H18", "NC8H18", "OCTANE"], [], False, ""),
    ("ic8h18", "i-octane", "CC(C)(C)CC(C)(C)C", "C8H18", ["IC8H18", "I-C8H18", "ISO-OCTANE", "ISOOC8H18"], [], False, ""),
    ("c10h22", "C10H22", "CCCCCCCCCC", "C10H22", ["C10H22", "NC10H22", "DECANE"], [], False, ""),
    ("c12h26", "C12H26", "CCCCCCCCCCCC", "C12H26", ["C12H26", "NC12H26", "DODECANE"], [], False, ""),
    ("chx", "cyclohexane", "C1CCCCC1", "C6H12", ["C6H12", "CYCLOHEXANE", "CHX"], [], False, ""),
    ("mch", "methylcyclohexane", "CC1CCCCC1", "C7H14", ["C7H14", "METHYLCYCLOHEXANE", "MCH"], [], False, ""),
    ("nh3", "NH3", "N", "NH3", ["NH3", "AMMONIA"], [], False, ""),
    ("no", "NO", "N=O", "NO", ["NO", "NITRICOXIDE"], [], False, ""),
    ("no2", "NO2", "O=N[O]", "NO2", ["NO2", "NITROGENDIOXIDE"], [], False, ""),
    ("n2o", "N2O", "N#[N+][O-]", "N2O", ["N2O", "NITROUSOXIDE"], [], False, ""),
    ("hcn", "HCN", "C#N", "HCN", ["HCN", "HYDROGENCYANIDE"], [], False, ""),
    ("hnco", "HNCO", "N=C=O", "HNCO", ["HNCO", "ISOCYANICACID"], [], False, ""),
    ("meb", "methyl butanoate", "CCCC(=O)OC", "C5H10O2", ["C5H10O2", "MB", "METHYLBUTANOATE"], [], False, ""),
    ("md", "methyl decanoate", "CCCCCCCCCC(=O)OC", "C11H22O2", ["C11H22O2", "MD", "METHYLDECANOATE"], [], False, ""),
    ("tnt", "TNT", "Cc1c([N+](=O)[O-])cc([N+](=O)[O-])cc1[N+](=O)[O-]", "C7H5N3O6", ["C7H5N3O6", "TNT"], [], False, ""),
]


def _key(smiles: str | None) -> str | None:
    if not smiles:
        return None
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    try:
        return Chem.MolToInchiKey(mol)
    except Exception:
        return None


def build_canonical() -> dict:
    out = {"schema_version": "1.0",
           "description": "Canonical species IDs (InChIKey, or name:<KEY> for groups/excited states)",
           "species": {}}
    for key, name, smiles, formula, aliases, patterns, is_group, note in CANON:
        cid = _key(smiles) or f"name:{key.upper()}"
        out["species"][key] = {
            "canonical_id": cid,
            "name": name,
            "smiles": smiles,
            "formula": formula,
            "aliases": aliases,
            "patterns": patterns,
            "is_group": is_group,
            "note": note or None,
        }
    return out


def load_canonical(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def map_species(species: list[str], canon: dict) -> dict:
    alias = {}
    patterns = []
    for key, e in canon["species"].items():
        for a in e["aliases"]:
            alias[a.upper()] = e["canonical_id"]
        for p in e.get("patterns", []):
            patterns.append((re.compile(p, re.IGNORECASE), e["canonical_id"]))

    c2i: dict[str, list[str]] = {}
    i2c: dict[str, str] = {}
    unmapped = []
    for s in species:
        u = s.upper()
        cid = alias.get(u)
        if cid is None:
            for pat, pid in patterns:
                if pat.fullmatch(s):
                    cid = pid
                    break
        if cid is None:
            unmapped.append(s)
            continue
        c2i.setdefault(cid, []).append(s)
        i2c[s] = cid
    return {
        "canonical_to_internal": c2i,
        "internal_to_canonical": i2c,
        "coverage": {
            "mapped_internal": len(i2c),
            "total_internal": len(species),
            "mapped_canonical": len(c2i),
            "total_canonical": len(canon["species"]),
        },
        "unmapped_count": len(unmapped),
        "unmapped_sample": unmapped[:50],
    }