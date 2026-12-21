"""Heuristic support placement driven by the B31.3 checks.

Greedy search: at every step try one more support at a spread of nodes and keep
whichever lowers the worst utilisation most. It is not a global optimiser and
it only knows what the solver knows (SL/SE/hoop and displacement); it returns
every change it made so an engineer can judge them.
"""

import copy
import math

from . import analysis as ana
from . import model as mdl
from . import pipe_tables as pt

DEFAULT_DISP_LIMIT = 25.0        # mm, operating movement target

# Suggested maximum span, ASME B31.1 Table 121.5 (water service, m) by NPS.
# Water is the conservative column, and this program fills the line with water.
SPAN_M = ((1.0, 2.1), (2.0, 3.0), (3.0, 3.7), (4.0, 4.3), (6.0, 5.2),
          (8.0, 5.8), (12.0, 7.0), (16.0, 8.2), (20.0, 9.1), (24.0, 9.8))


def _supplied(model, supports):
    m = mdl.Model()
    m.nodes = [mdl.Node(n.id, tuple(n.pos), n.name, [], [], None)
               for n in model.nodes]
    m.elements = [copy.copy(e) for e in model.elements]
    m.warnings = list(model.warnings)
    m.pcf = model.pcf
    mdl.apply_supports(m, supports)
    return m


def score(model, conditions, supports, disp_limit=DEFAULT_DISP_LIMIT,
          screen=False):
    """(worst utilisation, parts, report): 1.0 is a pass.

    screen: a quick run without support friction (about 5x faster, the
    ratios within a few %) to rank candidates; the pick is then confirmed
    with the full analysis.
    """
    supplied = _supplied(model, supports)
    if screen:
        for node in supplied.nodes:
            node.mu = 0.0
    m, report = ana.analyse_model(supplied, conditions)
    st = report["stress_results"]
    parts = {
        "SL": st["sustained_stress"]["ratio"],
        "SE": st["expansion_stress"]["ratio"],
        "OCC": (st.get("occasional_stress") or {}).get("ratio", 0.0),
        "hoop": st["hoop_stress"]["ratio"],
        "disp_mm": max((d["magnitude_mm"] for d in
                        report["node_displacements"]), default=0.0),
    }
    parts["disp"] = (parts["disp_mm"] / disp_limit) if disp_limit else 0.0
    # utilisation only: disp_mm is a length, not a ratio
    return (max(v for k, v in parts.items() if k != "disp_mm"), parts,
            report)


def _same(a, b):
    return all(abs(a[k] - b[k]) < 1.0 for k in range(3))


def _supported(supports, pos):
    return any(_same(s["at"], pos) for s in supports)


def _horizontal(model, node):
    """A vertical support only makes sense under a mostly horizontal run."""
    for el in model.elements:
        if node.id in (el.i, el.j):
            other = model.nodes[el.j if node.id == el.i else el.i]
            span = math.dist(node.pos, other.pos)
            if span > 1e-6 and abs(other.pos[2] - node.pos[2]) / span < 0.35:
                return True
    return False


def _worse(new, old, tol=0.05):
    """True if any check got meaningfully worse (a step must not trade one for another)."""
    return any(new.get(k, 0.0) > old.get(k, 0.0) * (1.0 + tol) + 1e-6
               for k in ("SL", "SE", "OCC", "hoop", "disp_mm"))


def _stress_worse(new, old, tol=0.01):
    """A code check got worse: never accepted, whatever else improved."""
    return any(new.get(k, 0.0) > old.get(k, 0.0) * (1.0 + tol) + 1e-6
               for k in ("SL", "SE", "OCC", "hoop"))


class Stopped(Exception):
    """The progress callback asked the search to stop."""


def failing_points(report, disp_limit=DEFAULT_DISP_LIMIT):
    """Positions (mm) where a check fails: element ends above 100 % and
    nodes moving more than the displacement target."""
    pos = {d["node"]: d["position_mm"] for d in report["node_displacements"]}
    out = []
    for e in report["elements"]:
        sh = e.get("Sh_mpa") or 0.0
        occ = max((e.get("occasional_mpa") or {}).values(), default=0.0)
        for end in e["ends"]:
            ratio = max(end.get("SL_ratio", 0.0), end.get("SE_ratio", 0.0),
                        occ / (1.33 * sh) if sh else 0.0)
            if ratio > 1.0 and end["node"] in pos:
                out.append(list(pos[end["node"]]))
    if disp_limit:
        out += [list(d["position_mm"]) for d in report["node_displacements"]
                if d["magnitude_mm"] > disp_limit]
    return out


def focus_radius(model):
    """How far from a failing point a new support is still worth trying:
    two code spans of the largest pipe, at least 3 m."""
    od = max((e.sec.od for e in model.elements), default=88.9)
    return max(2.0 * code_span(od), 3000.0)


def _candidates(model, supports, limit=8, focus=None, radius=None):
    # A shoe or guide only belongs under a horizontal run: a lateral guide on a
    # riser would lock its thermal growth and invent huge expansion stress.
    free = [n for n in model.nodes
            if not _supported(supports, n.pos) and _horizontal(model, n)]
    if focus:
        # FAIL-area review: only near the failing points, nearest first
        r = radius or focus_radius(model)
        near = [(min(math.dist(n.pos, f) for f in focus), n) for n in free]
        free = [n for d, n in sorted(near, key=lambda t: t[0]) if d <= r]
        return free[:limit]
    if len(free) > limit:
        step = len(free) / float(limit)
        free = [free[int(i * step)] for i in range(limit)]
    return free


def _is_anchor(spec):
    return mdl.support_kind(spec.get("type")) == "ANCHOR"


def _tidy(model, conditions, supports, disp_limit, steps, score=score):
    """Mode 'change': drop what does not pay for itself, retype the rest."""
    best, cur_parts, _r = score(model, conditions, supports, disp_limit)
    index = 0
    while index < len(supports):
        if _is_anchor(supports[index]):
            index += 1
            continue
        trial = supports[:index] + supports[index + 1:]
        got, parts, _r = score(model, conditions, trial, disp_limit)
        if got <= best + 1e-4 and not _worse(parts, cur_parts):
            steps.append(f"{supports[index].get('label', 'SUP')} 제거")
            supports, best, cur_parts = trial, min(best, got), parts
            continue
        index += 1
    for idx, spec in enumerate(supports):
        if _is_anchor(spec):
            continue
        for code in ("SHOE", "GUIDE"):
            trial = [dict(x) for x in supports]
            trial[idx]["type"] = code
            got, parts, _r = score(model, conditions, trial, disp_limit)
            if got < best - 1e-4 and not _worse(parts, cur_parts):
                steps.append(f"{spec.get('label', 'SUP')} → "
                             f"{mdl.SUPPORT_LABEL[code]}")
                supports, best, cur_parts = trial, got, parts
    return supports, best


def code_span(od):
    """B31.1 suggested span (mm) for an outside diameter, interpolated."""
    nps = pt.nps_from_od(od)
    if nps <= SPAN_M[0][0]:
        return SPAN_M[0][1] * 1000.0
    for (n0, s0), (n1, s1) in zip(SPAN_M, SPAN_M[1:]):
        if nps <= n1:
            return (s0 + (s1 - s0) * (nps - n0) / (n1 - n0)) * 1000.0
    return SPAN_M[-1][1] * 1000.0


def horizontal_runs(model):
    """Straight horizontal chains of elements: [(start, unit, length, od)]."""
    groups = []
    for el in model.elements:
        a, b = model.nodes[el.i].pos, model.nodes[el.j].pos
        L = math.dist(a, b)
        if L < 1.0 or abs(b[2] - a[2]) / L > 0.35:
            continue
        u = [(b[k] - a[k]) / L for k in range(3)]
        for c in u:
            if abs(c) > 1e-6:
                if c < 0:
                    u = [-x for x in u]
                break
        groups.append({"key": tuple(round(c, 3) for c in u),
                       "nodes": {el.i, el.j}, "od": el.sec.od})
    merged = True
    while merged:                       # join chains that share a node
        merged = False
        for i, g in enumerate(groups):
            for h in groups[i + 1:]:
                if g["key"] == h["key"] and g["nodes"] & h["nodes"]:
                    g["nodes"] |= h["nodes"]
                    g["od"] = max(g["od"], h["od"])
                    groups.remove(h)
                    merged = True
                    break
            if merged:
                break
    runs = []
    for g in groups:
        u = g["key"]
        origin = model.nodes[next(iter(g["nodes"]))].pos
        ts = [sum((model.nodes[n].pos[k] - origin[k]) * u[k]
                  for k in range(3)) for n in g["nodes"]]
        t0, t1 = min(ts), max(ts)
        start = [origin[k] + u[k] * t0 for k in range(3)]
        runs.append((start, list(u), t1 - t0, g["od"]))
    return runs


def spacing_stations(model, spacing, grid_mm=3000.0, round_mm=100.0):
    """Support stations along horizontal runs.

    'code': no gap longer than the B31.1 span, spread evenly over the run.
    'grid': every grid_mm from the run start (steel at 2 m, 3 m ...).
    """
    out = []
    for start, u, length, od in horizontal_runs(model):
        if spacing == "grid":
            step = max(grid_mm, 100.0)
            ts, t = [], step
            while t < length - 0.2 * step:
                ts.append(t)
                t += step
        else:
            count = int(math.ceil(length / code_span(od)))
            step = length / max(count, 1)
            ts = [step * i for i in range(1, count)]
        if round_mm > 0:            # trailing digits: 5 / 10 / 50 / 100 mm
            ts = sorted({round(t / round_mm) * round_mm for t in ts})
            ts = [t for t in ts if t > 0]
        for t in ts:
            out.append({"pos": [round(start[k] + u[k] * t, 1)
                                for k in range(3)], "step": step})
    return out


def _fill_stations(current, stations):
    added = 0
    for st in stations:
        if not any(math.dist(s["at"], st["pos"]) < 0.45 * st["step"]
                   for s in current):
            current.append({"at": st["pos"], "type": "SHOE", "label": "AUTO"})
            added += 1
    return added


CANDIDATE_LIMIT = 8
FOCUS_LIMIT = 4          # FAIL-area review: nearest candidates per step
FOCUS_ADD = 5            # ... and at most this many supports added
CONFIRM_TRIES = 3        # full analyses per step to confirm a screened pick


def focus_points(report, disp_limit=DEFAULT_DISP_LIMIT):
    """(points, n_stress, n_disp): where a FAIL-area review looks. Stress
    failures come first; only without any, the over-moving nodes."""
    stress = failing_points(report, 0)
    disp = [p for p in failing_points(report, disp_limit) if p not in stress]
    return (stress or disp), len(stress), len(disp)


def estimate_evaluations(model, supports, mode="keep", spacing="opt",
                         max_add=10, grid_mm=3000.0, members=None,
                         round_mm=100.0, focus=None):
    """Upper bound of the analyses optimize() will run, as
    {"full": n, "screen": n} (it usually stops early, as soon as everything
    passes or nothing improves)."""
    full = 2                                # before + start scores
    if focus:
        max_add = min(max_add, FOCUS_ADD)
    if mode == "change" and not focus:
        movable = sum(1 for s in supports if not _is_anchor(s))
        full += 1 + 3 * movable            # removals and two retypes each
    if spacing in ("grid", "member"):
        spots = (len(spacing_stations(model, "grid", grid_mm, round_mm))
                 if spacing == "grid" else len(members or []))
        max_add = max(max_add, spots) if spacing == "member" else max_add
    else:
        spots = len(_candidates(model, supports,
                                FOCUS_LIMIT if focus else CANDIDATE_LIMIT,
                                focus))
    return {"full": full + max_add * CONFIRM_TRIES,
            "screen": max_add * spots * 2}


def optimize(model, conditions, supports, mode="keep",
             disp_limit=DEFAULT_DISP_LIMIT, max_add=10, spacing="opt",
             grid_mm=3000.0, members=None, round_mm=100.0, focus=None,
             progress=None):
    """mode: 'keep' (add only), 'change' (edit existing too), 'ignore' (new set).

    spacing: 'opt' (wherever the checks like best), 'code' (B31.1 spans
    first, then the search), 'grid' (only at structure stations every
    grid_mm, e.g. 2 m or 3 m steel) or 'member' (only at the structural
    member positions the user marked; the search picks which ones to use).

    focus: failing points (see failing_points) - new supports are only tried
    near them and existing ones are left as they are (FAIL-area review).
    progress(done, total, text) is called after every analysis; returning
    False stops the search, which then keeps the best set found so far.
    """
    est = estimate_evaluations(model, supports, mode, spacing, max_add,
                               grid_mm, members, round_mm, focus)
    total = est["full"] + est["screen"]
    count = [0]
    last = {"text": ""}

    def score(m, c, s, d, screen=False):    # shadows the module score()
        if count[0] and progress is not None and \
                progress(count[0], max(total, count[0]), last["text"]) is False:
            raise Stopped
        count[0] += 1
        return globals()["score"](m, c, s, d, screen=screen)

    if focus:
        mode = "keep"                      # passing areas stay untouched
        max_add = min(max_add, FOCUS_ADD)
    keep = [dict(s) for s in supports]
    before, before_parts, _ = score(model, conditions, keep, disp_limit)
    stopped = False
    try:
        result = _search(model, conditions, keep, mode, disp_limit, max_add,
                         spacing, grid_mm, members, round_mm, focus, score,
                         last)
    except Stopped:
        stopped = True
        result = last.get("result") or {
            "supports": keep, "added": [], "after": before_parts,
            "score": before, "steps": []}
    if progress is not None:
        progress(count[0], count[0], "완료")
    result.update({"mode": mode, "before": before_parts,
                   "before_score": before, "count_before": len(keep),
                   "count_after": len(result["supports"]),
                   "evaluations": count[0], "stopped": stopped,
                   "focus": bool(focus)})
    if stopped:
        result["steps"] = result["steps"] + ["사용자가 중단: 그때까지 찾은 "
                                             "가장 좋은 배치를 적용"]
    return result


def _search(model, conditions, keep, mode, disp_limit, max_add, spacing,
            grid_mm, members, round_mm, focus, score, last):
    """The greedy search behind optimize(); keeps last['result'] current so
    a stop request can return the best set found so far."""
    # Anchors come from equipment and are never invented or dropped: without
    # one the model has a free rigid-body mode.
    current = ([dict(s) for s in keep if _is_anchor(s)]
               if mode == "ignore" else [dict(s) for s in keep])
    steps = []
    if mode == "change" and current:
        last["text"] = "기존 서포트 정리"
        current, _ = _tidy(model, conditions, current, disp_limit, steps,
                           score=score)
    stations = []
    if spacing in ("code", "grid"):
        stations = spacing_stations(model, spacing, grid_mm, round_mm)
        if focus:
            # FAIL-area review: span-rule shoes only near the failures, the
            # passing runs keep exactly the supports they have
            r = focus_radius(model)
            stations = [st for st in stations
                        if min(math.dist(st["pos"], f) for f in focus) <= r]
        count = _fill_stations(current, stations)
        rule = ("B31.1 규정 스팬" if spacing == "code"
                else f"구조물 간격 {grid_mm / 1000:g} m")
        steps.append(f"{rule} 기준 슈 {count}개 배치")
    elif spacing == "member":
        stations = [{"pos": [round(c, 1) for c in m], "step": 1.0}
                    for m in (members or [])]
        if not stations:
            steps.append("부재위치가 없습니다: [+ 부재위치]로 먼저 표기하세요")
        max_add = max(max_add, len(stations))
    best, parts, _ = score(model, conditions, current, disp_limit)
    added = []

    def snapshot():
        last["result"] = {"supports": [dict(s) for s in current],
                          "added": list(added), "after": parts,
                          "score": best, "steps": list(steps)}
    snapshot()
    for step in range(max_add):
        pick = None
        last["text"] = (f"{step + 1}번째 서포트 후보 검토 "
                        f"(현재 최대 {best * 100:.0f}%)")
        if spacing in ("grid", "member"):
            # steel only stands at the stations: use or retype one of those
            spots = [(st["pos"], f"({st['pos'][0]:.0f},{st['pos'][1]:.0f})")
                     for st in stations]
        else:
            spots = [(list(n.pos), n.name)
                     for n in _candidates(
                         model, current,
                         FOCUS_LIMIT if focus else CANDIDATE_LIMIT, focus)]
        ranked = []
        for pos, name in spots:
            same = next((i for i, s in enumerate(current)
                         if math.dist(s["at"], pos) < 1.0), None)
            for code in ("SHOE", "GUIDE"):
                if same is not None:
                    if (current[same]["type"] == code
                            or _is_anchor(current[same])):
                        continue
                    trial = [dict(s) for s in current]
                    trial[same]["type"] = code
                else:
                    trial = current + [{"at": [round(c, 1) for c in pos],
                                        "type": code, "label": "AUTO"}]
                # rank by the quick (frictionless) run ...
                got, stats, _rep = score(model, conditions, trial, disp_limit,
                                         screen=True)
                ranked.append((got, stats, trial, name, code,
                               same is not None))
        ranked.sort(key=lambda t: t[0])
        # ... and keep a pick only if the full analysis agrees it helps and
        # no code check got worse; the next best are tried after a refusal
        pick = None
        for cand in ranked[:CONFIRM_TRIES]:
            last["text"] = f"{cand[3]} {mdl.SUPPORT_LABEL[cand[4]]} 확인 해석"
            got, stats, _rep = score(model, conditions, cand[2], disp_limit)
            if got < best - 1e-4 and not _stress_worse(stats, parts):
                pick = (got, stats) + cand[2:]
                break
        if pick is None:
            break
        best, parts, current = pick[0], pick[1], pick[2]
        if not pick[5]:
            added.append(pick[2][-1])
        steps.append(f"{pick[3]} {mdl.SUPPORT_LABEL[pick[4]]} "
                     f"{'변경' if pick[5] else '추가'} ({best:.2f})")
        snapshot()
        if best <= 1.0:
            break
    snapshot()
    return last["result"]
