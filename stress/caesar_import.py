"""CAESAR II input listing (report text) -> PCF + line conditions.

A stress report printed from CAESAR II carries its whole model in the
INPUT LISTING: element runs (From/To with DX/DY/DZ), pipe size changes,
bends, rigid items with their weights, restraints, welding tees and the
line data (temperatures, pressure, material, densities, load vectors).
This module rebuilds a PCF from it so the line can be analysed here and
compared with the CAESAR results printed in the same report.

Usage:
    python -m stress.caesar_import report.pdf|listing.txt out.pcf [out.json]

Conventions:
- CAESAR is Y-up, PCF/this program is Z-up: (X, Y, Z)c -> (X, Zc, Yc).
- A bend "at TO end" has its corner at the TO node coordinates; the pipe
  is cut back by R*tan(theta/2) on both legs and an ELBOW written with the
  arc mid point as CENTRE-POINT (the convention of stress/samples).
- A CAESAR bend's TO node sits on the far tangent point, so a restraint on
  it is written there, not at the corner.
- A welding tee (SIF's & TEE's) becomes a TEE record of half-length = OD.
- A WRC nozzle (Nozzle Node / Connecting Node) is joined rigidly to the
  vessel/header node it connects to (nozzle flexibility is not modelled).
"""

import json
import math
import re
import sys

from . import pipe_tables as pt

KGF_CM2_TO_MPA = 0.0980665

_NUM = r"(-?[\d,]*\.?\d+)"


def _f(text):
    return float(text.replace(",", ""))


def read_text(path):
    """Report text: a .pdf through PyMuPDF (layout-sorted), else the file."""
    if path.lower().endswith(".pdf"):
        import pymupdf
        with pymupdf.open(path) as doc:
            return "\n".join(p.get_text("text", sort=True) for p in doc)
    with open(path, encoding="utf-8", errors="replace") as fp:
        return fp.read()


# ---------------------------------------------------------------- parsing
def parse_listing(text):
    """Elements, restraints, tees, nozzles and line data from the listing."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines)
                  if re.match(r"\s*From\s+\d+\s+To\s+\d+", l)), None)
    if start is None:
        raise ValueError("no INPUT LISTING (From/To records) in this text")
    els, restraints, tees, nozzles = [], [], set(), {}
    data = {}
    dia = wall = None
    cur = None
    in_restraints = in_sif = False
    for raw in lines[start:]:
        line = raw.strip()
        if not line:
            continue
        # page breaks repeat a header; it must not end a RESTRAINTS block
        if (re.match(r"(CAESAR II\b|Job::|Licensed To::|INPUT LISTING$|"
                     r"-{20,}$|\d+$)", line)):
            if line.startswith("-"):
                in_restraints = in_sif = False
            continue
        if re.match(r"(MISCELLANEOUS COMPUTED DATA|LOAD CASE REPORT|"
                    r"DISPLACEMENTS REPORT|RESTRAINT SUMMARY)", line):
            break
        m = re.match(r"From\s+(\d+)\s+To\s+(\d+)\s*(.*)", line)
        if m:
            d = [0.0, 0.0, 0.0]
            for axis, val, unit in re.findall(
                    r"D([XYZ])=\s*" + _NUM + r"\s*(mm|m|in|ft)?\.?",
                    m.group(3)):
                scale = {"m": 1000.0, "in": 25.4, "ft": 304.8}.get(unit, 1.0)
                d["XYZ".index(axis)] = _f(val) * scale
            cur = {"from": int(m.group(1)), "to": int(m.group(2)), "d": d,
                   "od": dia, "wall": wall, "bend": None, "rigid": None,
                   "reducer": None}
            els.append(cur)
            in_restraints = in_sif = False
            continue
        if cur is None:
            continue
        m = re.search(r"Dia=\s*" + _NUM + r".*?Wall=\s*" + _NUM, line)
        if m and "Diam2" not in line:
            dia, wall = _f(m.group(1)), _f(m.group(2))
            cur["od"], cur["wall"] = dia, wall
        m = re.search(r"Diam2=\s*" + _NUM + r".*?Wall2=\s*" + _NUM, line)
        if m:
            cur["reducer"] = (_f(m.group(1)), _f(m.group(2)))
            dia, wall = _f(m.group(1)), _f(m.group(2))
        m = re.search(r"Cor=\s*" + _NUM, line)
        if m:
            data.setdefault("corrosion_mm", _f(m.group(1)))
        m = re.search(r"Radius=\s*" + _NUM, line)
        if m:
            cur["bend"] = _f(m.group(1))
        m = re.match(r"RIGID\s+Weight=\s*" + _NUM, line)
        if m:
            cur["rigid"] = _f(m.group(1))
        if line.startswith("RESTRAINTS"):
            in_restraints, in_sif = True, False
            continue
        if line.startswith("SIF") and "TEE" in line.upper():
            in_sif, in_restraints = True, False
            continue
        if re.match(r"[A-Z][A-Z ]+$", line) and not line.startswith("Node"):
            in_restraints = in_sif = False
        m = re.match(r"Node\s+(\d+)\s+(.*)", line)
        if m and in_sif:
            if "TEE" in m.group(2).upper():
                tees.add(int(m.group(1)))
            continue
        if m and in_restraints:
            restraints.append((int(m.group(1)), m.group(2).strip()))
            continue
        m = re.search(r"Nozzle Node\s*=\s*(\d+)\s+Nozzle Connecting Node\s*="
                      r"\s*(\d+)", line)
        if m:
            nozzles[int(m.group(1))] = int(m.group(2))
        _line_data(line, data)
    if not els:
        raise ValueError("no elements parsed")
    return {"elements": els, "restraints": restraints, "tees": tees,
            "nozzles": nozzles, "data": data}


def _line_data(line, data):
    for key, pat in (("T1", r"T1=\s*" + _NUM), ("T2", r"T2=\s*" + _NUM),
                     ("P1", r"P1=\s*" + _NUM), ("Sc", r"Sc=\s*" + _NUM),
                     ("Sh1", r"Sh1=\s*" + _NUM), ("Sh2", r"Sh2=\s*" + _NUM),
                     ("insul", r"Insul Thk=\s*" + _NUM),
                     ("insul_den", r"Insul Den=\s*" + _NUM),
                     ("fluid_den", r"Fluid Den=\s*" + _NUM),
                     ("pipe_den", r"Pipe Den=\s*" + _NUM),
                     ("wind_shape", r"Wind Shape=\s*" + _NUM)):
        m = re.search(pat, line)
        if m and key not in data:
            data[key] = _f(m.group(1))
    m = re.search(r"Mat=\s*\(\d+\)\s*(.+?)\s+E=", line)
    if m and "material_name" not in data:
        data["material_name"] = m.group(1).strip()
    m = re.search(r"(B31\.\d)\s*\((\d{4})\)", line)
    if m and "code" not in data:
        data["code"] = f"{m.group(1)} ({m.group(2)})"
    for k in (1, 2, 3):
        m = re.search(rf"X{k} Dir\s*=\s*{_NUM}.*?Y{k} Dir\s*=\s*{_NUM}"
                      rf".*?Z{k} Dir\s*=\s*{_NUM}", line)
        if m and "g" in line.lower() and f"U{k}" not in data:
            data[f"U{k}"] = tuple(_f(m.group(i)) for i in (1, 2, 3))


# --------------------------------------------------------------- geometry
def _to_pcf_axes(v):
    return (v[0], v[2], v[1])           # CAESAR Y-up -> Z-up


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v] if n > 1e-9 else [0.0, 0.0, 0.0]


def build_geometry(parsed):
    """Node coordinates (PCF axes, mm) and element unit vectors."""
    coords, warnings = {}, []
    els = parsed["elements"]
    for el in els:
        d = _to_pcf_axes(el["d"])
        el["dv"] = d
        el["u"] = _unit(d)
        el["L"] = math.sqrt(sum(c * c for c in d))
    # elements may be listed before the run that reaches their From node:
    # place nodes from whichever end is known, pass after pass
    pending = list(els)
    while pending:
        progress = False
        for el in list(pending):
            a, b, d = el["from"], el["to"], el["dv"]
            for node in (a, b):
                joint = parsed["nozzles"].get(node)
                if node not in coords and joint in coords:
                    coords[node] = coords[joint]   # nozzle joined to header
            if a in coords:
                coords.setdefault(b, tuple(coords[a][k] + d[k]
                                           for k in range(3)))
            elif b in coords:
                coords[a] = tuple(coords[b][k] - d[k] for k in range(3))
            else:
                continue
            pending.remove(el)
            progress = True
        if not progress:
            el = pending[0]
            if coords:
                warnings.append(f"node {el['from']} starts a run that is not "
                                f"connected to the model: placed at 0,0,0")
            coords[el["from"]] = (0.0, 0.0, 0.0)
    return coords, warnings


def _dn(od):
    """PCF bore (DN, mm) for an outside diameter."""
    nps = pt.nps_from_od(od)
    for dn, n in pt.DN_NPS.items():
        if abs(n - nps) < 1e-6:
            return dn
    return round(nps * 25)


def split_lines(parsed, seeds):
    """Assign every element to one line: {line name: set of element indices}.

    seeds: [(line name, start node)], e.g. each line's anchor. A line's main
    run is followed from its seed through bends and straight on through
    tees. Elements left over are branches (a bypass or control-valve station
    between two lines): each belongs to the line its first element leaves
    from, the way CAESAR lists a branch from where it tees off.
    """
    build_geometry(parsed)                 # element directions ("u")
    els = parsed["elements"]
    at = {}
    for i, el in enumerate(els):
        at.setdefault(el["from"], []).append(i)
        at.setdefault(el["to"], []).append(i)

    def away(i, node):
        el = els[i]
        return el["u"] if el["from"] == node else [-x for x in el["u"]]

    owner = {}
    for name, seed in seeds:
        node, came = seed, None
        while True:
            legs = [i for i in at.get(node, []) if i != came and i not in owner]
            if not legs:
                break
            if came is not None and len(legs) > 1:
                # at a tee: carry straight on (most nearly collinear leg)
                inc = [-x for x in away(came, node)]
                legs.sort(key=lambda i: -sum(a * b for a, b in
                                            zip(inc, away(i, node))))
            i = legs[0]
            owner[i] = name
            el = els[i]
            node = el["to"] if el["from"] == node else el["from"]
            came = i
    # branches: whole chains, by the line they leave from
    changed = True
    while changed:
        changed = False
        for i, el in enumerate(els):
            if i in owner:
                continue
            for n in (el["from"], el["to"]):
                src = [owner[k] for k in at.get(n, []) if k in owner]
                if src and (n == el["from"] or len(src) == 1 and
                            not any(k in owner for k in at.get(el["from"], [])
                                    if k != i)):
                    owner[i] = src[0]
                    changed = True
                    break
    for i in range(len(els)):                 # anything unreached: first line
        owner.setdefault(i, seeds[0][0])
    out = {name: set() for name, _ in seeds}
    for i, name in owner.items():
        out[name].add(i)
    return out


def to_pcf(parsed, name="CAESAR", only=None, others=None):
    """PCF text for the parsed listing.

    only: element indices to write (one line of a split model); others:
    {node: line name} where this line meets another one, written as
    END-CONNECTION-PIPELINE records.
    """
    coords, warnings = build_geometry(parsed)
    all_els = parsed["elements"]
    keep = set(range(len(all_els))) if only is None else set(only)
    els = [el for i, el in enumerate(all_els) if i in keep]
    kept = {id(el) for el in els}
    out_of = {}                          # node -> elements leaving it
    into = {}
    for el in all_els:                   # geometry from the whole model
        out_of.setdefault(el["from"], []).append(el)
        into.setdefault(el["to"], []).append(el)

    # bends: corner at the TO node of the element that carries the bend
    bends = {}
    for el in all_els:
        if el["bend"]:
            nxt = [e for e in out_of.get(el["to"], []) if e is not el]
            if not nxt:
                warnings.append(f"bend at node {el['to']} has no outgoing "
                                f"leg: written as straight pipe")
                continue
            u1, u2 = el["u"], nxt[0]["u"]
            cos_t = max(-1.0, min(1.0, sum(u1[k] * u2[k] for k in range(3))))
            theta = math.acos(cos_t)
            if theta < 1e-3:
                continue
            t = el["bend"] * math.tan(theta / 2.0)
            bends[el["to"]] = {"R": el["bend"], "t": t, "in": el,
                               "out": nxt[0], "theta": theta}
    tee_c = {}
    for n in parsed["tees"]:
        conn = into.get(n, []) + out_of.get(n, [])
        if len(conn) >= 3:
            tee_c[n] = max(e["od"] for e in conn if e["od"])   # half length

    def trim(node, el):
        if node in bends and el in (bends[node]["in"], bends[node]["out"]):
            return bends[node]["t"]
        return tee_c.get(node, 0.0)

    def pt_at(node, el, sign):
        """Pipe end at `node` along `el` (sign +1 leaving, -1 arriving)."""
        c = trim(node, el)
        p = coords[node]
        return tuple(p[k] + sign * c * el["u"][k] for k in range(3))

    def ep(p, od, extra="BW"):
        return f"    END-POINT {p[0]:.2f} {p[1]:.2f} {p[2]:.2f} {_dn(od)} {extra}"

    lines = ["ISOGEN-FILES ISOGEN.FLS", "UNITS-BORE MM", "UNITS-CO-ORDS MM",
             "UNITS-WEIGHT KGS", f"PIPELINE-REFERENCE {name}",
             f"    PROJECT-IDENTIFIER {name}"]
    for el in els:
        a, b = el["from"], el["to"]
        pa, pb = pt_at(a, el, +1), pt_at(b, el, -1)
        if el["L"] - trim(a, el) - trim(b, el) < -0.5:
            warnings.append(f"element {a}-{b} shorter than its bend/tee "
                            f"cut-backs")
        od = el["od"]
        wall = f"    WALL-THICKNESS {el['wall']:.3f}"
        if el["reducer"]:
            od2 = el["reducer"][0]
            lines += ["REDUCER-CONCENTRIC", ep(pa, od), ep(pb, od2), wall,
                      "    SKEY RCBW"]
        elif el["rigid"] is not None:
            lines += ["VALVE", ep(pa, od), ep(pb, od), wall,
                      f"    WEIGHT {el['rigid']:.2f}", "    SKEY VALV"]
        elif math.dist(pa, pb) > 0.5:
            lines += ["PIPE", ep(pa, od), ep(pb, od), wall, "    SKEY PIPE"]
    for node, bd in bends.items():
        e_in, e_out = bd["in"], bd["out"]
        if id(e_in) not in kept:
            continue
        corner = coords[node]
        t1 = tuple(corner[k] - bd["t"] * e_in["u"][k] for k in range(3))
        t2 = tuple(corner[k] + bd["t"] * e_out["u"][k] for k in range(3))
        # arc centre and mid point (CENTRE-POINT convention of the samples)
        n = _unit([e_out["u"][k] - math.cos(bd["theta"]) * e_in["u"][k]
                   for k in range(3)])
        cen = tuple(t1[k] + bd["R"] * n[k] for k in range(3))
        dirm = _unit([corner[k] - cen[k] for k in range(3)])
        mid = tuple(cen[k] + bd["R"] * dirm[k] for k in range(3))
        od = e_in["od"]
        lines += ["ELBOW", ep(t1, od),
                  f"    CENTRE-POINT {mid[0]:.2f} {mid[1]:.2f} {mid[2]:.2f} "
                  f"{_dn(od)}", ep(t2, od),
                  f"    BEND-RADIUS {bd['R']:.2f}",
                  f"    ANGLE {round(math.degrees(bd['theta']) * 100)}",
                  f"    WALL-THICKNESS {e_in['wall']:.3f}", "    SKEY ELBW"]
    for node, c in tee_c.items():
        conn = into.get(node, []) + out_of.get(node, [])
        # run = the two most nearly collinear legs, branch = the other
        best = None
        for i in range(len(conn)):
            for j in range(i + 1, len(conn)):
                ui = conn[i]["u"] if conn[i]["from"] == node else \
                    [-x for x in conn[i]["u"]]
                uj = conn[j]["u"] if conn[j]["from"] == node else \
                    [-x for x in conn[j]["u"]]
                dot = sum(ui[k] * uj[k] for k in range(3))
                if best is None or dot < best[0]:
                    best = (dot, i, j)
        _d, i, j = best
        run = [conn[i], conn[j]]
        branch = next(e for k, e in enumerate(conn) if k not in (i, j))
        if id(run[0]) not in kept:
            continue                      # the tee belongs to the run's line
        p = coords[node]

        def away(e):
            return e["u"] if e["from"] == node else [-x for x in e["u"]]
        r1 = tuple(p[k] + c * away(run[0])[k] for k in range(3))
        r2 = tuple(p[k] + c * away(run[1])[k] for k in range(3))
        br = tuple(p[k] + c * away(branch)[k] for k in range(3))
        od, bod = run[0]["od"], branch["od"]
        lines += ["TEE", ep(r1, od), ep(r2, od),
                  f"    CENTRE-POINT {p[0]:.2f} {p[1]:.2f} {p[2]:.2f} {_dn(od)}",
                  f"    BRANCH1-POINT {br[0]:.2f} {br[1]:.2f} {br[2]:.2f} "
                  f"{_dn(bod)} BW",
                  f"    WALL-THICKNESS {run[0]['wall']:.3f}", "    SKEY TEBW"]

    nodes = {el["from"] for el in els} | {el["to"] for el in els}
    lines += _supports(parsed, coords, bends, warnings, nodes)
    for node, other in sorted((others or {}).items()):
        # where this line meets another one (a branch into its tee)
        p = coords[node]
        lines += ["END-CONNECTION-PIPELINE",
                  f"    CO-ORDS {p[0]:.2f} {p[1]:.2f} {p[2]:.2f} 0",
                  f"    PIPELINE-REFERENCE {other}"]
    return "\n".join(lines) + "\n", warnings


def _supports(parsed, coords, bends, warnings, nodes=None):
    out = []
    seen = set()
    for node, text in parsed["restraints"]:
        if nodes is not None and node not in nodes:
            continue                       # it sits on another line
        if node not in coords:
            warnings.append(f"restraint on unknown node {node}: skipped")
            continue
        p = coords[node]
        if node in bends:                 # CAESAR: TO node = far tangent
            bd = bends[node]
            p = tuple(p[k] + bd["t"] * bd["out"]["u"][k] for k in range(3))
        key = (node, text)
        if key in seen:
            continue
        seen.add(key)
        word = text.split()[0].upper()
        gap = re.search(r"Gap=\s*" + _NUM, text)
        mu = re.search(r"Mu\s*=\s*" + _NUM, text)
        rec = ["SUPPORT", f"    CO-ORDS {p[0]:.2f} {p[1]:.2f} {p[2]:.2f} 0"]
        if word == "ANC":
            rec += ["    SKEY ANCH", f"    NAME N{node}-ANC"]
        elif word == "+Y":
            rec += ["    SKEY SHOE", "    NAME +Y"]
        elif word in ("Y", "-Y"):
            rec += ["    SKEY U-BOLT", f"    NAME {word}"]
            if word == "-Y":
                warnings.append(f"node {node}: -Y (hold-down only) written "
                                f"as a two-way vertical restraint")
        elif word in ("GUI", "GUIDE"):
            rec += ["    SKEY GUID", "    NAME GUIDE"]
        elif word == "LIM":
            rec += ["    SKEY STOP", "    NAME LIM"]
        elif word.lstrip("+-") in ("X", "Z"):
            axis = "X" if word.lstrip("+-") == "X" else "Y"   # CAESAR Z = Y
            rec += ["    SKEY GUID", f"    SUPPORT-DIRECTION {axis}",
                    f"    NAME {word}"]
            if word[0] in "+-":
                warnings.append(f"node {node}: one-way {word} written as "
                                f"two-way")
        else:
            warnings.append(f"node {node}: restraint {text!r} not converted")
            continue
        if gap:
            rec.append(f"    GAP {_f(gap.group(1)):.3f}")
        if mu:
            rec.append(f"    MU {_f(mu.group(1)):.3f}")
        out += rec
    return out


# ------------------------------------------------------------- conditions
MATERIAL_NAMES = {"A53 GRADE A": "A53-A", "A53 GRADE B": "A53-B",
                  "A106 B": "A106-B", "A106 GRADE B": "A106-B",
                  "A333 6": "A333-6", "API 5L B": "API-5L-B"}


def conditions(parsed):
    """Line conditions in this program's keys, plus what was not mapped."""
    d = parsed["data"]
    notes = []
    mat = MATERIAL_NAMES.get(d.get("material_name", "").upper().replace(
        "GR.", "GRADE").strip())
    if mat is None:
        notes.append(f"material {d.get('material_name')!r} not mapped: "
                     f"A106-B used")
        mat = "A106-B"
    cond = {
        "material": mat,
        "pressure_mpa": round(d.get("P1", 0.0) * KGF_CM2_TO_MPA, 6),
        "t1_c": 21.1,
        "t2_c": d.get("T1", 20.0),
        "t_design_c": d.get("T2", d.get("T1", 20.0)),
        "basis": "design",
        "corrosion_mm": d.get("corrosion_mm", 0.0),
        "mill_tol_pct": 12.5,
        "fluid_density": round(d.get("fluid_den", 0.0) * 1e6, 1),
        "insulation_mm": d.get("insul", 0.0),
        "insulation_density": round(d.get("insul_den", 0.0) * 1e6, 1),
        "f_factor": 1.0,
        "liberal_allowable": True,
        "sl_support_state": "installed",
    }
    # uniform loads in g: CAESAR X -> X, CAESAR Z (horizontal) -> "Z" here
    gx = max((abs(v[0]) for k, v in d.items() if k.startswith("U")),
             default=0.0)
    gz = max((abs(v[2]) for k, v in d.items() if k.startswith("U")),
             default=0.0)
    if gx or gz:
        cond["seismic_g"] = gx
        cond["seismic_z_g"] = gz
    if "wind_shape" in d:
        notes.append("wind: the listing gives only the shape factor "
                     f"{d['wind_shape']}; set wind_n_m2 from the wind data")
    sc = d.get("Sc")
    if sc:
        notes.append(f"CAESAR allowables Sc={sc:g} Sh1={d.get('Sh1', 0):g} "
                     f"Sh2={d.get('Sh2', 0):g} kgf/cm2 ({d.get('code', '')})")
    return cond, notes


def line_numbers(text):
    """Line numbers a report's cover lists ("Line No. : A" then "B")."""
    out = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.search(r"Line No\.?\s*:\s*(\S+)", line)
        if m:
            out.append(m.group(1))
            for nxt in lines[i + 1:i + 6]:
                m2 = re.match(r"\s*([A-Z0-9]+-[A-Z0-9-]+(?:\([^)]*\))?)\s*$",
                              nxt)
                if not m2:
                    break
                out.append(m2.group(1))
            break
    return [re.sub(r"\(.*\)$", "", n) for n in out]


def anchors(parsed):
    return [n for n, t in parsed["restraints"] if t.split()[0].upper() == "ANC"]


def write_split(text, parsed, folder, names=None, seeds=None):
    """One PCF (+ conditions) per line: {name: path}."""
    import os
    names = names or line_numbers(text)
    seeds = seeds or anchors(parsed)
    if len(names) < 2 or len(seeds) < len(names):
        raise ValueError(f"cannot split: line numbers {names}, anchors {seeds}"
                         f" - give them explicitly")
    pairs = list(zip(names, seeds))
    parts = split_lines(parsed, pairs)
    els = parsed["elements"]
    owner = {i: n for n, idx in parts.items() for i in idx}
    cond, notes = conditions(parsed)
    out = {}
    for name, idx in parts.items():
        # where this line touches another line's element
        meet = {}
        for i in idx:
            for node in (els[i]["from"], els[i]["to"]):
                for k, el in enumerate(els):
                    if owner[k] != name and node in (el["from"], el["to"]):
                        meet[node] = owner[k]
        pcf, warnings = to_pcf(parsed, name, only=idx, others=meet)
        path = os.path.join(folder, name + ".pcf")
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(pcf)
        with open(os.path.join(folder, name + ".conditions.json"), "w",
                  encoding="utf-8") as fp:
            json.dump({"_note": "; ".join(notes), "lines": {"default": cond}},
                      fp, indent=2, ensure_ascii=False)
        out[name] = (path, len(idx), sorted(meet), warnings)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and "--split" in argv:
        # report.pdf folder --split [NAME=anchor ...]
        args = [a for a in argv if a != "--split"]
        text = read_text(args[0])
        parsed = parse_listing(text)
        given = [a.split("=") for a in args[2:] if "=" in a]
        names = [g[0] for g in given] or None
        seeds = [int(g[1]) for g in given] or None
        for name, (path, n, meet, warns) in write_split(
                text, parsed, args[1], names, seeds).items():
            print(f"{name}: {n} elements -> {path}"
                  + (f"  (meets other line at nodes {meet})" if meet else ""))
            for w in warns:
                print("  -", w)
        return 0
    if len(argv) < 2:
        print(__doc__)
        return 2
    text = read_text(argv[0])
    parsed = parse_listing(text)
    name = re.search(r"Job::\s*(.+)", text)
    name = name.group(1).strip().replace(" ", "-") if name else "CAESAR"
    pcf, warnings = to_pcf(parsed, name)
    with open(argv[1], "w", encoding="utf-8") as fp:
        fp.write(pcf)
    cond, notes = conditions(parsed)
    if len(argv) > 2:
        with open(argv[2], "w", encoding="utf-8") as fp:
            json.dump({"_note": "; ".join(notes), "lines": {"default": cond}},
                      fp, indent=2, ensure_ascii=False)
    print(f"{len(parsed['elements'])} elements, "
          f"{len(parsed['restraints'])} restraints, "
          f"{len(parsed['tees'])} tees -> {argv[1]}")
    for w in warnings + notes:
        print("  -", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
