"""Self-verification of the stress engine against closed-form results.

Run:  python -m stress.selftest
"""

import math
import os
import sys
import traceback

from . import pipe_tables as pt
from .analysis import analyse


COND = {"default": {"material": "A106-B", "schedule": "40",
                    "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 20,
                    "fluid_density": 0.0, "insulation_mm": 0.0}}


def _cantilever_pcf(length=2000.0):
    return f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-1
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {length} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
"""


def test_cantilever():
    """A single beam under its own weight deflects wL^4/(8EI)."""
    model, report = analyse(_cantilever_pcf(2000.0), COND)
    el = model.elements[0]
    sec = el.sec
    w = sec.A * 1e-6 * pt.MATERIALS["A106-B"]["rho"] * 9.80665 / 1000.0
    E = pt.MATERIALS["A106-B"]["E"] / 1e6
    L = 2000.0
    exact = w * L ** 4 / (8.0 * E * sec.I)
    got = abs(report["node_displacements"][1]["sustained_mm"][2])
    assert abs(got - exact) / exact < 0.01, (got, exact)
    return f"cantilever deflection {got:.4f} mm vs exact {exact:.4f} mm"


def test_equilibrium():
    """Vertical reactions balance the applied weight."""
    model, report = analyse(_cantilever_pcf(3000.0), COND)
    eq = report["equilibrium"]
    scale = max(abs(eq["total_weight_N"]), 1.0)
    assert abs(eq["residual_N"]) / scale < 1e-6, eq
    return (f"weight {eq['total_weight_N']:.1f} N, reactions "
            f"{eq['sum_vertical_reaction_N']:.1f} N")


def test_thermal_expansion():
    """A free-standing riser moves by alpha*dT*L."""
    text = """UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-2
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT 0 0 3000 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
"""
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 120,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    model, report = analyse(text, cond)
    # carbon steel grows by its expansion table (mm/m), not a constant alpha
    exact = pt.thermal_strain("A106-B", 20, 120) * 3000.0
    got = report["node_displacements"][1]["thermal_mm"][2]
    assert abs(got - exact) / exact < 0.02, (got, exact)
    return f"thermal tip movement {got:.3f} mm vs strain*L {exact:.3f} mm"


def test_sample_elbow():
    """The sample L-bend runs, intensifies at the elbow and stays in code."""
    with open("stress/samples/L-bend.pcf", encoding="utf-8") as fp:
        text = fp.read()
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 1.9, "t1_c": 20, "t2_c": 150,
                        "fluid_density": 1000, "insulation_mm": 50,
                        "insulation_density": 200}}
    model, report = analyse(text, cond)
    sifs = [e["sif"] for e in report["elements"] if e["type"] == "ELBOW"]
    assert sifs and all(i > 1.0 for i in sifs), sifs
    assert len(report["support_schedule"]) == 3, report["support_schedule"]
    assert report["stress_results"]["expansion_stress"]["max_value"] > 0
    return (f"{len(report['elements'])} elements, elbow SIF {sifs[0]:.2f}, "
            f"SL {report['stress_results']['sustained_stress']['max_value']:.2f} MPa, "
            f"SE {report['stress_results']['expansion_stress']['max_value']:.2f} MPa")


def test_propped_cantilever():
    """Fixed base + roller at the tip under UDL: R_tip = 3wL/8, R_base = 5wL/8.

    This checks the multi-element support path (a support split into the run)
    against a textbook redundant-beam solution.
    """
    L = 3000.0
    text = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-3
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS {L} 0 0 100
    SKEY REST
"""
    model, report = analyse(text, COND)
    sec = model.elements[0].sec
    w = sec.A * 1e-6 * pt.MATERIALS["A106-B"]["rho"] * 9.80665 / 1000.0
    tip = next(s for s in report["support_schedule"] if s["skey"] == "REST")
    base = next(s for s in report["support_schedule"] if s["skey"] == "ANCH")
    exact_tip = 3.0 * w * L / 8.0
    exact_base = 5.0 * w * L / 8.0
    got_tip = tip["sustained_N"][2]
    got_base = base["sustained_N"][2]
    assert abs(got_tip - exact_tip) / exact_tip < 0.01, (got_tip, exact_tip)
    assert abs(got_base - exact_base) / exact_base < 0.01, (got_base, exact_base)
    return (f"propped cantilever: roller {got_tip:.2f} N vs 3wL/8 "
            f"{exact_tip:.2f} N, base {got_base:.2f} N vs 5wL/8 {exact_base:.2f} N")


def test_gap_contact():
    """A gapped restraint is free up to its gap, then rigidly stopped.

    Horizontal stop: the pipe grows freely until the stop is reached, then it
    is held there. Vertical shoe with a gap: sag is limited to the gap and the
    reaction is compressive (a shoe only pushes up).
    """
    alpha = pt.MATERIALS["A106-B"]["alpha"]
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 110,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    hot = dict(cond["default"], t2_c=300)
    axial = """UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-4
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT 3000 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS 3000 0 0 100
    SKEY GUID
    SUPPORT-DIRECTION X
    GAP 5.000
"""
    _, rep = analyse(axial, cond)
    free = rep["node_displacements"][1]["thermal_mm"][0]
    exact = pt.thermal_strain("A106-B", 20, 110) * 3000.0
    assert abs(free - exact) / exact < 0.01, (free, exact)
    assert next(s for s in rep["support_schedule"] if s["type"] == "X"
                )["gaps"]["X"]["state"] == "open"

    _, rep2 = analyse(axial, {"default": hot})
    held = rep2["node_displacements"][1]["thermal_mm"][0]
    assert abs(held - 5.0) < 0.01, held
    guide = next(s for s in rep2["support_schedule"] if s["type"] == "X")
    assert guide["gaps"]["X"]["state"] == "closed", guide
    assert guide["thermal_N"][0] < 0.0, guide      # pushes back against growth

    # vertical: the shoe lets the pipe settle one gap width, no more
    L = 4000.0
    vertical = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-5
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS {L} 0 0 100
    SKEY SHOE
    GAP 3.000
"""
    _, rep3 = analyse(vertical, cond)
    settle = rep3["node_displacements"][-1]["sustained_mm"][2]
    assert abs(settle + 3.0) < 0.01, settle
    shoe = next(s for s in rep3["support_schedule"] if s["type"] == "Z")
    assert shoe["gaps"]["Z"]["state"] == "closed" and shoe["sustained_N"][2] > 0
    return (f"axial growth {free:.2f} mm < 5 mm free, {held:.2f} mm when the "
            f"stop closes; shoe settles {settle:.2f} mm on a 3 mm gap")


def test_friction():
    """A sliding shoe at Mu holds back F*L/(E*A) of the thermal movement."""
    L = 3000.0
    text = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-6
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
"""
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 120,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    anchor = {"at": [0, 0, 0], "type": "ANCHOR"}
    mu = 0.30
    model, plain = analyse(text, cond, supports=[anchor, {"at": [L, 0, 0],
                                                          "type": "SHOE"}])
    _, friction = analyse(text, cond, supports=[
        anchor, {"at": [L, 0, 0], "type": "SHOE", "mu": mu}])

    free = plain["node_displacements"][1]["thermal_mm"][0]
    held = friction["node_displacements"][1]["thermal_mm"][0]
    shoe = next(s for s in friction["support_schedule"] if s["type"] == "Z")
    normal = shoe["sustained_N"][2]
    assert normal > 0.0 and abs(shoe["friction_N"] - mu * normal) < 0.05, shoe

    sec = model.elements[0].sec
    E = pt.MATERIALS["A106-B"]["E"] / 1e6
    expected = mu * normal * L / (E * sec.A)
    assert held < free, (held, free)
    assert abs((free - held) - expected) / expected < 1e-3, (free - held, expected)
    return (f"Mu*N {shoe['friction_N']:.1f} N on {normal:.1f} N holds back "
            f"{free - held:.6f} mm of {free:.3f} mm thermal growth")


def test_component_weight():
    """A valve weight in the PCF is carried, half at each end."""
    text = """UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-7
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT 1500 0 0 100 BW
VALVE
    END-POINT 1500 0 0 100 BW
    END-POINT 2000 0 0 100 BW
    WEIGHT 100.00
    SKEY VALV
PIPE
    END-POINT 2000 0 0 100 BW
    END-POINT 3000 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS 3000 0 0 100
    SKEY SHOE
"""
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 20,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    plain = text.replace("    WEIGHT 100.00\n", "")
    _, without = analyse(plain, cond)
    model, with_valve = analyse(text, cond)
    added = with_valve["equilibrium"]["total_weight_N"] - \
        without["equilibrium"]["total_weight_N"]
    exact = 100.0 * 9.80665
    assert abs(added - exact) < 0.5, (added, exact)
    valve = next(e for e in model.elements if e.weight_kg)
    assert abs(valve.weight_kg - 100.0) < 1e-6, valve.weight_kg
    return (f"valve weight adds {added:.1f} N of {exact:.1f} N to the "
            f"reactions")


def test_occasional():
    """Wind load: OCC = SL + wind stress against 1.33 Sh, and it scales."""
    L = 4000.0
    text = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-8
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS {L} 0 0 100
    SKEY SHOE
"""
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 20,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    wind = 300.0
    model, rep = analyse(text, {"default": dict(cond["default"],
                                                wind_n_m2=wind)})
    cases = {c["case"]: c for c in rep["occasional_cases"]}
    assert len(cases) == 4, cases.keys()
    sus = rep["stress_results"]["sustained_stress"]["max_value"]
    occ = rep["stress_results"]["occasional_stress"]
    assert abs(occ["allowable"] - 1.33 * rep["elements"][0]["ends"][0]["Sh"]
               ) < 0.01, occ["allowable"]
    # wind along the run axis bends nothing: X on an X-run, Z across it
    assert abs(cases["OCC Wind(+X)"]["max_value"] - sus) < 1e-6, cases

    # per-axis input (CAESAR's separate load vectors): with Z only, the X cases
    # disappear and the Z cases match the isotropic run
    _m, rep_z = analyse(text, {"default": dict(cond["default"], wind_n_m2=0.0,
                                              wind_z_n_m2=wind)})
    cases_z = {c["case"]: c for c in rep_z["occasional_cases"]}
    assert set(cases_z) == {"OCC Wind(+Z)", "OCC Wind(-Z)"}, cases_z.keys()
    for key, row in cases_z.items():
        assert abs(row["max_value"] - cases[key]["max_value"]) < 1e-6, (key, row)

    # OCC = SL + the stress of the wind case alone (CAESAR L23 = L14 + L15).
    # CAESAR's Z is horizontal (our PCF Y). Weight sits on the propped
    # cantilever (M = wL^2/8 at the anchor), but a shoe gives no lateral hold,
    # so horizontal wind bends a plain cantilever: M = qL^2/2.
    sec = model.elements[0].sec
    w = sec.A * 1e-6 * pt.MATERIALS["A106-B"]["rho"] * 9.80665 / 1000.0
    q = wind * sec.od / 1e6
    expected = sus * (1.0 + 4.0 * q / w)
    got = cases["OCC Wind(-Z)" if cases["OCC Wind(-Z)"]["max_value"] >
                cases["OCC Wind(+Z)"]["max_value"] else
                "OCC Wind(+Z)"]["max_value"]
    assert abs(got - expected) / expected < 0.02, (got, expected)
    return (f"OCC {got:.2f} MPa vs SL {sus:.2f} + wind moment "
            f"{expected:.2f} MPa, allow 1.33*Sh")


class Skip(Exception):
    """A test whose external fixture is absent, reported as skipped."""


def test_third_party_pcf():
    """A real third-party PCF (BEND/TEE/OLET/reducer, bore-less centres) loads."""
    # the reference repository may sit at the root or under 기존sw참고/
    for path in ("pipingtoolset-claude-main/tests/golden/demo-line.pcf",
                 "기존sw참고/pipingtoolset-claude-main/tests/golden/demo-line.pcf"):
        if os.path.isfile(path):
            break
    else:
        raise Skip("reference PCF not present (기존sw참고/pipingtoolset-claude-main)")
    with open(path, encoding="utf-8", errors="replace") as fp:
        text = fp.read()
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 1.5, "t1_c": 20, "t2_c": 150,
                        "fluid_density": 1000, "insulation_mm": 0}}
    model, report = analyse(text, cond)
    eq = report["equilibrium"]
    assert abs(eq["residual_N"]) < 1.0, eq
    assert not report["warnings"], report["warnings"]
    tees = [e for e in report["elements"] if e["type"] == "TEE"]
    assert len(tees) == 3, [e["type"] for e in report["elements"]]
    return (f"{len(report['elements'])} elements, weight "
            f"{eq['total_weight_N']:.0f} N, residual {eq['residual_N']:.3f} N")


def test_spring():
    """A tip spring carries the cantilever: delta = (wL^4/8EI - F0 L^3/3EI)
    / (1 + k L^3 / 3EI)."""
    L = 2000.0
    text = _cantilever_pcf(L)
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 0.0, "t1_c": 20, "t2_c": 20,
                        "fluid_density": 0.0, "insulation_mm": 0.0}}
    sec = analyse(text, cond)[0].elements[0].sec
    w = sec.A * 1e-6 * pt.MATERIALS["A106-B"]["rho"] * 9.80665 / 1000.0
    E = pt.MATERIALS["A106-B"]["E"] / 1e6

    k, cold = 20.0, 300.0
    base = [{"at": [0, 0, 0], "type": "ANCHOR"}]
    _, rep = analyse(text, cond, supports=base + [
        {"at": [L, 0, 0], "type": "SPRING", "k": k, "cold": cold}])
    got = abs(rep["node_displacements"][1]["sustained_mm"][2])
    # exact is positive downwards; the report's Z displacement is positive up
    exact = ((w * L ** 4 / (8 * E * sec.I) - cold * L ** 3 / (3 * E * sec.I))
             / (1 + k * L ** 3 / (3 * E * sec.I)))
    assert abs(got + exact) < 0.02 * abs(exact), (got, exact)

    # a very stiff spring must reproduce the rigid rest
    _, rep2 = analyse(text, cond, supports=base + [
        {"at": [L, 0, 0], "type": "SPRING", "k": 1e6, "cold": 0.0}])
    assert abs(rep2["node_displacements"][1]["sustained_mm"][2]) < 1e-3

    # without a rate it is held rigid, and that is reported
    _, rep3 = analyse(text, cond, supports=base + [
        {"at": [L, 0, 0], "type": "SPRING"}])
    assert any("positive stiffness" in w for w in rep3["warnings"]), rep3["warnings"]
    # ... and it really is held rigid, not left free
    assert abs(rep3["node_displacements"][1]["sustained_mm"][2]) < 1e-3

    sus = [s for s in rep["support_schedule"] if s["type"] == "SPRING"][0]
    f_spring = sus["spring_sustained_N"]
    assert abs(f_spring - (cold - k * rep["node_displacements"][1]
                           ["sustained_mm"][2])) < 1.0, f_spring
    return (f"tip delta {got:.3f} mm vs exact {-exact:.3f} mm, "
            f"spring force {f_spring:.1f} N of {cold:.0f} N cold")


def test_spring_editing():
    """Editing a PCF spring to a rigid rest must stop reporting a spring, and
    travel must be the installed-to-operating movement, not the thermal part."""
    text = """UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-1
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT 12000 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS 6000 0 0 100
    SKEY HG
    SPRING-RATE 30
    COLD-LOAD 5000
"""
    cond = {"default": {"material": "A106-B", "schedule": "40",
                        "pressure_mpa": 1.9, "t1_c": 20, "t2_c": 150,
                        "fluid_density": 0.0}}
    model, rep = analyse(text, cond)
    sp = [s for s in rep["support_schedule"] if s.get("spring")]
    assert len(sp) == 1, rep["support_schedule"]
    sp = sp[0]
    disp = {d["node"]: d for d in rep["node_displacements"]}[sp["node"]]
    uz_w = disp["sustained_mm"][2]
    uz_t = disp["thermal_mm"][2]
    assert abs(sp["spring_travel_mm"] - (uz_w + uz_t)) < 0.05, sp
    assert abs(sp["spring_settle_mm"] - uz_w) < 0.05, sp
    assert abs(sp["spring_thermal_mm"] - uz_t) < 0.05, sp
    assert abs(sp["spring_sustained_N"]
               - (sp["spring_cold_N"] - sp["spring_k_N_mm"] * uz_w)) < 1.0, sp

    # the editor turns that same node into a rigid vertical rest
    rigid = analyse(text, cond, supports=[{"at": [0, 0, 0], "type": "ANCHOR"},
                                          {"at": [6000, 0, 0], "type": "Z"}])[1]
    assert not any(s.get("spring") for s in rigid["support_schedule"]), \
        "a rigid rest is still reported as a spring"
    z = [s for s in rigid["support_schedule"] if s["type"] == "Z"]
    assert len(z) == 1 and abs(z[0]["vertical_operating_N"]) > 100.0, z

    # a zero or negative rate is refused, reported, and held rigid
    bad = analyse(text, cond, supports=[{"at": [0, 0, 0], "type": "ANCHOR"},
                                        {"at": [6000, 0, 0], "type": "SPRING",
                                         "k": 0.0, "cold": 1000}])[1]
    assert not any(s.get("spring") for s in bad["support_schedule"])
    assert any("positive stiffness" in w for w in bad["warnings"]), bad["warnings"]
    zb = [s for s in bad["support_schedule"] if s["type"] == "SPRING"][0]
    assert abs(zb["vertical_operating_N"]
               - z[0]["vertical_operating_N"]) < 1.0, (zb, z[0])

    # addressing the spring by node name must keep its rate too
    by_node = analyse(text, cond, supports=[{"node": "N1", "type": "ANCHOR"},
                                            {"node": "N3", "type": "SPRING",
                                             "k": 40, "cold": 4000}])[1]
    spn = [s for s in by_node["support_schedule"] if s.get("spring")]
    assert spn and abs(spn[0]["spring_k_N_mm"] - 40) < 1e-6, spn

    # a spring on an anchored node cannot move: ignored, no double count
    anchors = [{"at": [0, 0, 0], "type": "ANCHOR"},
               {"at": [6000, 0, 0], "type": "ANCHOR"}]
    ref = analyse(text, cond, supports=anchors)[1]
    both = analyse(text, cond, supports=anchors + [
        {"at": [6000, 0, 0], "type": "SPRING", "k": 30, "cold": 5000}])[1]
    assert not any(s.get("spring") for s in both["support_schedule"])
    assert any("ignored" in w for w in both["warnings"]), both["warnings"]

    def vertical(report):
        return [s for s in report["support_schedule"]
                if s["node"] == "N3"][0]["vertical_operating_N"]
    assert abs(vertical(both) - vertical(ref)) < 1.0, (vertical(both), vertical(ref))

    return (f"travel {sp['spring_travel_mm']:.2f} mm = settle {uz_w:.2f} "
            f"+ thermal {uz_t:.2f}; rigid conversion, k<=0, node-name and "
            f"anchored-spring cases all correct")


def test_materials():
    """Material rows: interpolation, provenance and fail-closed ranges."""
    from . import pipe_tables as t

    assert "B31.3" in t.EDITION, t.EDITION
    assert len(t.MATERIAL_KEYS) >= 10, t.MATERIAL_KEYS

    a106_150 = t.allowable("A106-B", 150.0)
    assert abs(a106_150 - 138.0) < 0.5, a106_150

    # the carbon row is shared by four specs and is now in MPa/SI columns
    for key in ("A106-B", "A53-B", "A333-6", "API-5L-B"):
        assert abs(t.allowable(key, 575.0) - 9.40) < 0.02, key
        assert abs(t.allowable(key, 400.0) - 95.1) < 0.02, key
        assert t.MATERIALS[key]["S_max_c"] == 593, key

    # API 5L X42/X52 now carry temperature columns up to their 260 degC limit
    assert abs(t.allowable("API-5L-X42", 250.0) - 138.0) < 0.1
    assert abs(t.allowable("API-5L-X52", 250.0) - 153.0) < 0.1
    # the 300 degC column is tabulated, so 260 degC interpolates between it
    # and 250 degC instead of stopping at the last column
    assert abs(t.allowable("API-5L-X42", 260.0) - 136.8) < 0.1

    # P11: 15.7 ksi at 316 degC, 16.2 ksi at 260 degC
    p11_300 = t.allowable("A335-P11", 300.0)
    assert abs(p11_300 - 109.2) < 1.0, p11_300

    # 2024 Table A-1 SI rows, checked against the code page
    p22_300 = t.allowable("A335-P22", 300.0)
    assert abs(p22_300 - 124.0) < 0.1, p22_300

    tp316_20 = t.allowable("A312-TP316", 20.0)
    assert abs(tp316_20 - 138.0) < 0.1, tp316_20   # 20.0 ksi, matches 302.3.2

    tp316l_600 = t.allowable("A312-TP316L", 600.0)
    assert abs(tp316l_600 - 77.9) < 0.05, tp316l_600

    tp304_300 = t.allowable("A312-TP304", 300.0)
    assert abs(tp304_300 - 116.0) < 0.1, tp304_300

    # A53 Grade A transcribed from the CAESAR listing of the reference lines
    a53a_cold = t.allowable("A53-A", 20.0)
    a53a_300 = t.allowable("A53-A", 300.0)
    assert abs(a53a_cold - 110.3) < 0.1, a53a_cold     # Sc 1,125 kgf/sq.cm
    assert abs(a53a_300 - 106.9) < 0.1, a53a_300       # Sh2 1,090 kgf/sq.cm
    assert abs(t.material("A53-A")["rho"] - 7833) < 1, t.material("A53-A")["rho"]

    # every row must be monotonic non-increasing in temperature
    for key in t.MATERIAL_KEYS:
        pts = t.MATERIALS[key]["S"]
        for (t1, s1), (t2, s2) in zip(pts, pts[1:]):
            assert t2 > t1, (key, t1, t2)
            assert s2 <= s1 + 1e-9, (key, t1, s1, t2, s2)

    # Above the code's Max. Temp. the engine must refuse, not extrapolate
    try:
        t.allowable("API-5L-X52", 270.0)
    except t.AllowableRangeError as exc:
        assert "materials.json" in str(exc)
    else:
        raise AssertionError("API-5L-X52 answered above its 260 degC limit")

    try:
        t.allowable("A312-TP316", 830.0)
    except t.AllowableRangeError:
        pass
    else:
        raise AssertionError("TP316 answered above its 816 degC limit")

    try:
        t.allowable("A999-Z", 20.0)
    except ValueError as exc:
        assert "A106-B" in str(exc)
    else:
        raise AssertionError("unknown material was accepted")

    return (f"{len(t.MATERIAL_KEYS)} materials, edition {t.EDITION}, "
            f"A106-B@150C {a106_150:.1f} MPa, P11@300C {p11_300:.1f} MPa, "
            f"P22@300C {p22_300:.1f} MPa, TP316cold {tp316_20:.1f} MPa, "
            f"X52@250C {t.allowable('API-5L-X52', 250):.0f} MPa")


def _riser_pcf(rest):
    """Anchored riser, then a horizontal run on two vertical rests."""
    return f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-9
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT 0 0 3000 100 BW
PIPE
    END-POINT 0 0 3000 100 BW
    END-POINT 2000 0 3000 100 BW
PIPE
    END-POINT 2000 0 3000 100 BW
    END-POINT 6000 0 3000 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
SUPPORT
    CO-ORDS 2000 0 3000 100
    SKEY {rest}
SUPPORT
    CO-ORDS 6000 0 3000 100
    SKEY {rest}
"""


def test_liftoff():
    """A shoe only pushes up: when the riser grows, the run lifts off it
    (CAESAR +Y), where a U-bolt would have to pull the pipe down."""
    cond = {"default": dict(COND["default"], t2_c=250)}
    _m, shoe = analyse(_riser_pcf("SHOE"), cond)
    _m, ubolt = analyse(_riser_pcf("U-BOLT"), cond)

    def vertical_op(rep):
        return {tuple(s["position_mm"]): s["operating_N"][2]
                for s in rep["support_schedule"] if "Z" in s["type"]}

    held = vertical_op(ubolt)
    rest = vertical_op(shoe)
    pulled = [k for k, v in held.items() if v < -1.0]
    assert pulled, ("the riser should pull the run down at a U-bolt", held)
    lifted = shoe["support_model"]["lifted_ope"]
    assert lifted, shoe["support_model"]
    for key in pulled:
        assert abs(rest[key]) < 1e-3, (key, rest[key])   # lifted: no load
    assert all(v > -1e-3 for v in rest.values()), rest
    # sustained (no heat) keeps every shoe seated
    assert not shoe["support_model"]["lifted_sus"], shoe["support_model"]
    return (f"U-bolt pulls {min(held.values()):.0f} N in OPE; the shoe "
            f"lifts off instead ({', '.join(lifted)}) with 0 N")


def test_expansion_table():
    """A total-expansion table (mm/m) replaces the constant alpha."""
    e250 = pt.thermal_strain("A53-A", 21.1, 250) * 1000.0
    e300 = pt.thermal_strain("A53-A", 21.1, 300) * 1000.0
    assert abs(e250 - 2.989) < 1e-6 and abs(e300 - 3.697) < 1e-6, (e250, e300)
    mid = pt.thermal_strain("A53-A", 250, 275) * 1000.0
    assert abs(mid - (3.697 - 2.989) / 2) < 1e-6, mid
    # P-No. 1 rows without a table of their own take the carbon steel curve;
    # other materials keep their constant alpha
    a106 = pt.thermal_strain("A106-B", 21.1, 250) * 1000.0
    assert abs(a106 - 2.989) < 1e-6, a106
    ss = pt.thermal_strain("A312-TP304", 20, 150)
    assert abs(ss - pt.MATERIALS["A312-TP304"]["alpha"] * 130) < 1e-12, ss
    return f"A53-A 21->250 C {e250:.3f} mm/m, ->300 C {e300:.3f} mm/m"


def test_imposed_movement():
    """An anchor that moves with its vessel (CAESAR D1) loads the line in OPE
    only: a guided run whose anchor shifts d sideways carries 3EId/L^2."""
    L, d = 4000.0, 5.0
    text = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-10
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
    DISPLACEMENT 0 {d} 0
SUPPORT
    CO-ORDS {L} 0 0 100
    SKEY GUID
"""
    model, rep = analyse(text, COND)
    sec = model.elements[0].sec
    E = pt.MATERIALS["A106-B"]["E"] / 1e6
    expected = 3.0 * E * sec.I * d / L ** 2 / sec.Z
    got = rep["stress_results"]["expansion_stress"]["max_value"]
    assert abs(got - expected) / expected < 0.01, (got, expected)
    tip = rep["node_displacements"][0]
    assert abs(tip["thermal_mm"][1] - d) < 1e-9 and tip["sustained_mm"][1] == 0
    return f"SE {got:.2f} MPa vs 3EId/(L^2 Z) {expected:.2f} MPa"


def test_allowable():
    """B31.3 302.3.5(d): f never above fm (1.2 for carbon steel <= 371 C),
    f = 6 N^-0.2 from cycles, eq.(1b) SA = f[1.25(Sc+Sh) - SL] per end."""
    base = dict(COND["default"], t2_c=150)
    _m, hi = analyse(_cantilever_pcf(), {"default": dict(base, f_factor=1.5)})
    assert hi["elements"][0]["f_factor"] == 1.2, hi["elements"][0]["f_factor"]
    assert any("exceeds the B31.3" in w for w in hi["warnings"]), hi["warnings"]
    _m, cyc = analyse(_cantilever_pcf(), {"default": dict(base, cycles=1e5)})
    f_cyc = cyc["elements"][0]["f_factor"]
    assert abs(f_cyc - 6.0 * 1e5 ** -0.2) < 1e-9, f_cyc
    _m, lib = analyse(_cantilever_pcf(), {"default": base})
    _m, plain = analyse(_cantilever_pcf(),
                        {"default": dict(base, liberal_allowable=False)})
    end = lib["elements"][0]["ends"][0]
    want = 1.25 * (end["Sc"] + end["Sh"]) - end["SL"]
    assert end["SA_eq"] == "1b" and abs(end["SA"] - want) < 1e-9, end
    end1 = plain["elements"][0]["ends"][0]
    assert end1["SA_eq"] == "1a" and abs(
        end1["SA"] - (1.25 * end1["Sc"] + 0.25 * end1["Sh"])) < 1e-9, end1
    # SL basis: A (installed, default) vs option B (also the operating state
    # with the lifted shoe removed, larger governs)
    hot = {"default": dict(COND["default"], t2_c=250)}
    _m, a = analyse(_riser_pcf("SHOE"), hot)
    _m, b = analyse(_riser_pcf("SHOE"),
                    {"default": dict(hot["default"], sl_support_state="both")})
    sl_a = a["stress_results"]["sustained_stress"]["max_value"]
    sl_b = b["stress_results"]["sustained_stress"]["max_value"]
    assert b["support_model"]["lifted_ope"] and sl_b > sl_a * 1.05, (sl_a, sl_b)
    for e in a["elements"]:
        for x in e["ends"]:
            assert abs(x["SL"] - x["SL_installed"]) < 1e-12, x
    return (f"f 1.5 -> {hi['elements'][0]['f_factor']:g} (fm), N=1e5 -> "
            f"{f_cyc:.3f}; SL A {sl_a:.1f} / B {sl_b:.1f} MPa; SA eq.1b {end['SA']:.1f} vs eq.1a {end1['SA']:.1f} MPa")


def test_pcf_roundtrip():
    """Saving a model as PCF and reading it back gives the same analysis:
    elbows (radius, plane), valves with weight, wall, shoes, gaps, friction
    and the nozzle movement all survive (stress/samples/HOS-80A)."""
    import json
    from . import model as mdl
    from .analysis import analyse_model
    here = os.path.join(os.path.dirname(__file__), "samples")
    with open(os.path.join(here, "HOS-80A.pcf"), encoding="utf-8") as fp:
        text = fp.read()
    with open(os.path.join(here, "caesar-80A.conditions.json"),
              encoding="utf-8") as fp:
        cond = json.load(fp)["lines"]
    a = mdl.build(text, cond)
    specs = []
    for n in a.nodes:
        for kind, label in n.restraints:
            s = {"at": list(n.pos), "type": mdl.support_code(kind),
                 "label": label}
            if n.gap.get(kind):
                s["gap"] = n.gap[kind]
            if n.mu:
                s["mu"] = n.mu
            if kind == "Z" and n.liftoff is not None:
                s["one_sided"] = bool(n.liftoff)
            if n.disp:
                s["disp"] = list(n.disp)
            specs.append(s)
    b = mdl.build(mdl.to_pcf(a, specs, project="RT"), cond)
    _m, ra = analyse_model(mdl.build(text, cond), cond)
    _m, rb = analyse_model(b, cond)
    for key in ("sustained_stress", "expansion_stress", "occasional_stress"):
        va = ra["stress_results"][key]["max_value"]
        vb = rb["stress_results"][key]["max_value"]
        assert abs(va - vb) <= 1e-6 * max(1.0, va), (key, va, vb)
    kinds = sorted(e.kind for e in a.elements)
    assert kinds == sorted(e.kind for e in b.elements)
    return (f"{len(b.elements)} elements, SE "
            f"{rb['stress_results']['expansion_stress']['max_value']:.2f} MPa "
            f"identical after PCF save/reload")


def test_legend_supports():
    """Stress-isometric legend types: 3-way, constant spring, snubber, sway
    brace, one-directional stopper and guide+rest behave as their symbols
    say."""
    from . import model as mdl
    L = 3000.0
    base = """UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-11
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
""".format(L=L)

    def run(skey, extra="", **cond):
        text = base + (f"SUPPORT\n    CO-ORDS {L} 0 0 100\n    SKEY {skey}\n"
                       + extra if skey else "")
        c = {"default": dict(COND["default"], **cond)}
        return analyse(text, c)

    tip = lambda rep, case="sustained_mm": rep["node_displacements"][1][case]
    # 3-WAY: no tip translation under weight
    m3, r3 = run("3-WAY")
    assert sorted(k for k, _ in m3.nodes[1].restraints) == ["X", "Y", "Z"]
    assert max(abs(v) for v in tip(r3)) < 1e-9, tip(r3)
    # constant spring: holds the propped-cantilever load 3wL/8, same hot/cold
    mc, rc = run("CONSTANT-SPRING", t2_c=200)
    w = mc.elements[0].sec.A * 1e-6 * pt.MATERIALS["A106-B"]["rho"] \
        * 9.80665 / 1000.0
    sup = next(s for s in rc["support_schedule"] if "constant_N" in s)
    assert abs(sup["constant_N"] - 3 * w * L / 8) / (3 * w * L / 8) < 0.01, sup
    assert abs(tip(rc)[2]) < 1e-6, tip(rc)
    assert abs(rc["equilibrium"]["residual_N"]) < 1.0, rc["equilibrium"]
    # snubber: free statically, locks under wind (Z here = PCF Y, lateral)
    _m, free = run(None, wind_n_m2=0.0, wind_z_n_m2=500.0)
    _m, sn = run("SNUBBER", wind_n_m2=0.0, wind_z_n_m2=500.0)
    s_free = free["stress_results"]["sustained_stress"]["max_value"]
    assert abs(sn["stress_results"]["sustained_stress"]["max_value"]
               - s_free) < 1e-6
    o_free = free["stress_results"]["occasional_stress"]["max_value"]
    o_sn = sn["stress_results"]["occasional_stress"]["max_value"]
    # OCC = SL + wind part: the snubber props the tip, the wind moment at the
    # anchor drops from qL^2/2 to qL^2/8
    assert (o_sn - s_free) < 0.3 * (o_free - s_free), (o_sn, o_free, s_free)
    # sway brace: a lateral spring, between free and locked
    _m, sw = run("SWAY-BRACE", wind_n_m2=0.0, wind_z_n_m2=500.0)
    o_sw = sw["stress_results"]["occasional_stress"]["max_value"]
    assert o_sn < o_sw < o_free, (o_sn, o_sw, o_free)
    # one-directional stopper at the far end: growth goes +X, so it is free;
    # cooling (t2 below t1) pulls the end -X onto the stopper
    _m, hot = run("ONE-DIR-STOPPER", t1_c=20, t2_c=150)
    assert tip(hot, "thermal_mm")[0] > 1.0, tip(hot, "thermal_mm")
    _m, cold = run("ONE-DIR-STOPPER", t1_c=150, t2_c=20)
    assert abs(tip(cold, "thermal_mm")[0]) < 1e-6, tip(cold, "thermal_mm")
    # guide + rest: lateral held, vertical one-sided
    mg, _r = run("GUIDE-REST")
    assert sorted(k for k, _ in mg.nodes[1].restraints) == ["LATERAL", "Z"]
    assert mg.nodes[1].liftoff is True
    return (f"constant {sup['constant_N']:.0f} N = 3wL/8; OCC wind "
            f"free {o_free:.1f} > sway {o_sw:.1f} > snubber {o_sn:.1f} MPa")


def test_caesar_split():
    """A CAESAR report holding two lines (supply + return) splits into one
    PCF per line: every element and support lands in exactly one, and the
    weights add up to the combined model."""
    import json
    import tempfile
    from . import caesar_import as ci
    from . import model as mdl
    pdf = os.path.join("STRESS해석 샘플",
                       "1.1 배관응력해석레포트 Hot Oil S&R-80A STRESS REPORT.pdf")
    if not os.path.isfile(pdf):
        raise Skip("Hot Oil S&R report not present")
    try:
        text = ci.read_text(pdf)
    except ImportError:
        raise Skip("PyMuPDF not installed")
    parsed = ci.parse_listing(text)
    with tempfile.TemporaryDirectory() as tmp:
        out = ci.write_split(text, parsed, tmp)
        assert set(out) == {"HOS-80A-T01-001A-AC1", "HOR-80A-T01-001A-AC1"}
        assert sum(n for _p, n, _m, _w in out.values()) == \
            len(parsed["elements"])
        weight = supports = 0
        for path, _n, _m, _w in out.values():
            with open(path, encoding="utf-8") as fp:
                txt = fp.read()
            with open(path[:-4] + ".conditions.json", encoding="utf-8") as fp:
                cond = json.load(fp)["lines"]
            _mdl, rep = analyse(txt, cond)
            weight += rep["equilibrium"].get("total_weight_N",
                                             rep["equilibrium"].get("weight_N"))
            supports += txt.count("\nSUPPORT")
        whole, _w = ci.to_pcf(parsed, "ALL")
        cond, _n = ci.conditions(parsed)
        _mdl, rep = analyse(whole, {"default": cond})
        w_all = rep["equilibrium"].get("total_weight_N",
                                       rep["equilibrium"].get("weight_N"))
        assert abs(weight - w_all) < 0.5, (weight, w_all)
        assert supports == whole.count("\nSUPPORT"), supports
    return (f"2 lines, {len(parsed['elements'])} elements, weight "
            f"{weight:.0f} N = combined {w_all:.0f} N")


def test_optimizer_progress():
    """Auto placement reports progress against its estimate, stops on
    request keeping the best set, and a FAIL-area review only adds supports
    near the failures."""
    import math
    from . import model as mdl, optimize as opt
    from .analysis import analyse_model
    L = 12000.0
    text = f"""UNITS-BORE MM
UNITS-CO-ORDS MM
PIPELINE-REFERENCE L-12
PIPE
    END-POINT 0 0 0 100 BW
    END-POINT {L} 0 0 100 BW
SUPPORT
    CO-ORDS 0 0 0 100
    SKEY ANCH
"""
    cond = {"default": dict(COND["default"], fluid_density=1000.0)}
    model = mdl.build(text, cond)
    specs = [{"at": [0, 0, 0], "type": "ANCHOR"}]
    est = opt.estimate_evaluations(model, specs, max_add=3)
    seen = []
    res = opt.optimize(model, cond, specs, max_add=3, disp_limit=0,
                       progress=lambda d, n, t: seen.append((d, n)) or True)
    total = est["full"] + est["screen"]
    assert seen and all(n == total or d > total for d, n in seen[:-1]), seen
    assert res["evaluations"] <= total and not res["stopped"], res
    assert res["score"] < res["before_score"], res
    # stop after 3 analyses: the best set so far comes back, flagged
    res2 = opt.optimize(model, cond, specs, max_add=3, disp_limit=0,
                        progress=lambda d, n, t: d < 3)
    assert res2["stopped"] and res2["evaluations"] == 3, res2
    assert res2["supports"][0]["type"] == "ANCHOR"
    # FAIL area: the cantilever fails near its anchor; new supports stay
    # within the focus radius of the failing points
    _m, rep = analyse_model(mdl.build(text, cond), cond)
    points, n_stress, _n_disp = opt.focus_points(rep, 0)
    assert n_stress > 0, rep["stress_results"]
    res3 = opt.optimize(model, cond, specs, max_add=3, disp_limit=0,
                        focus=points)
    r = opt.focus_radius(model)
    for s in res3["supports"][1:]:
        assert min(math.dist(s["at"], p) for p in points) <= r, s
    return (f"estimate {total} runs, used {res['evaluations']}; stop after "
            f"3 kept the anchor; FAIL-area added {len(res3['supports']) - 1}")


def test_spring_hanger_selection():
    """PVEng sample report: hot 675 lb, travel -0.125 in -> Anvil B-268
    size 8, 150 lb/in, cold 656 lb, load variation 3 %."""
    from . import hangers
    r = hangers.select(675 * hangers.LB, -0.125 * 25.4)
    assert hangers.check_pveng(), r
    assert abs(r["variation"] - 0.0278) < 0.001, r
    dbl = hangers.select(675 * hangers.LB, -60.0)   # past the standard range
    assert dbl["ok"] and dbl["series"] == "DBL", dbl
    big = hangers.select(675 * hangers.LB, -150.0)  # past every series
    assert not big["ok"], big
    return (f"size {r['size']} {r['series']}, "
            f"{r['k_N_mm'] * 25.4 / hangers.LB:.0f} lb/in, cold "
            f"{r['cold_N'] / hangers.LB:.1f} lb, var {r['variation']:.1%}; "
            "60 mm -> double travel, 150 mm -> constant")


def test_mdmt_full_range():
    """A pipe anchored at both ends: the full-range axial anchor load is
    E*A*(strain(t1->hot) - strain(t1->MDMT))."""
    text = _cantilever_pcf(3000.0) + """SUPPORT
    CO-ORDS 3000 0 0 100
    SKEY ANCH
"""
    cond = {"default": dict(COND["default"], t2_c=120.0, t_min_c=-20.0,
                            fluid_density=0.0)}
    model, report = analyse(text, cond)
    sec = model.elements[0].sec
    E = pt.MATERIALS["A106-B"]["E"] / 1e6
    exact = E * sec.A * (pt.thermal_strain("A106-B", 20.0, 120.0)
                         - pt.thermal_strain("A106-B", 20.0, -20.0))
    table = report["nozzle_loads"][0]
    full = next(r["values"] for r in table["rows"]
                if r["case"] == "EXP(full)")
    assert abs(abs(full[0]) - exact) / exact < 0.01, (full, exact)
    assert report["expansion_full_range"]["mdmt_c"] == -20.0
    return (f"full-range anchor FX {abs(full[0]):.0f} N vs exact "
            f"{exact:.0f} N")


TESTS = [test_cantilever, test_equilibrium, test_thermal_expansion,
         test_propped_cantilever, test_sample_elbow, test_third_party_pcf,
         test_spring, test_spring_editing, test_gap_contact, test_friction,
         test_component_weight, test_occasional, test_materials,
         test_liftoff, test_expansion_table, test_imposed_movement,
         test_allowable, test_pcf_roundtrip, test_legend_supports,
         test_caesar_split, test_optimizer_progress,
         test_spring_hanger_selection, test_mdmt_full_range]


def main():
    failed = 0
    for test in TESTS:
        try:
            detail = test()
            print(f"PASS  {test.__name__}: {detail}")
        except Skip as exc:
            print(f"SKIP  {test.__name__}: {exc}")
        except Exception:
            failed += 1
            print(f"FAIL  {test.__name__}")
            traceback.print_exc()
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
