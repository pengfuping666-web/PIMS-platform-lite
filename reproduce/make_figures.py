#!/usr/bin/env python
"""Regenerate the five supplementary figures from the final acceptance runs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.algorithms.curve_compare import align_curves, normalize_aligned  # noqa: E402
from app.config import AppSettings  # noqa: E402
from app.data.db import PicsDB  # noqa: E402
from app.data.mech_store import MechStore  # noqa: E402
from app.schemas import ExpCaseSpec, SelectionPrefs  # noqa: E402
from app.tools.db_query_tool import get_curve_with_points  # noqa: E402
from app.tools.mech_selector import select_mechanisms  # noqa: E402

FIG = ROOT / "figures"
FIG.mkdir(exist_ok=True)
settings = AppSettings.from_env()


def fig1_selection() -> None:
    case = ExpCaseSpec.model_validate(
        yaml.safe_load((ROOT / "examples" / "exp_case_demo.yaml").read_text(encoding="utf-8"))
    )
    store = MechStore(settings.mech_hub_dir)
    candidates = select_mechanisms(store, case, SelectionPrefs(top_k=5), anchor_path=settings.species_anchor_path)
    labels = [c.mech_id for c in candidates][::-1]
    scores = [c.score for c in candidates][::-1]
    fig, ax = plt.subplots(figsize=(9, 4.5))
    ax.barh(labels, scores, color="#35608f")
    ax.set_xlim(0, 1)
    ax.set_xlabel("selection score")
    ax.set_title("Top mechanism candidates (demo methane case; compactness-weighted)")
    fig.tight_layout()
    fig.savefig(FIG / "fig01_mechanism_scores.png", dpi=150)
    plt.close(fig)


def fig2_sim_curves() -> None:
    frame = pd.read_parquet(ROOT / "workspace/runs/final_acceptance/sim_curves.parquet")
    pivot = frame.pivot_table(index="x_value", columns="species_label", values="mole_fraction", aggfunc="mean")
    order = pivot.max().sort_values(ascending=False).index[:5]
    fig, ax = plt.subplots(figsize=(8, 5))
    for label in order:
        ax.plot(pivot.index, pivot[label], marker="o", ms=3, label=label)
    ax.set_yscale("log")
    ax.set_xlabel("Temperature [K]")
    ax.set_ylabel("Mole fraction")
    ax.set_title("PFR_0D_approx simulation (final_acceptance)")
    ax.legend(ncol=2, fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "fig02_simulation_curves.png", dpi=150)
    plt.close(fig)


def fig3_pics() -> None:
    curve_ids = [
        "PICS_0097_104c7c6a_01",
        "PICS_0098_2a25a905_01",
        "PICS_0100_1714bcd9_01",
    ]
    fig, ax = plt.subplots(figsize=(8, 5))
    db = PicsDB(settings.pics_db_path)
    for curve_id in curve_ids:
        summary, energy, sigma = get_curve_with_points(db, curve_id)
        ax.plot(energy, sigma, label=f"{summary.species_name} ({curve_id})")
    ax.axvline(11.5, color="black", ls="--", lw=1, label="11.5 eV")
    ax.set_xlim(9.0, 12.2)
    ax.set_xlabel("Photon energy [eV]")
    ax.set_ylabel("Cross section [Mb]")
    ax.set_title("PICS C4H8 isomer curves used by the demo")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "fig03_pics_curves.png", dpi=150)
    plt.close(fig)


def fig4_compare() -> None:
    run = ROOT / "workspace/runs/final_pics_acceptance"
    aligned = pd.read_parquet(run / "compare_aligned.parquet")
    sim_group = aligned.groupby("x_value")["mole_fraction_sim"].mean()
    exp_group = aligned.groupby("x_value")["mole_fraction_exp"].mean()
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.plot(sim_group.index, sim_group.values, "o-", label="simulation C4H8 group")
    ax.plot(exp_group.index, exp_group.values, "s--", label="experiment lumped_sum")
    ax.set_xlabel("Temperature [K]")
    ax.set_ylabel("Mole fraction")
    ax.set_title("C4H8 lumped comparison (final_pics_acceptance)")
    ax.legend()
    fig.tight_layout()
    fig.savefig(FIG / "fig04_lumped_compare.png", dpi=150)
    plt.close(fig)


def fig5_real_butane() -> None:
    run = ROOT / "workspace/runs/final_real_butane"
    aligned = pd.read_parquet(run / "compare_aligned.parquet")
    wanted = ["C4H10", "O2", "C4H8", "C3H6"]
    fig, axes = plt.subplots(2, 2, figsize=(10, 7), sharex=True)
    for ax, label in zip(axes.ravel(), wanted):
        group = aligned[aligned["species_label"] == label]
        if group.empty:
            ax.set_visible(False)
            continue
        group = group.sort_values("x_value")
        ax.plot(group["x_value"], group["mole_fraction_sim"], "o-", label="simulation")
        ax.plot(group["x_value"], group["mole_fraction_exp"], "s--", label="real experiment")
        ax.set_title(label)
        ax.set_ylim(-0.02, 1.05)
        ax.grid(alpha=0.3)
    for ax in axes[-1, :]:
        ax.set_xlabel("Temperature [K]")
    for ax in axes[:, 0]:
        ax.set_ylabel("max-normalized signal")
    axes[0, 0].legend(fontsize=8)
    fig.suptitle("Real butane oxidation: trend comparison (max-normalized)")
    fig.tight_layout()
    fig.savefig(FIG / "fig05_real_butane_trends.png", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    fig1_selection()
    fig2_sim_curves()
    fig3_pics()
    fig4_compare()
    fig5_real_butane()
    print(json.dumps({p.name: str(p) for p in sorted(FIG.glob("*.png"))}, indent=2))