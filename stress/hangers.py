"""Variable spring hanger selection (CAESAR "hanger design" procedure).

1. Restrained weight run: every spring to be designed is held rigid
   vertically; its reaction is the hot (operating) load the spring must
   carry, as CAESAR takes it by default.
2. Free thermal run: the spring is replaced by that load as a constant force
   and the operating case gives its vertical thermal travel D (+ up).
3. Selection: for each catalogue size and travel series, rate k, the cold
   (installed) load is  cold = hot + k * D  (the spring is compressed more
   when the pipe goes down hot).  A size fits when both loads lie inside its
   working range and the load variation |k D| / hot is within the limit
   (25 %, MSS SP-58 / common practice).  The hot load nearest mid-range wins,
   standard travel before double travel before short travel.
   Nothing fits -> a constant-effort hanger is recommended.

Catalogue: Anvil Fig. B-268 style series. Size 8 = 525-900 lb with a 2.5 in
working range (150 lb/in), as in the Anvil table; the other sizes follow the
same 4/3 step and 12/7 max/min ratio - an approximation: check the chosen
size against the vendor's load table before ordering.
"""
import copy
import math

from stress import analysis as ana
from stress import model as mdl

LB = 4.4482216           # N per lbf
MAX_VARIATION = 0.25

# (code, label, working range mm, rate factor vs. standard)
SERIES = (("STD", "표준 (작동범위 64 mm)", 63.5, 1.0),
          ("DBL", "더블 (작동범위 127 mm)", 127.0, 0.5),
          ("SHT", "쇼트 (작동범위 32 mm)", 31.75, 2.0))


def catalogue():
    """[{'size', 'min_N', 'max_N'}] sizes 0..22, size 8 = 525-900 lb."""
    out = []
    for size in range(23):
        lo = 525.0 * (4.0 / 3.0) ** (size - 8) * LB
        out.append({"size": size, "min_N": lo, "max_N": lo * 12.0 / 7.0})
    return out


def select(hot, travel, max_var=MAX_VARIATION):
    """Best variable spring for a hot load (N) and thermal travel (mm, +up).

    Returns a dict (always): 'ok' False -> use a constant hanger."""
    best = None
    for rank, (code, label, rng, _f) in enumerate(SERIES):
        if abs(travel) > rng * 0.9:          # keep a travel margin
            continue
        for row in catalogue():
            k = (row["max_N"] - row["min_N"]) / rng          # N/mm
            cold = hot + k * travel
            var = abs(k * travel) / hot if hot > 0 else 1.0
            if not (row["min_N"] <= hot <= row["max_N"]
                    and row["min_N"] <= cold <= row["max_N"]):
                continue
            if var > max_var:
                continue
            mid = (row["min_N"] + row["max_N"]) / 2.0
            score = (rank, abs(hot - mid) / (row["max_N"] - row["min_N"]))
            if best is None or score < best[0]:
                best = (score, {"ok": True, "series": code,
                                "series_label": label, "size": row["size"],
                                "k_N_mm": k, "cold_N": cold, "hot_N": hot,
                                "travel_mm": travel, "variation": var,
                                "min_N": row["min_N"], "max_N": row["max_N"],
                                "range_mm": rng})
    if best:
        return best[1]
    return {"ok": False, "hot_N": hot, "travel_mm": travel,
            "variation": None, "note": "가변 스프링 범위 밖 (변동률 >"
            f"{max_var:.0%} 또는 하중 범위 초과) → 콘스턴트 행거 권장"}


def _spring_nodes(model, names=None):
    return [n for n in model.nodes if mdl.has_spring(n)
            and not mdl.rigid_vertical(n)
            and (names is None or n.name in names)]


def design(model, conditions, names=None, max_var=MAX_VARIATION):
    """Size every spring hanger in an already supported model.

    model: built model with supports applied (not modified).
    conditions: {"default": {...}} as analyse_model takes.
    names: node names to design (None = every spring).
    Returns [{node, position_mm, hot_N, travel_mm, ok, size, series, k_N_mm,
              cold_N, variation, ...}]."""
    targets = [n.name for n in _spring_nodes(model, names)]
    if not targets:
        return []
    # 1. restrained weight run: the springs held rigid
    m1 = copy.deepcopy(model)
    for n in m1.nodes:
        if n.name in targets:
            n.spring = None
    _m, r1 = ana.analyse_model(m1, conditions)
    hot = {s["node"]: s["sustained_N"][2] for s in r1["support_schedule"]
           if s["node"] in targets}
    # 2. the springs as constant forces: the operating travel
    m2 = copy.deepcopy(model)
    for n in m2.nodes:
        if n.name in targets:
            n.spring = {"k": 1e-6, "cold": max(hot.get(n.name, 0.0), 0.0)}
    _m, r2 = ana.analyse_model(m2, conditions)
    travel = {s["node"]: s.get("spring_thermal_mm", 0.0)
              for s in r2["support_schedule"] if s["node"] in targets}
    pos = {n.name: list(n.pos) for n in model.nodes}
    out = []
    for name in targets:
        h = hot.get(name, 0.0)
        d = travel.get(name, 0.0)
        if h <= 0:
            row = {"ok": False, "hot_N": h, "travel_mm": d, "variation": None,
                   "note": "하중이 위쪽(들림) — 스프링 불필요, 위치 재검토"}
        else:
            row = select(h, d, max_var)
        row.update({"node": name, "position_mm": pos[name]})
        out.append(row)
    return out


def table_text(rows):
    """CAESAR-style hanger table as text (SI with lb in brackets)."""
    lines = ["절점   사이즈 시리즈  수직이동mm  운전(Hot)N   설치(Cold)N   "
             "강성N/mm  변동률  범위N"]
    for r in rows:
        if not r["ok"]:
            lines.append(f"{r['node']:<6} -   -       {r['travel_mm']:>8.2f}  "
                         f"{r['hot_N']:>10.0f}  — {r.get('note', '')}")
            continue
        lines.append(
            f"{r['node']:<6} {r['size']:>4}  {r['series']:<4}  "
            f"{r['travel_mm']:>9.2f}  {r['hot_N']:>10.0f}  "
            f"{r['cold_N']:>11.0f}  {r['k_N_mm']:>8.1f}  "
            f"{r['variation'] * 100:>5.1f}%  "
            f"{r['min_N']:.0f}~{r['max_N']:.0f}")
    lines.append("카탈로그: Anvil Fig.B-268 형식 근사(사이즈 8 = 525~900 lb, "
                 "2.5in 작동범위). 발주 전 벤더 하중표로 확인. 변동률 한계 "
                 f"{MAX_VARIATION:.0%} (MSS SP-58).")
    return "\n".join(lines)


def check_pveng():
    """PVEng sample: hot 675 lb, travel -0.125 in -> size 8, 150 lb/in,
    cold 656 lb, variation 3 %."""
    r = select(675 * LB, -0.125 * 25.4)
    return (r["ok"] and r["size"] == 8 and r["series"] == "STD"
            and math.isclose(r["cold_N"] / LB, 656.25, abs_tol=0.5)
            and math.isclose(r["k_N_mm"] * 25.4 / LB, 150.0, abs_tol=0.1))
