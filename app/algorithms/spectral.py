"""Minimal, testable spectral operators.

The 4-D signal is treated as ``(energy, time, mass)``.  These are deliberately
small reference implementations, not a full spectral fitting package.
"""

from __future__ import annotations

from typing import Sequence

import numpy as np


def calibrate_spectrum(
    energy_eV: np.ndarray,
    signal: np.ndarray,
    reference_peaks_eV: Sequence[float],
    tolerance_eV: float = 0.1,
) -> tuple[np.ndarray, dict[str, float]]:
    """Shift an energy axis so reference peaks align with observed peaks."""

    energy = np.asarray(energy_eV, dtype=float).ravel()
    values = np.asarray(signal, dtype=float).ravel()
    if energy.shape != values.shape:
        raise ValueError("energy and signal must have the same length")
    refs = [float(x) for x in reference_peaks_eV]
    if not refs or energy.size == 0:
        return energy.copy(), {"shift_eV": 0.0, "matched_peaks": 0.0}

    shifts: list[float] = []
    for ref in refs:
        idx = int(np.argmin(np.abs(energy - ref)))
        if abs(energy[idx] - ref) <= max(tolerance_eV, 0.0) + 1e-15:
            shifts.append(ref - energy[idx])
    shift = float(np.median(shifts)) if shifts else 0.0
    return energy + shift, {"shift_eV": shift, "matched_peaks": float(len(shifts))}


def deconvolve_peaks(
    x: np.ndarray,
    y: np.ndarray,
    centers: Sequence[float],
    widths: Sequence[float] | None = None,
) -> dict[str, np.ndarray]:
    """Least-squares Gaussian basis decomposition with fixed centers/widths."""

    x_arr = np.asarray(x, dtype=float).ravel()
    y_arr = np.asarray(y, dtype=float).ravel()
    if x_arr.shape != y_arr.shape:
        raise ValueError("x and y must have the same length")
    centers_arr = np.asarray([float(c) for c in centers], dtype=float)
    if centers_arr.size == 0:
        return {
            "amplitudes": np.array([], dtype=float),
            "reconstructed": np.zeros_like(y_arr),
            "residual": y_arr.copy(),
        }
    if widths is None:
        widths_arr = np.full(centers_arr.shape, 0.05, dtype=float)
    else:
        widths_arr = np.asarray([float(w) for w in widths], dtype=float)
        if widths_arr.shape != centers_arr.shape:
            raise ValueError("widths and centers must have the same length")
        if np.any(widths_arr <= 0):
            raise ValueError("widths must be positive")

    basis = np.exp(-0.5 * ((x_arr[:, None] - centers_arr[None, :]) / widths_arr[None, :]) ** 2)
    amplitudes, *_ = np.linalg.lstsq(basis, y_arr, rcond=None)
    reconstructed = basis @ amplitudes
    return {
        "amplitudes": amplitudes,
        "reconstructed": reconstructed,
        "residual": y_arr - reconstructed,
    }


def correct_4d_signal(
    signal_4d: np.ndarray,
    *,
    baseline_percentile: float = 5.0,
) -> np.ndarray:
    """Subtract a per-(time, mass) baseline along the energy axis."""

    signal = np.asarray(signal_4d, dtype=float)
    if signal.ndim != 3:
        raise ValueError("signal_4d must have shape (energy, time, mass)")
    if not (0.0 <= baseline_percentile <= 100.0):
        raise ValueError("baseline_percentile must be in [0, 100]")
    baseline = np.percentile(signal, baseline_percentile, axis=0, keepdims=True)
    return signal - baseline