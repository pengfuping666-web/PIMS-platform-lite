"""Self-contained HTML comparison report with full PICS provenance.

The report always states what kind of data it shows: synthetic demo cases get a
``SYNTHETIC DEMO DATA`` banner and real uncalibrated experiments get a
``REAL EXPERIMENT — relative ion signal`` banner that explains the trend-only
metric semantics.
"""

from __future__ import annotations

import html
from typing import Any

from app.schemas import ExpCaseSpec, PicsCurveSummary


def _e(value: Any) -> str:
    if value is None:
        return "<span class='muted'>not recorded</span>"
    text = str(value)
    if not text.strip():
        return "<span class='muted'>not recorded</span>"
    return html.escape(text)


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}g}"
    except (TypeError, ValueError):
        return html.escape(str(value))


def _iter_metric_rows(metrics: dict[str, Any]):
    per_mechanism = metrics.get("per_mechanism") or {}
    if per_mechanism:
        for mech_id in metrics.get("ranking") or sorted(per_mechanism):
            payload = per_mechanism.get(mech_id) or {}
            for species_id, item in sorted((payload.get("per_species") or {}).items()):
                yield mech_id, species_id, item
    else:
        for species_id, item in sorted((metrics.get("per_species") or {}).items()):
            yield item.get("source_id", "—"), species_id, item


def render_compare_report(
    *,
    case: ExpCaseSpec,
    metrics: dict[str, Any],
    provenance: list[PicsCurveSummary],
    warnings: list[str],
    figure_html: str,
    synthetic_demo: bool | None = None,
) -> str:
    """Render a standalone HTML report with escaped provenance fields."""

    if synthetic_demo is None:
        synthetic_demo = "synthetic" in (case.description or "").lower()
    estimated = [p for p in provenance if p.estimated_flag]
    missing_license = [p for p in provenance if not p.license]
    quantity = str(metrics.get("quantity", "mole_fraction"))
    relative = quantity == "relative_ion_signal"

    warning_items = "".join(f"<li>{_e(w)}</li>" for w in warnings) or "<li>No warnings.</li>"
    if estimated:
        warning_items += (
            f"<li class='alert'>Estimated PICS curves used: "
            f"{html.escape(', '.join(p.curve_id for p in estimated))}</li>"
        )
    if missing_license:
        warning_items += (
            f"<li class='alert'>PICS licence metadata missing for: "
            f"{html.escape(', '.join(p.curve_id for p in missing_license))}</li>"
        )

    reactant_rows = "".join(
        f"<tr><td>{_e(r.name or r.raw_mech_name or r.inchikey or r.pics_species_key)}</td>"
        f"<td>{_e(r.role)}</td><td>{_fmt(r.mole_fraction, 5)}</td></tr>"
        for r in case.reactants
    )
    target_rows = "".join(
        f"<tr><td>{_e(t.label or t.name or t.raw_mech_name or t.inchikey)}</td>"
        f"<td>{_e(t.inchikey or t.smiles or t.raw_mech_name or t.pics_species_key)}</td></tr>"
        for t in case.targets
    )

    metric_rows = []
    for mech_id, species_id, item in _iter_metric_rows(metrics):
        metric_rows.append(
            "<tr>"
            f"<td>{_e(mech_id)}</td>"
            f"<td>{_e(species_id)}</td>"
            f"<td>{_e(item.get('mapping_type'))}</td>"
            f"<td>{_e(item.get('sim_mapping_type'))} / {_e(item.get('exp_mapping_type'))}</td>"
            f"<td>{_e(item.get('n_points'))}</td>"
            f"<td>{_fmt(item.get('log_rmse'))}</td>"
            f"<td>{_fmt(item.get('mae'))}</td>"
            f"<td>{_fmt(item.get('r2'))}</td>"
            f"<td>{_fmt(item.get('spearman'))}</td>"
            f"<td>{_e(', '.join(item.get('pics_curve_id') or []) or None)}</td>"
            "</tr>"
        )
    metric_html = "".join(metric_rows) or "<tr><td colspan='10'>No comparable species.</td></tr>"

    ranking_rows = []
    per_mechanism = metrics.get("per_mechanism") or {}
    for rank, mech_id in enumerate(metrics.get("ranking") or [], start=1):
        overall = (per_mechanism.get(mech_id) or {}).get("overall") or {}
        ranking_rows.append(
            "<tr>"
            f"<td>{rank}</td><td>{_e(mech_id)}</td>"
            f"<td>{_e(overall.get('n_species'))}</td>"
            f"<td>{_fmt(overall.get('log_rmse'))}</td>"
            f"<td>{_fmt(overall.get('mae'))}</td>"
            f"<td>{_fmt(overall.get('r2'))}</td>"
            f"<td>{_fmt(overall.get('spearman'))}</td>"
            "</tr>"
        )
    ranking_html = "".join(ranking_rows) or "<tr><td colspan='7'>No mechanism ranking.</td></tr>"

    provenance_rows = []
    for p in provenance:
        cls = " class='estimated'" if p.estimated_flag else ""
        provenance_rows.append(
            f"<tr{cls}>"
            f"<td>{_e(p.curve_id)}</td>"
            f"<td>{_e(p.species_name)} ({_e(p.species_key)})</td>"
            f"<td>{_e(p.channel)}</td>"
            f"<td>{'YES' if p.estimated_flag else 'no'}</td>"
            f"<td>{_e(p.uncertainty_class)}</td>"
            f"<td>{_fmt(p.energy_min_eV, 3)} – {_fmt(p.energy_max_eV, 3)}</td>"
            f"<td>{_e(p.reference)}</td>"
            f"<td>{_e(p.license)}</td>"
            "</tr>"
        )
    provenance_html = "".join(provenance_rows) or "<tr><td colspan='8'>No PICS curves used.</td></tr>"

    banner_parts = []
    if synthetic_demo:
        banner_parts.append(
            "<div class='banner'>SYNTHETIC DEMO DATA — this case is not a measured experiment.</div>"
        )
    if relative:
        banner_parts.append(
            "<div class='banner'>REAL EXPERIMENT — relative ion signal. Both sides are "
            "per-species max-normalized; metrics are trend metrics, not absolute "
            "mole-fraction errors.</div>"
        )
    banner = "".join(banner_parts)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>PICS comparison report — {_e(case.case_id)}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ font-family: -apple-system, Segoe UI, Roboto, sans-serif; margin: 2rem; color: #1f2933; }}
  h1, h2 {{ margin-bottom: .35rem; }}
  h2 {{ margin-top: 2rem; border-bottom: 1px solid #d9e2ec; padding-bottom: .25rem; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: .75rem; font-size: .9rem; }}
  th, td {{ border: 1px solid #d9e2ec; padding: .45rem .55rem; text-align: left; vertical-align: top; }}
  th {{ background: #f0f4f8; }}
  tr.estimated {{ background: #fff5f5; }}
  .muted {{ color: #7b8794; font-style: italic; }}
  .alert {{ color: #9b1c1c; font-weight: 600; }}
  .banner {{ background: #fff3cd; border: 1px solid #f0c36d; padding: .75rem 1rem; margin: 1rem 0; font-weight: 700; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 1rem; }}
  .card {{ border: 1px solid #d9e2ec; padding: .8rem 1rem; border-radius: 6px; }}
</style>
</head>
<body>
{banner}
<h1>Experiment vs simulation report</h1>
<p><strong>Case:</strong> {_e(case.case_id)} — {_e(case.description)}</p>

<h2>1. Case summary and warnings</h2>
<div class="grid">
  <div class="card">
    <strong>Reactor</strong>
    <p>{_e(case.reactor.type)}<br>
    isothermal = {_e(case.reactor.isothermal)}; output_mode = {_e(case.reactor.output_mode)}<br>
    T = {_e(', '.join(_fmt(t, 6) for t in case.temperature_K))} K<br>
    P = {_fmt(case.pressure_atm, 4)} atm<br>
    tau = {_fmt(case.reactor.residence_time_s)} s</p>
  </div>
  <div class="card">
    <strong>PICS provenance</strong>
    <p>{len(provenance)} curve(s), {len(estimated)} estimated, {len(missing_license)} without licence metadata.</p>
    <p><strong>Ordinate:</strong> {_e(quantity)}<br>
    <strong>Normalization:</strong> {_e(metrics.get('normalization') or 'none')}<br>
    <strong>Detection floor:</strong> {_e(metrics.get('detection_floor'))}</p>
  </div>
</div>
<h3>Reactants</h3>
<table><thead><tr><th>Name</th><th>Role</th><th>Mole fraction</th></tr></thead>
<tbody>{reactant_rows}</tbody></table>
<h3>Targets</h3>
<table><thead><tr><th>Label</th><th>Identity</th></tr></thead>
<tbody>{target_rows}</tbody></table>
<h3>Warnings</h3>
<ul>{warning_items}</ul>

<h2>2. Interactive experiment–simulation comparison</h2>
{figure_html or "<p class='muted'>No figure available.</p>"}

<h2>3. Error metrics</h2>
<table>
<thead><tr><th>Mechanism</th><th>Species</th><th>Mapping</th><th>sim / exp mapping</th><th>N</th><th>log-RMSE</th><th>MAE</th><th>R²</th><th>Spearman ρ</th><th>PICS curve(s)</th></tr></thead>
<tbody>{metric_html}</tbody>
</table>

<h2>4. Mechanism ranking (overall log-RMSE, ascending)</h2>
<table>
<thead><tr><th>#</th><th>Mechanism</th><th>N species</th><th>log-RMSE</th><th>MAE</th><th>R²</th><th>Spearman ρ</th></tr></thead>
<tbody>{ranking_html}</tbody>
</table>

<h2>5. PICS cross-section provenance</h2>
<p>Every curve used by the experiment quantification is listed below. “not recorded” means the source database has no licence field; it is not a permissive licence.</p>
<table>
<thead><tr><th>curve_id</th><th>Species</th><th>Channel</th><th>Estimated</th><th>Uncertainty</th><th>Energy [eV]</th><th>Reference</th><th>Licence</th></tr></thead>
<tbody>{provenance_html}</tbody>
</table>
</body>
</html>"""