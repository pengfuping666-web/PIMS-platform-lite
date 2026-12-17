from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.algorithms.curve_compare import (
    aggregate_lumped_experiment,
    align_curves,
    compute_metrics,
    normalize_aligned,
)
from app.algorithms.quantification import interpolate_pics_sigma, invert_mole_fractions
from app.algorithms.spectral import calibrate_spectrum, correct_4d_signal, deconvolve_peaks


def test_interpolation_exact_nodes_zero_nan_and_no_extrapolation():
    energy = np.array([1.0, 2.0, 3.0])
    sigma = np.array([0.0, 2.0, np.nan])
    targets = np.array([0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0])
    out = interpolate_pics_sigma(energy, sigma, targets)
    assert np.isnan(out[0])
    assert out[1] == 0.0          # exact node keeps 0.0
    assert out[2] == 1.0
    assert out[3] == 2.0
    assert np.isnan(out[4])       # right neighbour NaN
    assert np.isnan(out[5])       # exact node stays NaN
    assert np.isnan(out[6])       # no extrapolation


def test_interpolation_rejects_non_increasing_grid():
    with pytest.raises(ValueError):
        interpolate_pics_sigma(np.array([1.0, 1.0]), np.array([1.0, 2.0]), np.array([1.0]))


def test_inversion_relative_sum_and_nan_propagation():
    out = invert_mole_fractions(
        {"a": np.array([10.0, 20.0, 0.0]), "b": np.array([5.0, 5.0, 5.0])},
        {"a": np.array([5.0, np.nan, 0.0]), "b": np.array([2.5, 2.5, 2.5])},
        {"a": 1.0, "b": 1.0},
        normalization_mode="none",
    )
    assert out["a"][0] == 2.0
    assert np.isnan(out["a"][1])
    assert np.isnan(out["a"][2])
    assert out["b"][0] == 2.0

    norm = invert_mole_fractions(
        {"a": np.array([10.0]), "b": np.array([30.0])},
        {"a": np.array([1.0]), "b": np.array([1.0])},
        {"a": 1.0, "b": 1.0},
        normalize=True,
    )
    assert norm["a"][0] == pytest.approx(0.25)
    assert norm["b"][0] == pytest.approx(0.75)


def test_internal_standard_recovers_absolute_mole_fractions_without_renormalising():
    # c_i = S_i / (sigma_i k_i); choose X = [0.1, 0.5] (sum != 1 on purpose).
    sigma_a, sigma_b = 2.0, 4.0
    x_a, x_b = 0.1, 0.5
    signals = {
        "a": np.array([x_a * sigma_a, x_a * sigma_a]),
        "b": np.array([x_b * sigma_b, x_b * sigma_b]),
    }
    out = invert_mole_fractions(
        signals,
        {"a": np.array([sigma_a, sigma_a]), "b": np.array([sigma_b, sigma_b])},
        {"a": 1.0, "b": 1.0},
        normalization_mode="internal_standard",
        reference_key="b",
        reference_mole_fraction=x_b,
    )
    assert out["a"][0] == pytest.approx(x_a)
    assert out["b"][0] == pytest.approx(x_b)
    # A sum normalisation would have produced 0.1667/0.8333 here.
    assert out["a"][0] + out["b"][0] == pytest.approx(0.6)


def _exp_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "x_name": ["T_K"] * 4,
            "x_value": [900.0, 900.0, 1000.0, 1000.0],
            "species_id": ["pics:C4H8", "pics:C4H8-2", "pics:C4H8", "pics:C4H8-2"],
            "species_label": ["1-Butene", "cis-2-Butene", "1-Butene", "cis-2-Butene"],
            "mapping_type": ["experiment"] * 4,
            "mole_fraction": [0.01, 0.02, 0.03, np.nan],
            "source_id": ["exp_case"] * 4,
            "pics_curve_id": ["c1", "c2", "c1", "c2"],
        }
    )


def test_lumped_sum_keeps_nan_for_all_missing_and_keeps_child_curve_ids():
    out = aggregate_lumped_experiment(
        _exp_frame(),
        [
            {
                "group_label": "C4H8",
                "sim_species_id": "canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N",
                "exp_species_ids": ["pics:C4H8", "pics:C4H8-2"],
            }
        ],
    )
    assert len(out) == 2
    assert set(out["mapping_type"]) == {"lumped_sum"}
    at_900 = out.loc[out["x_value"] == 900.0, "mole_fraction"].iloc[0]
    at_1000 = out.loc[out["x_value"] == 1000.0, "mole_fraction"].iloc[0]
    assert at_900 == pytest.approx(0.03)
    assert at_1000 == pytest.approx(0.03)  # one component measured
    assert any("only 1/2" in w for w in out.attrs["warnings"])
    curve_ids = out["pics_curve_id"].iloc[0]
    assert curve_ids is not None and "c1" in curve_ids and "c2" in curve_ids

    # Both components missing -> NaN, never 0.0.
    frame = _exp_frame()
    frame.loc[frame["x_value"] == 1000.0, "mole_fraction"] = np.nan
    out_nan = aggregate_lumped_experiment(
        frame,
        [
            {
                "group_label": "C4H8",
                "sim_species_id": "canonical:VXNZUUAINFGPBY-UHFFFAOYSA-N",
                "exp_species_ids": ["pics:C4H8", "pics:C4H8-2"],
            }
        ],
    )
    value = out_nan.loc[out_nan["x_value"] == 1000.0, "mole_fraction"].iloc[0]
    assert np.isnan(value)


def test_align_interpolates_simulation_onto_experiment_grid():
    sim = pd.DataFrame(
        {
            "x_name": ["T_K"] * 3,
            "x_value": [900.0, 1000.0, 1100.0],
            "species_id": ["canonical:x"] * 3,
            "species_label": ["X"] * 3,
            "mapping_type": ["exact"] * 3,
            "mole_fraction": [0.01, 0.02, 0.03],
            "source_id": ["m"] * 3,
            "pics_curve_id": [None] * 3,
        }
    )
    exp = pd.DataFrame(
        {
            "x_name": ["T_K", "T_K"],
            "x_value": [900.0, 1100.0],
            "species_id": ["canonical:x"] * 2,
            "species_label": ["X"] * 2,
            "mapping_type": ["experiment"] * 2,
            "mole_fraction": [0.01, 0.03],
            "source_id": ["e"] * 2,
            "pics_curve_id": ["c1", "c1"],
        }
    )
    aligned = align_curves(sim, exp)
    # The experiment grid is authoritative: two points, not three.
    assert len(aligned) == 2
    assert aligned["x_value"].tolist() == [900.0, 1100.0]
    assert aligned["mole_fraction_sim"].tolist() == pytest.approx([0.01, 0.03])
    assert aligned["source_id"].unique().tolist() == ["m"]
    metrics = compute_metrics(aligned)
    assert metrics["n_species"] == 1
    assert metrics["ranking"] == ["m"]
    item = metrics["per_species"]["canonical:x"]
    assert item["log_rmse"] == pytest.approx(0.0, abs=1e-12)
    assert item["mae"] == pytest.approx(0.0, abs=1e-12)
    assert item["r2"] == pytest.approx(1.0)
    assert item["sim_mapping_type"] == "exact"
    assert item["exp_mapping_type"] == "experiment"


def test_align_is_grouped_by_source_and_does_not_extrapolate():
    sim = pd.DataFrame(
        {
            "x_name": ["T_K"] * 6,
            "x_value": [900.0, 1000.0, 1100.0] * 2,
            "species_id": ["s"] * 6,
            "species_label": ["S"] * 6,
            "mapping_type": ["exact"] * 6,
            "mole_fraction": [0.01, 0.02, 0.03, 0.011, 0.021, 0.031],
            "source_id": ["m1"] * 3 + ["m2"] * 3,
            "pics_curve_id": [None] * 6,
        }
    )
    exp = pd.DataFrame(
        {
            "x_name": ["T_K"] * 3,
            "x_value": [800.0, 1000.0, 1200.0],
            "species_id": ["s"] * 3,
            "species_label": ["S"] * 3,
            "mapping_type": ["experiment"] * 3,
            "mole_fraction": [0.005, 0.02, 0.04],
            "source_id": ["e"] * 3,
            "pics_curve_id": ["c1"] * 3,
        }
    )
    aligned = align_curves(sim, exp)
    assert len(aligned) == 6  # 2 mechanisms x 3 experiment points
    assert set(aligned["source_id"]) == {"m1", "m2"}
    outside = aligned[aligned["x_value"].isin([800.0, 1200.0])]
    assert outside["mole_fraction_sim"].isna().all()
    inside = aligned[aligned["x_value"] == 1000.0]
    assert inside["mole_fraction_sim"].tolist() == pytest.approx([0.02, 0.021])

    metrics = compute_metrics(aligned)
    assert set(metrics["per_mechanism"]) == {"m1", "m2"}
    assert metrics["ranking"][0] == "m1"
    assert metrics["per_mechanism"]["m1"]["overall"]["n_species"] == 1


def test_normalize_aligned_is_per_source_and_species():
    frame = pd.DataFrame(
        {
            "source_id": ["m1", "m1", "m2", "m2"],
            "x_name": ["T_K"] * 4,
            "x_value": [900.0, 1000.0] * 2,
            "species_id": ["canonical:x"] * 4,
            "species_label": ["X"] * 4,
            "mole_fraction_sim": [0.01, 0.02, 1.0, 4.0],
            "mole_fraction_exp": [10.0, 20.0, 1.0, 4.0],
            "pics_curve_id": [None] * 4,
            "sim_mapping_type": ["exact"] * 4,
            "exp_mapping_type": ["experiment"] * 4,
            "mapping_type": ["exact"] * 4,
        }
    )
    normalized = normalize_aligned(frame)
    assert normalized["mole_fraction_sim"].tolist() == pytest.approx([0.5, 1.0, 0.25, 1.0])
    assert normalized["mole_fraction_exp"].tolist() == pytest.approx([0.5, 1.0, 0.25, 1.0])
    metrics = compute_metrics(normalized)
    assert metrics["per_mechanism"]["m1"]["overall"]["log_rmse"] == pytest.approx(0.0)
    assert metrics["per_mechanism"]["m2"]["overall"]["log_rmse"] == pytest.approx(0.0)


def test_detection_floor_masks_non_detects():
    frame = pd.DataFrame(
        {
            "source_id": ["m"] * 3,
            "x_name": ["T_K"] * 3,
            "x_value": [900.0, 1000.0, 1100.0],
            "species_id": ["x"] * 3,
            "species_label": ["X"] * 3,
            "mole_fraction_sim": [1.0, 0.001, 0.5],
            "mole_fraction_exp": [1.0, 0.0005, 0.5],
            "pics_curve_id": [None] * 3,
            "sim_mapping_type": ["exact"] * 3,
            "exp_mapping_type": ["experiment"] * 3,
            "mapping_type": ["exact"] * 3,
        }
    )
    metrics = compute_metrics(frame, detection_floor=0.01)
    assert metrics["per_species"]["x"]["n_points"] == 2


def test_spectral_shapes():
    x = np.linspace(0, 10, 200)
    y = np.exp(-0.5 * ((x - 5.0) / 0.2) ** 2)
    out = deconvolve_peaks(x, y, centers=[5.0], widths=[0.2])
    assert out["amplitudes"].shape == (1,)
    assert out["reconstructed"].shape == y.shape
    shifted, meta = calibrate_spectrum(x, y, [5.1], tolerance_eV=0.2)
    assert shifted.shape == x.shape
    assert "shift_eV" in meta
    cube = np.ones((4, 3, 2))
    corrected = correct_4d_signal(cube)
    assert corrected.shape == cube.shape
    assert np.allclose(corrected, 0.0)