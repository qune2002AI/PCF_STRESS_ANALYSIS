"""Stress report in the layout of the CAESAR II report the samples come from.

The reference document prints a "Stress Result Summary Table" (node, case,
highest stress, allowable, percentage, pass/fail) followed by the element
detail, the restraint summary and the messages.  This module renders the same
tables from the analysis JSON, as plain text or as a printable HTML page.
"""

KGF = 10.197162          # 1 MPa in kgf/cm2


def _axis_pair(conditions, base_key, z_key):
    """(X, Z) occasional magnitudes; Z falls back to X when not given."""
    c = conditions or {}
    x = c.get(base_key, 0) or 0
    z = c.get(z_key)
    return x, (x if z is None else z)


def _sa_line(report, conditions):
    """The expansion allowable actually used: f after the B31.3 limit, the
    equation, and the support state SL was taken in."""
    els = report.get("elements") or []
    f = els[0].get("f_factor", 1.0) if els else conditions.get("f_factor", 1.0)
    eqs = {end.get("SA_eq") for e in els for end in e.get("ends", [])}
    state = ("installed (CAESAR L14)" if str(conditions.get(
        "sl_support_state", "both")).lower() == "installed"
        else "max(installed, operating support state)")
    if "1b" in eqs:
        text = (f"SA = f*[1.25(Sc + Sh) - SL] (B31.3 eq.1b where Sh > SL, "
                f"else eq.1a)   f = {f:g}   SL: {state}")
    else:
        text = f"SA = f*(1.25 Sc + 0.25 Sh) (B31.3 eq.1a)   f = {f:g}"
    return text


def _cond_line(conditions):
    c = conditions or {}
    return (f"design {c.get('pressure_mpa', 0):g} MPa @ "
            f"{c.get('t_design_c') or c.get('t2_c', 0):g} C    "
            f"operating {c.get('pressure_op_mpa', 0):g} MPa @ "
            f"{c.get('t2_c', 0):g} C")


def summary_rows(report):
    """(node, case, stress, allowable, location) rows, CAESAR order."""
    res = report["stress_results"]
    rows = []

    def add(case, entry):
        if not entry or not entry.get("location"):
            return
        node = entry["location"].split()[-1]
        rows.append((node, case, entry["max_value"], entry["allowable"],
                     entry["location"], entry.get("ratio", 0.0)))

    add("SUS", res.get("sustained_stress"))
    for case in report.get("occasional_cases", []):
        rows.append((case["location"].split()[-1], case["case"],
                     case["max_value"], case["allowable"], case["location"],
                     case["ratio"]))
    add("EXP", res.get("expansion_stress"))
    add("HOOP", res.get("hoop_stress"))
    return rows


def verdict(entry):
    return "PASS" if entry < 1.0 else "FAIL"


def text_report(report, name="", conditions=None):
    out = []
    w = 86
    out.append("=" * w)
    out.append("STRESS ANALYSIS REPORT".center(w - 20) + str(name).rjust(20))
    out.append("=" * w)
    out.append(f"CODE      {report['code']}            "
               f"UNITS  mm, N, MPa, degC")
    out.append(f"CASES     {', '.join(report['cases'])}")
    if conditions:
        out.append("CONDITIONS")
        out.append("  " + _cond_line(conditions))
        ins = conditions.get("insulation_mm", 0) or 0
        wx, wz = _axis_pair(conditions, "wind_n_m2", "wind_z_n_m2")
        sx, sz = _axis_pair(conditions, "seismic_g", "seismic_z_g")
        out.append(f"  insulation {ins:g} mm @ "
                   f"{conditions.get('insulation_density', 0):g} kg/m3"
                   f"    fluid {conditions.get('fluid_density', 0):g} kg/m3")
        out.append(f"  wind X {wx:g} / Z {wz:g} N/m2    "
                   f"seismic X {sx:g} / Z {sz:g} g")
        out.append("  " + _sa_line(report, conditions))
    out.append("")
    out.append("STRESS RESULT SUMMARY TABLE")
    out.append("-" * w)
    out.append(f"  {'NODE':<9}{'CASE':<18}{'STRESS':>9}{'':>2}"
               f"{'ALLOWABLE':>10}{'':>2}{'STRESS%':>9}  RESULT")
    out.append(f"  {'':<9}{'':<18}{'MPa':>9}{'':>2}{'MPa':>10}{'':>2}"
               f"{'':>9}")
    for node, case, value, allow, _loc, ratio in summary_rows(report):
        out.append(f"  {node[:9]:<9}{case:<18}{value:>9.2f}{'':>2}"
                   f"{allow:>10.2f}{'':>2}{ratio * 100:>8.1f}%  "
                   f"{verdict(ratio)}")
    occ = report["stress_results"].get("occasional_stress", {})
    if not occ.get("modelled"):
        out.append("  (OCC columns need wind or seismic: enter them and rerun)")
    out.append("")
    out.append("STRESS SUMMARY BY ELEMENT")
    out.append("-" * w)
    for el in report["elements"]:
        out.append(f" [{el['element']:>3}] {el['type']:<14} "
                   f"{el['from']:>6} -> {el['to']:<6} "
                   f"L={el['length_mm']:>9.1f}  OD={el['od_mm']:.1f}  "
                   f"t={el['wall_mm']:.2f}  i={el['sif']:.2f}"
                   + (f"  W={el['weight_kg']:.1f} kg" if el.get("weight_kg")
                      else ""))
        for end in el["ends"]:
            out.append(f"      {end['end']}  "
                       f"SL={end['SL']:>8.2f}/{end['Sh']:>7.2f} "
                       f"({end['SL_ratio']:.2f})   "
                       f"SE={end['SE']:>8.2f}/{end['SA']:>7.2f} "
                       f"({end['SE_ratio']:.2f})")
    out.append("")
    out.append("RESTRAINT SUMMARY")
    out.append("-" * w)
    for s in report["support_schedule"]:
        extra = ""
        for kind, gap in (s.get("gaps") or {}).items():
            extra += f"  gap {kind} {gap['free_travel_mm']:g} mm {gap['state']}"
        if s.get("mu"):
            extra += f"  Mu {s['mu']:g} ({s['friction_N']:g} N)"
        if s.get("spring"):
            extra += (f"  k {s['spring_k_N_mm']:g} N/mm, "
                      f"cold {s['spring_cold_N']:g} N")
        out.append(f"  {s['node']:<5} {s['type']:<12} "
                   f"sustained {s['sustained_N']}  thermal {s['thermal_N']}"
                   + extra)
    out.append("")
    eq = report["equilibrium"]
    tm = report["thermal_movements"]
    out.append(f"EQUILIBRIUM  weight {eq['total_weight_N']:.1f} N, "
               f"reactions {eq['sum_vertical_reaction_N']:.1f} N, "
               f"residual {eq['residual_N']:.3f} N")
    out.append(f"MAX THERMAL MOVEMENT  {tm['max_displacement']:.2f} mm at "
               f"{tm['location']}")
    if report["warnings"]:
        out.append("")
        out.append("MESSAGES")
        for msg in report["warnings"]:
            out.append("  - " + msg)
    out.append("")
    out.append("COMPLIANCE: " + report["stress_results"]["code_compliance"]
               .upper())
    return "\n".join(out) + "\n"


def html_report(report, name="", conditions=None):
    rows = []
    for node, case, value, allow, loc, ratio in summary_rows(report):
        rows.append(
            f"<tr><td>{node}</td><td>{case}</td><td class='n'>{value:.2f}</td>"
            f"<td class='n'>{value * KGF:,.0f}</td>"
            f"<td class='n'>{allow:.2f}</td><td class='n'>{allow * KGF:,.0f}</td>"
            f"<td class='n'>{ratio * 100:.1f}%</td>"
            f"<td class='{'ok' if ratio <= 1 else 'bad'}'>"
            f"{verdict(ratio)}</td></tr>")
    detail = []
    for el in report["elements"]:
        for end in el["ends"]:
            detail.append(
                f"<tr><td>{el['element']}</td><td>{el['type']}</td>"
                f"<td>{el['from']} → {el['to']}</td><td>{end['end']}</td>"
                f"<td class='n'>{el['length_mm']:.1f}</td>"
                f"<td class='n'>{el['sif']:.2f}</td>"
                f"<td class='n'>{end['SL']:.2f}</td>"
                f"<td class='n'>{end['Sh']:.2f}</td>"
                f"<td class='n'>{end['SE']:.2f}</td>"
                f"<td class='n'>{end['SA']:.2f}</td>"
                f"<td class='n'>{end.get('f', 1.0):.2f}</td>"
                f"<td class='n'>{end['SE_ratio'] * 100:.1f}%</td></tr>")
    supports = []
    for s in report["support_schedule"]:
        extra = []
        for kind, gap in (s.get("gaps") or {}).items():
            extra.append(f"gap {kind} {gap['free_travel_mm']:g} mm "
                         f"({gap['state']})")
        if s.get("mu"):
            extra.append(f"Mu {s['mu']:g} → {s['friction_N']:g} N")
        if s.get("spring"):
            extra.append(f"k {s['spring_k_N_mm']:g} N/mm, "
                         f"cold {s['spring_cold_N']:g} N")
        supports.append(
            f"<tr><td>{s['node']}</td><td>{s['type']}</td>"
            f"<td>{s['sustained_N']}</td><td>{s['thermal_N']}</td>"
            f"<td>{', '.join(extra)}</td></tr>")
    nozzle = []
    for t in report.get("nozzle_loads") or []:
        for row in t["rows"]:
            nozzle.append(
                f"<tr><td>{t['node']}</td><td>{row['case']}</td>"
                + "".join(f"<td class='n'>{v:,.1f}</td>" for v in row["values"])
                + "</tr>")
        nozzle.append(
            f"<tr><th>{t['node']}</th><th>MAX</th>"
            + "".join(f"<th class='n'>{g['value']:,.1f} / {g['case']}</th>"
                      for g in t["max"]) + "</tr>")
    nozzle_html = (
        "<h2>Nozzle / Anchor Loads</h2><table><thead><tr><th>Node</th>"
        "<th>Case</th><th>FX N</th><th>FY N</th><th>FZ N</th><th>MX N·m</th>"
        "<th>MY N·m</th><th>MZ N·m</th></tr></thead><tbody>"
        + "".join(nozzle) + "</tbody></table><p class='note'>Nozzles taken "
        "as rigid anchors (conservative); compare with the equipment "
        "allowables (API 610 / NEMA SM23 / vendor).</p>") if nozzle else ""
    hangers = [s for s in report["support_schedule"] if s.get("spring")]
    hanger_html = ""
    if hangers:
        hanger_html = (
            "<h2>Spring Hangers</h2><table><thead><tr><th>Node</th>"
            "<th>k N/mm</th><th>Cold (installed) N</th><th>Hot (operating) N"
            "</th><th>Travel mm</th><th>Variation</th></tr></thead><tbody>"
            + "".join(
                f"<tr><td>{s['node']}</td><td class='n'>{s['spring_k_N_mm']:g}"
                f"</td><td class='n'>{s['spring_cold_N']:,.0f}</td>"
                f"<td class='n'>{s['spring_operating_N']:,.0f}</td>"
                f"<td class='n'>{s['spring_thermal_mm']:+.2f}</td>"
                f"<td class='n'>{abs(s['spring_cold_N'] - s['spring_operating_N']) / max(abs(s['spring_operating_N']), 1e-9) * 100:.1f}%"
                f"</td></tr>" for s in hangers)
            + "</tbody></table><p class='note'>Load variation limit 25% "
            "(MSS SP-58).</p>")
    full = report.get("expansion_full_range")
    full_html = ""
    if full:
        full_html = (
            f"<p>Full expansion range MDMT {full['mdmt_c']:g} °C → hot "
            f"(B31.3 319.3.1): max SE {full['max_value']:.2f} MPa "
            f"({full['ratio'] * 100:.1f}% of SA) at {full['location']}; "
            f"from installation only {full['install_basis_mpa']:.2f} MPa there."
            "</p>")
    occ_note = "" if report["stress_results"]["occasional_stress"].get(
        "modelled") else (
        "<p class='note'>OCC cases need wind or seismic input: enter "
        "them in 설계 조건 and rerun.</p>")
    eq = report["equilibrium"]
    tm = report["thermal_movements"]
    warnings = "".join(f"<li>{w}</li>" for w in report["warnings"]) or "<li>-</li>"
    conditions_html = ""
    if conditions:
        conditions_html = (
            f"<p>{_cond_line(conditions)}<br>insulation "
            f"{conditions.get('insulation_mm', 0):g} mm @ "
            f"{conditions.get('insulation_density', 0):g} kg/m3<br>"
            f"wind X {_axis_pair(conditions, 'wind_n_m2', 'wind_z_n_m2')[0]:g} / "
            f"Z {_axis_pair(conditions, 'wind_n_m2', 'wind_z_n_m2')[1]:g} N/m2 · "
            f"seismic X {_axis_pair(conditions, 'seismic_g', 'seismic_z_g')[0]:g} / "
            f"Z {_axis_pair(conditions, 'seismic_g', 'seismic_z_g')[1]:g} g<br>"
            f"{_sa_line(report, conditions)}</p>")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<title>Stress Report {name}</title>
<style>
 body {{ font-family: "Malgun Gothic", Arial, sans-serif; font-size: 12px;
        color: #182030; margin: 24px; }}
 h1 {{ font-size: 18px; margin: 0 0 4px; }}
 h2 {{ font-size: 13px; margin: 22px 0 6px; border-bottom: 2px solid #182030;
       padding-bottom: 3px; }}
 table {{ border-collapse: collapse; width: 100%; margin-top: 4px; }}
 th, td {{ border: 1px solid #8a94a6; padding: 3px 6px; }}
 th {{ background: #dde3ec; text-align: left; font-weight: 600; }}
 td.n {{ text-align: right; font-variant-numeric: tabular-nums; }}
 td.ok {{ color: #146c43; font-weight: 600; }}
 td.bad {{ color: #b02a37; font-weight: 600; }}
 .meta {{ color: #4a5568; }}
 .note {{ color: #8a5a00; }}
</style></head><body>
<h1>Stress Analysis Report</h1>
<p class="meta">{name} · {report['code']} · units mm, N, MPa, kgf/cm2</p>
{conditions_html}
<h2>Stress Result Summary Table</h2>{occ_note}
<table><thead><tr><th>Node</th><th>Case</th><th>Stress (MPa)</th>
<th>Stress (kgf/cm2)</th><th>Allowable (MPa)</th><th>Allowable (kgf/cm2)</th>
<th>Stress %</th><th>Result</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
{full_html}
<h2>Stress Summary by Element</h2>
<table><thead><tr><th>#</th><th>Type</th><th>From → To</th><th>End</th>
<th>L (mm)</th><th>i</th><th>SL</th><th>Sh</th><th>SE</th><th>SA</th><th>f</th>
<th>SE %</th></tr></thead><tbody>{''.join(detail)}</tbody></table>
<h2>Restraint Summary</h2>
<table><thead><tr><th>Node</th><th>Type</th><th>Sustained</th><th>Thermal</th>
<th>Model</th></tr></thead><tbody>{''.join(supports)}</tbody></table>
{nozzle_html}
{hanger_html}
<h2>Equilibrium / Movement</h2>
<p>Weight {eq['total_weight_N']:.1f} N · reactions
 {eq['sum_vertical_reaction_N']:.1f} N · residual {eq['residual_N']:.3f} N<br>
 Max thermal movement {tm['max_displacement']:.2f} mm at {tm['location']}</p>
<h2>Messages</h2><ul>{warnings}</ul>
<p class="meta">Compliance:
 <strong>{report['stress_results']['code_compliance'].upper()}</strong></p>
</body></html>
"""


def save(path, report, name="", conditions=None):
    """Write the report; .html/.htm gets the page, anything else plain text."""
    if path.lower().endswith((".html", ".htm")):
        body = html_report(report, name, conditions)
        encoding = "utf-8"
    else:
        body = text_report(report, name, conditions)
        encoding = "utf-8"
    with open(path, "w", encoding=encoding, newline="") as fp:
        fp.write(body)
    return path
