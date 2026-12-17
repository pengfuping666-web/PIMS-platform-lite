"""Pure PICS interpolation and signal inversion operators.

Rules enforced here:

* no extrapolation: outside ``[min(E), max(E)]`` -> ``NaN``
* an exact grid node is returned unchanged (``0.0`` stays ``0.0``,
  ``NaN`` stays ``NaN``)
* a bracket with a ``NaN`` endpoint propagates ``NaN``
* no file I/O, SQLite, Cantera or UI imports

The bracket lookup uses an explicit ``np.searchsorted`` so the boundary and
NaN semantics are visible and testable, rather than delegated to ``np.interp``.
"""

from __future__ import annotations

from typing import Mapping

import numpy as np


def interpolate_pics_sigma(
    energy_grid: np.ndarray,
    sigma_grid: np.ndarray,
    target_energies: np.ndarray,
) -> np.ndarray:
    """Linearly interpolate PICS cross sections without extrapolation.

    Parameters
    ----------
    energy_grid:
        1-D measured photon energies in eV.  Must be finite and strictly
        increasing after sorting.
    sigma_grid:
        1-D cross sections in Mb.  ``NaN`` marks missing values; ``0.0`` is a
        valid measured value.
    target_energies:
        Points at which to evaluate the cross section.

    Returns
    -------
    numpy.ndarray
        Same shape as ``target_energies``.
    """

    energy = np.asarray(energy_grid, dtype=float).ravel()
    sigma = np.asarray(sigma_grid, dtype=float).ravel()
    targets = np.asarray(target_energies, dtype=float)
    original_shape = targets.shape
    flat = targets.ravel()

    if energy.shape != sigma.shape:
        raise ValueError("energy_grid and sigma_grid must have the same length")
    if energy.size == 0:
        return np.full(original_shape, np.nan, dtype=float)

    order = np.argsort(energy, kind="mergesort")
    energy = energy[order]
    sigma = sigma[order]

    if not np.all(np.isfinite(energy)):
        raise ValueError("energy_grid contains non-finite values")
    if energy.size > 1 and np.any(np.diff(energy) <= 0):
        raise ValueError("energy_grid must be strictly increasing")

    out = np.full(flat.shape, np.nan, dtype=float)
    inside = np.isfinite(flat) & (flat >= energy[0]) & (flat <= energy[-1])
    if not np.any(inside):
        return out.reshape(original_shape)

    query = flat[inside]
    right = np.searchsorted(energy, query, side="left")
    exact = (right < energy.size) & (energy[np.minimum(right, energy.size - 1)] == query)
    exact_idx = np.nonzero(exact)[0]
    out_idx = np.nonzero(inside)[0]

    # Exact nodes: return the stored value unchanged (0.0 -> 0.0, NaN -> NaN).
    if exact_idx.size:
        out[out_idx[exact_idx]] = sigma[right[exact_idx]]

    # Interior points strictly between two nodes: linear bracket interpolation.
    interior = ~exact
    if np.any(interior):
        sel = np.nonzero(interior)[0]
        lo = right[sel] - 1
        hi = right[sel]
        e0 = energy[lo]
        e1 = energy[hi]
        s0 = sigma[lo]
        s1 = sigma[hi]
        frac = (query[sel] - e0) / (e1 - e0)
        values = s0 + (s1 - s0) * frac
        values = np.where(np.isfinite(s0) & np.isfinite(s1), values, np.nan)
        out[out_idx[sel]] = values

    return out.reshape(original_shape)


def _nan_invalid(values: np.ndarray, sigma: np.ndarray, k: float) -> np.ndarray:
    invalid = (~np.isfinite(sigma)) | (sigma <= 0) | (not np.isfinite(k)) | (k <= 0)
    return np.where(invalid, np.nan, values)


def invert_mole_fractions(
    signal_matrix: Mapping[str, np.ndarray],
    sigma_values: Mapping[str, np.ndarray],
    calibration_factors: Mapping[str, float],
    normalize: bool | None = None,
    *,
    normalization_mode: str | None = None,
    reference_key: str | None = None,
    reference_mole_fraction: float | None = None,
) -> dict[str, np.ndarray]:
    """Invert signals to concentrations or mole fractions.

    ``c_i ∝ S_i / (sigma_i k_i)``.  Whenever ``sigma_i`` is ``NaN`` or
    ``<= 0`` (or the calibration factor is non-positive), the corresponding
    output is ``NaN`` rather than zero.

    Normalisation modes
    -------------------
    ``none``
        Return ``S_i / (sigma_i k_i)``.
    ``relative_sum``
        Divide each species by the row sum of the inverted signals.
    ``internal_standard``
        ``X_i = X_ref * (S_i/(sigma_i k_i)) / (S_ref/(sigma_ref k_ref))``.
        The reference species itself is set to ``X_ref``.  No additional sum
        normalisation is applied (that would cancel the internal standard).

    ``normalize`` is a backward-compatible alias: ``True`` -> ``relative_sum``,
    ``False`` -> ``none``.
    """

    if normalization_mode is None:
        normalization_mode = "relative_sum" if normalize else "none"
    if normalization_mode not in ("none", "relative_sum", "internal_standard"):
        raise ValueError(f"unknown normalization_mode: {normalization_mode!r}")

    species = [s for s in signal_matrix if s in sigma_values]
    if not species:
        return {}
    arrays: dict[str, np.ndarray] = {}
    length: int | None = None
    for species_name in species:
        signal = np.asarray(signal_matrix[species_name], dtype=float).ravel()
        sigma = np.asarray(sigma_values[species_name], dtype=float).ravel()
        if signal.shape != sigma.shape:
            raise ValueError(f"signal/sigma length mismatch for {species_name}")
        if length is None:
            length = signal.size
        elif signal.size != length:
            raise ValueError("all signal arrays must have the same length")
        k = float(calibration_factors.get(species_name, 1.0))
        with np.errstate(divide="ignore", invalid="ignore"):
            concentration = signal / (sigma * k)
        arrays[species_name] = _nan_invalid(
            np.asarray(concentration, dtype=float), sigma, k
        )

    if normalization_mode == "none":
        return arrays

    if normalization_mode == "relative_sum":
        stack = np.vstack([arrays[s] for s in species])
        total = np.nansum(stack, axis=0)
        total[~np.isfinite(total) | (total <= 0)] = np.nan
        for species_name in species:
            arrays[species_name] = arrays[species_name] / total
        return arrays

    # internal_standard
    if reference_key is None or reference_key not in arrays:
        raise ValueError(f"internal_standard reference {reference_key!r} is not among the signals")
    if reference_mole_fraction is None or not np.isfinite(reference_mole_fraction) or reference_mole_fraction <= 0:
        raise ValueError("internal_standard requires a positive reference_mole_fraction")
    reference = arrays[reference_key]
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.vstack([arrays[s] for s in species]) / reference
    valid_ref = np.isfinite(reference) & (reference > 0)
    ratio = np.where(valid_ref[None, :], ratio, np.nan)
    for index, species_name in enumerate(species):
        arrays[species_name] = ratio[index] * float(reference_mole_fraction)
    arrays[reference_key] = np.where(valid_ref, float(reference_mole_fraction), np.nan)
    return arrays