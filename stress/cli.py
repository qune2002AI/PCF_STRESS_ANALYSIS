"""Command line entry point for the PCF pipe stress engine.

    python -m stress samples/L-bend.pcf --conditions samples/conditions.json
"""

import argparse
import json
import os
import sys

from . import report as repmod
from .analysis import analyse
from .model import LineConditions


def _fmt_table(report):
    lines = []
    add = lines.append
    add(f"PCF pipe stress analysis - {report['code']}")
    mt = report["material_table"]
    add("Allowable stresses: " + "; ".join(
        f"{g} ({mt['edition_by_material'][g]}, {mt['provenance_by_material'][g]})"
        for g in mt["materials_used"]))
    add("=" * 78)
    for i, el in enumerate(report["elements"], 1):
        add(f"[{i:>2}] {el['type']:<18} {el['from']:>6} -> {el['to']:<6} "
            f"L={el['length_mm']:>9.1f} mm  OD={el['od_mm']:.1f} "
            f"t={el['wall_mm']:.2f}  i={el['sif']:.2f}  {el['line']}")
        for end in el["ends"]:
            add(f"     {end['end']}  SL={end['SL']:>8.2f} / {end['Sh']:>7.2f} "
                f"MPa (ratio {end['SL_ratio']:.2f})   "
                f"SE={end['SE']:>8.2f} / {end['SA']:>7.2f} MPa "
                f"(ratio {end['SE_ratio']:.2f})")
    add("")
    add("Support schedule")
    add("-" * 78)
    for s in report["support_schedule"]:
        extra = ""
        if s.get("spring"):
            extra = (f"   [k {s['spring_k_N_mm']} N/mm, cold "
                     f"{s['spring_cold_N']} N, travel {s['spring_travel_mm']} mm]")
        for kind, gap in (s.get("gaps") or {}).items():
            extra += (f"   [gap {kind} {gap['free_travel_mm']:g} mm "
                      f"{gap['state']}]")
        if s.get("mu"):
            extra += f"   [Mu {s['mu']:g}, {s['friction_N']:g} N]"
        add(f"  {s['node']:<5} {s['skey']:<8} {s['type']:<10} "
            f"sustained {s['sustained_N']}  thermal {s['thermal_N']} N{extra}")
    add("")
    add("Stress summary")
    add("-" * 78)
    for key, label in (("sustained_stress", "Sustained (W+P)"),
                       ("expansion_stress", "Expansion (T)"),
                       ("hoop_stress", "Hoop (P)")):
        r = report["stress_results"][key]
        add(f"  {label:<18} {r['max_value']:>8.2f} / {r['allowable']:>8.2f} MPa"
            f"   ratio {r['ratio']:.3f}   {r['location']}")
    occ = report["stress_results"].get("occasional_stress") or {}
    if occ.get("modelled"):
        add(f"  {'Occasional (OCC)':<18} {occ['max_value']:>8.2f} / "
            f"{occ['allowable']:>8.2f} MPa   ratio {occ['ratio']:.3f}   "
            f"{occ['location']} ({occ['case']})")
    add(f"  Compliance: {report['stress_results']['code_compliance'].upper()}")
    add("")
    eq = report["equilibrium"]
    add(f"Equilibrium: weight {eq['total_weight_N']:.1f} N, "
        f"reactions {eq['sum_vertical_reaction_N']:.1f} N, "
        f"residual {eq['residual_N']:.3f} N")
    tm = report["thermal_movements"]
    add(f"Max thermal movement: {tm['max_displacement']:.2f} mm at {tm['location']}")
    if report["warnings"]:
        add("")
        add("Warnings")
        add("-" * 78)
        for w in report["warnings"]:
            add(f"  - {w}")
    add("")
    add("Recommendations")
    for r in report["recommendations"]:
        add(f"  - {r}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="PCF pipe stress analysis (B31.3)")
    ap.add_argument("pcf")
    ap.add_argument("--conditions", help="JSON file of line conditions")
    ap.add_argument("--json", help="write the full result JSON here")
    ap.add_argument("--pressure", type=float, help="design pressure, MPa")
    ap.add_argument("--t1", type=float, help="cold temperature, degC")
    ap.add_argument("--t2", type=float, help="operating temperature, degC")
    ap.add_argument("--material", help="material key, e.g. A106-B")
    ap.add_argument("--schedule", help="schedule, e.g. 40")
    ap.add_argument("--insulation", type=float,
                    help="insulation thickness, mm")
    ap.add_argument("--wind", type=float,
                    help="wind pressure, N/m2 (OCC, X axis)")
    ap.add_argument("--wind-z", type=float,
                    help="wind pressure in Z when it differs from --wind")
    ap.add_argument("--seismic", type=float,
                    help="horizontal seismic acceleration, g (OCC, X axis)")
    ap.add_argument("--seismic-z", type=float,
                    help="seismic acceleration in Z when it differs from --seismic")
    ap.add_argument("--f", type=float,
                    help="B31.3 302.3.5(d) expansion allowable factor")
    ap.add_argument("--sl-state", choices=("installed", "both"),
                    help="SL basis: installed supports (default, CAESAR L14) "
                         "or both = also the operating state without lifted "
                         "shoes, the larger governing (B31.3 302.3.5(c))")
    ap.add_argument("--report",
                    help="write the CAESAR-style report (.html or .txt)")
    args = ap.parse_args(argv)

    with open(args.pcf, encoding="utf-8-sig", errors="replace") as fp:
        text = fp.read()

    conditions = {}
    if args.conditions:
        # utf-8-sig: Windows editors often save a BOM
        with open(args.conditions, encoding="utf-8-sig") as fp:
            raw = json.load(fp)
        conditions = raw.get("lines", raw)
    default = dict(conditions.get("default", {}))
    for key, attr in (("pressure_mpa", args.pressure), ("t1_c", args.t1),
                      ("t2_c", args.t2), ("material", args.material),
                      ("schedule", args.schedule),
                      ("insulation_mm", args.insulation),
                      ("wind_n_m2", args.wind),
                      ("seismic_g", args.seismic),
                      ("wind_z_n_m2", getattr(args, "wind_z", None)),
                      ("seismic_z_g", getattr(args, "seismic_z", None)),
                      ("f_factor", args.f),
                      ("sl_support_state", args.sl_state)):
        if attr is not None:
            default[key] = attr
    if default:
        conditions["default"] = LineConditions.from_dict(default).__dict__

    try:
        model, report = analyse(text, conditions)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(_fmt_table(report))
    if args.report:
        repmod.save(args.report, report, os.path.basename(args.pcf),
                    conditions.get("default") or {})
        print(f"\nReport written to {args.report}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fp:
            json.dump(report, fp, indent=2, default=str)
        print(f"\nJSON written to {args.json}")
    return 0 if report["stress_results"]["code_compliance"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
