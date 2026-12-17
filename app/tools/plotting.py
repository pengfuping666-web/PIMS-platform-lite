"""Plotly figure builders.

Mechanism identity is carried by line style so two simulations of the same
species are never connected into one trace.  Grouping is always
``(source_id, species_id)`` for simulation and aligned frames.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from app.schemas import PicsCurveSummary

_X_TITLE = {"T_K": "Temperature [K]", "time_s": "Time [s]", "z_m": "Axial distance [m]"}
_DASHES = ("solid", "dash", "dashdot", "dot", "longdash", "longdashdot")
_SYMBOLS = ("circle", "square", "diamond", "triangle-up", "cross", "star")


def _dash(index: int) -> str:
    return _DASHES[index % len(_DASHES)]


def _symbol(index: int) -> str:
    return _SYMBOLS[index % len(_SYMBOLS)]


def _mechanism_order(frame: pd.DataFrame) -> list[str]:
    if "source_id" not in frame:
        return ["simulation"]
    return sorted({str(v) for v in frame["source_id"].dropna()}) or ["simulation"]


def build_sim_curves_fig(
    sim_df: pd.DataFrame,
    *,
    log_y: bool = False,
    title: str | None = None,
) -> go.Figure:
    """One trace per ``(source_id, species_id)``; dashed styles per mechanism."""

    fig = go.Figure()
    mechanisms = _mechanism_order(sim_df)
    multi = len(mechanisms) > 1
    for mech_index, source_id in enumerate(mechanisms):
        mech_frame = sim_df[sim_df["source_id"].astype(str) == source_id] if "source_id" in sim_df else sim_df
        for species_id, group in mech_frame.groupby("species_id", sort=True):
            group = group.sort_values("x_value")
            if group.empty:
                continue
            label = str(group["species_label"].iloc[0]) if "species_label" in group else str(species_id)
            name = f"{label} · {source_id}" if multi else label
            fig.add_trace(
                go.Scatter(
                    x=group["x_value"],
                    y=group["mole_fraction"],
                    mode="lines+markers",
                    name=name,
                    line={"dash": _dash(mech_index), "width": 2},
                    marker={"symbol": _symbol(mech_index), "size": 5},
                    hovertemplate=(
                        f"{name}<br>mechanism={source_id}<br>x=%{{x:.4g}}<br>X=%{{y:.3e}}<extra></extra>"
                    ),
                )
            )
    x_name = str(sim_df["x_name"].iloc[0]) if not sim_df.empty else "T_K"
    fig.update_layout(
        title=title or "Simulated species curves",
        xaxis_title=_X_TITLE.get(x_name, x_name),
        yaxis_title="Mole fraction",
        template="plotly_white",
        legend_title="Species · mechanism" if multi else "Species",
        margin={"l": 60, "r": 20, "t": 60, "b": 50},
    )
    if log_y:
        fig.update_yaxes(type="log")
    return fig


def build_pics_curves_fig(
    curves: list[tuple[PicsCurveSummary, np.ndarray, np.ndarray]],
    *,
    log_y: bool = False,
) -> go.Figure:
    fig = go.Figure()
    for summary, energy, sigma in curves:
        label = f"{summary.species_name} {summary.channel} ({summary.curve_id})"
        if summary.estimated_flag:
            label += " [ESTIMATED]"
        hover = (
            f"curve_id={summary.curve_id}<br>channel={summary.channel}"
            f"<br>reference={summary.reference}<br>license={summary.license or 'not recorded'}"
            f"<br>uncertainty={summary.uncertainty_class or 'not recorded'}"
        )
        fig.add_trace(
            go.Scatter(
                x=energy,
                y=sigma,
                mode="lines+markers",
                name=label,
                line={"dash": "dot"} if summary.estimated_flag else None,
                hovertemplate=hover + "<br>E=%{x:.3f} eV<br>sigma=%{y:.3g} Mb<extra></extra>",
            )
        )
    fig.update_layout(
        title="PICS cross sections",
        xaxis_title="Photon energy [eV]",
        yaxis_title="Cross section [Mb]",
        template="plotly_white",
        legend_title="Curve",
        margin={"l": 60, "r": 20, "t": 60, "b": 50},
    )
    if log_y:
        fig.update_yaxes(type="log")
    return fig


def build_exp_vs_sim_fig(
    aligned_df: pd.DataFrame,
    *,
    log_y: bool = False,
    yaxis_title: str = "Mole fraction",
    title: str = "Experiment vs simulation",
) -> go.Figure:
    """Simulation lines and experiment open markers, per (source_id, species_id)."""

    fig = go.Figure()
    if aligned_df.empty:
        fig.update_layout(title="No aligned species", template="plotly_white")
        return fig

    mechanisms = _mechanism_order(aligned_df)
    species_order = sorted({str(v) for v in aligned_df["species_id"].dropna()})
    for sp_index, species_id in enumerate(species_order):
        colour = _color(sp_index)
        species_frame = aligned_df[aligned_df["species_id"].astype(str) == species_id]
        label = (
            str(species_frame["species_label"].iloc[0])
            if "species_label" in species_frame
            else species_id
        )
        mapping = str(species_frame["mapping_type"].iloc[0])
        suffix = {"lumped_sum": " [lumped_sum]", "lumped": " [lumped]"}.get(mapping, "")
        tag = f"{label}{suffix}"

        # The experiment is one physical curve: draw it once per species,
        # outside the mechanism loop.  Mechanisms differ only by line style.
        exp_group = (
            species_frame[["x_value", "mole_fraction_exp"]]
            .dropna(subset=["mole_fraction_exp"])
            .groupby("x_value", as_index=False)["mole_fraction_exp"]
            .mean()
            .sort_values("x_value")
        )
        if not exp_group.empty:
            fig.add_trace(
                go.Scatter(
                    x=exp_group["x_value"],
                    y=exp_group["mole_fraction_exp"],
                    mode="markers",
                    name=f"exp {tag}",
                    marker={
                        "symbol": "circle-open",
                        "size": 9,
                        "line": {"width": 2, "color": colour},
                        "color": colour,
                    },
                    hovertemplate=(
                        f"exp {tag}<br>x=%{{x:.4g}}<br>X=%{{y:.3e}}<extra></extra>"
                    ),
                )
            )

        for mech_index, source_id in enumerate(mechanisms):
            group = species_frame[
                species_frame["source_id"].astype(str) == source_id
            ].sort_values("x_value")
            if group.empty:
                continue
            mech_tag = f"{tag} · {source_id}" if len(mechanisms) > 1 else tag
            fig.add_trace(
                go.Scatter(
                    x=group["x_value"],
                    y=group["mole_fraction_sim"],
                    mode="lines",
                    name=f"sim {mech_tag}",
                    line={"dash": _dash(mech_index), "width": 2, "color": colour},
                    hovertemplate=(
                        f"sim {mech_tag}<br>mechanism={source_id}"
                        "<br>x=%{x:.4g}<br>X=%{y:.3e}<extra></extra>"
                    ),
                )
            )

    x_name = str(aligned_df["x_name"].iloc[0])
    fig.update_layout(
        title=title,
        xaxis_title=_X_TITLE.get(x_name, x_name),
        yaxis_title=yaxis_title,
        template="plotly_white",
        legend_title="Series",
        margin={"l": 60, "r": 20, "t": 60, "b": 50},
    )
    if log_y:
        fig.update_yaxes(type="log")
    return fig


_PALETTE = (
    "#2563eb",
    "#dc2626",
    "#059669",
    "#7c3aed",
    "#d97706",
    "#0891b2",
    "#be185d",
    "#4d7c0f",
    "#475569",
    "#9333ea",
)


def _color(index: int) -> str:
    return _PALETTE[index % len(_PALETTE)]