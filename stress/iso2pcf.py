"""Prototype: isometric stress-ISO PDF (vector, stroke-font CAD export) -> PCF.

Pipeline
  1. pipe lines      wide polylines (stored as filled triangle pairs) at the
                     three iso angles -> straight legs -> corner/end graph
  2. text            stroke-font characters are single paths; digits are read
                     with prototype templates (stress/iso_digits.json) in each
                     iso text frame (upright and slanted)
  3. node bubbles    ellipses with a number inside
  4. dimensions      numbers parallel to a leg and near it give its length;
                     legs without one are scaled from the dimensioned legs
  5. route           legs are walked from the free end; break marks (PT "A")
                     and sheet continuations are joined by repeated bubble
                     numbers; screen angle -> +-X / +-Y / +-Z
  6. PCF             PIPE / ELBOW (1.5D) / SUPPORT (rest arrows)

Drawn length is never trusted when a dimension exists: ISOs are not to scale.
"""
from __future__ import annotations

import collections
import json
import math
import os

import numpy as np

try:
    import pymupdf as fitz
except ImportError:                       # older PyMuPDF
    import fitz

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "iso_digits.json")

# screen unit vectors (x right, y down) of the iso axes, and the 3D axis
FAMILIES = {
    "X": ((math.cos(math.radians(330)), -math.sin(math.radians(330))), (1, 0, 0)),
    # the sheet's own load triad: +Fx down-right, +Fy up, +Fz down-left
    # (CAESAR Y-up); the PCF is Z-up, so the drawing's Fz becomes +Y
    "Y": ((math.cos(math.radians(30)), -math.sin(math.radians(30))), (0, -1, 0)),
    "Z": ((0.0, -1.0), (0, 0, 1)),
}
TEXT_FAMILY = {150: "X", 30: "Y", 90: "Z"}     # text baseline angle mod 180


# ----------------------------------------------------------------- vectors
def thick_segments(page):
    """Centre lines of wide polylines stored as filled triangle pairs."""
    M = page.rotation_matrix
    tris = []
    for g in page.get_drawings():
        if (g.get("width") or 0) > 0 or g.get("fill") is None:
            continue
        its = g["items"]
        segs = [((it[1] * M).x, (it[1] * M).y) for it in its if it[0] == "l"]
        if len(segs) == 3 and len(its) == 3:
            tris.append(segs)
        elif len(its) == 2 and all(it[0] == "l" for it in its):
            # triangle with the closing edge left implicit; long ones only
            # (weld-dot fans are made of tiny ones)
            c = (it2 := its[1][2] * M).x, it2.y
            tri = segs + [c]
            if max(math.dist(p, q) for p in tri for q in tri) > 3.0:
                tris.append(tri)
    key = lambda pt: (round(pt[0], 1), round(pt[1], 1))
    by_edge = collections.defaultdict(list)
    for k, t in enumerate(tris):
        for i in range(3):
            by_edge[tuple(sorted((key(t[i]), key(t[(i + 1) % 3]))))].append(k)
    used, out = set(), []
    for e, ks in by_edge.items():
        if len(ks) != 2 or ks[0] in used or ks[1] in used:
            continue
        pts = {key(p): p for p in tris[ks[0]] + tris[ks[1]]}
        if len(pts) != 4:
            continue
        others = [p for k2, p in pts.items() if k2 not in e]
        diag = [pts[k2] for k2 in e]
        quad = [diag[0], others[0], diag[1], others[1]]
        edges = [(quad[i], quad[(i + 1) % 4]) for i in range(4)]
        lens = [math.dist(*ed) for ed in edges]
        short = sorted(range(4), key=lambda i: lens[i])[:2]
        if abs(short[0] - short[1]) != 2:
            continue
        m = [((edges[i][0][0] + edges[i][1][0]) / 2,
              (edges[i][0][1] + edges[i][1][1]) / 2) for i in short]
        if math.dist(*m) < 1.0:
            continue
        used.update(ks)
        out.append((m[0], m[1], (lens[short[0]] + lens[short[1]]) / 2))
    return out


def weld_dots(page, rmin=0.6, rmax=2.2):
    """Solid weld / tangent-point dots drawn as fans of small filled
    triangles ('ll' fills) sharing one centre vertex (thin-line ISO style)."""
    M = page.rotation_matrix
    fan = collections.defaultdict(list)
    for g in page.get_drawings():
        if g.get("fill") is None or (g.get("width") or 0) > 0:
            continue
        its = g["items"]
        if not 1 <= len(its) <= 3 or any(it[0] != "l" for it in its):
            continue
        pts = []
        for it in its:
            for q in (it[1] * M, it[2] * M):
                pts.append((q.x, q.y))
        if max(math.dist(a, b) for a in pts for b in pts) > 2 * rmax + 0.5:
            continue
        for key in {(round(p[0], 1), round(p[1], 1)) for p in pts}:
            fan[key].append(pts)
    dots = []
    for c, tris in fan.items():
        if len(tris) < 8:
            continue
        rad = max(math.dist(c, p) for t in tris for p in t)
        if rmin <= rad <= rmax and all(math.dist(c, d) > 1.0 for d in dots):
            dots.append(c)
    return dots


def _iso_angle(a, b, tol=2.0):
    ang = math.degrees(math.atan2(-(b[1] - a[1]), b[0] - a[0])) % 180
    for k in (30, 90, 150):
        if min(abs(ang - k), 180 - abs(ang - k)) < tol:
            return k
    return None


def thin_pipe_segments(page, dots=None):
    """Thin-line ISO style: the pipe is a 0.72 pt polyline like everything
    else, told apart by the weld dots drawn on it.  A stroke path is pipe
    when a dot sits on one of its segments; single straight paths that
    continue a pipe end to end are pipe as well."""
    M = page.rotation_matrix
    dots = weld_dots(page) if dots is None else dots
    paths = []
    for g in page.get_drawings():
        if g.get("fill") is not None or abs((g.get("width") or 0) - 0.72) > 0.05:
            continue
        segs = [((it[1] * M).x, (it[1] * M).y, (it[2] * M).x, (it[2] * M).y)
                for it in g["items"] if it[0] == "l"]
        segs = [((s[0], s[1]), (s[2], s[3])) for s in segs]
        if segs:
            paths.append(segs)
    is_pipe = [any(math.dist(a, b) >= 1 and any(_seg_dist(c, a, b) < 0.6 for c in dots)
                   for a, b in segs) for segs in paths]
    changed = True
    while changed:
        changed = False
        ends = [(q, _iso_angle(a, b)) for i, segs in enumerate(paths) if is_pipe[i]
                for a, b in segs if math.dist(a, b) > 1 for q in (a, b)]
        for i, segs in enumerate(paths):
            if is_pipe[i] or len(segs) != 1:
                continue
            a, b = segs[0]
            d = _iso_angle(a, b)
            if math.dist(a, b) < 3 or d is None:
                continue
            if any(d2 == d and (math.dist(q, a) < 0.6 or math.dist(q, b) < 0.6) for q, d2 in ends):
                is_pipe[i] = changed = True
    return [(a, b, 1.0) for i, segs in enumerate(paths) if is_pipe[i]
            for a, b in segs if math.dist(a, b) > 1 and _iso_angle(a, b) is not None]


def glyph_paths(page, pen=0.72, max_size=14.0):
    """Stroke-font characters (one path each)."""
    M = page.rotation_matrix
    out = []
    for g in page.get_drawings():
        if abs((g.get("width") or 0) - pen) > 0.05:
            continue
        strokes = []
        for it in g["items"]:
            if it[0] == "l":
                a, b = it[1] * M, it[2] * M
                strokes.append(((a.x, a.y), (b.x, b.y)))
            elif it[0] == "c":
                # Bezier pieces of rounded digits: flatten
                P = [it[k] * M for k in range(1, 5)]
                prev = (P[0].x, P[0].y)
                for n in range(1, 7):
                    t = n / 6
                    q = [(1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3]
                    cur = (sum(w * p.x for w, p in zip(q, P)), sum(w * p.y for w, p in zip(q, P)))
                    strokes.append((prev, cur))
                    prev = cur
            else:
                strokes = None
                break
        if not strokes:
            continue
        xs = [p[0] for s in strokes for p in s]
        ys = [p[1] for s in strokes for p in s]
        box = (min(xs), min(ys), max(xs), max(ys))
        if max(box[2] - box[0], box[3] - box[1]) > max_size:
            continue
        out.append({"seq": g.get("seqno"), "strokes": strokes, "box": box,
                    "c": ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)})
    return out


def tokens(glyphs, gap=1.35):
    """Consecutive, adjacent characters -> words."""
    glyphs = sorted(glyphs, key=lambda g: g["seq"])
    words, cur = [], []
    for g in glyphs:
        if cur:
            prev = cur[-1]
            h = max(prev["box"][3] - prev["box"][1], prev["box"][2] - prev["box"][0], 1.0)
            if g["seq"] != prev["seq"] + 1 or math.dist(g["c"], prev["c"]) > gap * h:
                words.append(cur)
                cur = []
        cur.append(g)
    if cur:
        words.append(cur)
    return words


def ellipses(page):
    M = page.rotation_matrix
    out = []
    for g in page.get_drawings():
        if abs((g.get("width") or 0) - 0.72) > 0.05:
            continue
        kinds = [it[0] for it in g["items"]]
        if kinds.count("l") >= 24:
            # polygonised ellipse
            pts = [(it[1] * M) for it in g["items"] if it[0] == "l"]
            xs = [q.x for q in pts]
            ys = [q.y for q in pts]
            box = (min(xs), min(ys), max(xs), max(ys))
        elif kinds.count("c") >= 2 and len(kinds) <= 8:
            # rounded slot of lines and Bezier ends (thin style)
            r = g["rect"] * M
            box = (r.x0, r.y0, r.x1, r.y1)
        else:
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        if 12 < w < 26 and 7 < h < (16 if kinds.count("c") else 14) and w > h:
            out.append(box)
    return out


# --------------------------------------------------------- digit reading
GW, GH = 9, 13
ISO_DIRS = [0, 30, 90, 150, 180, 210, 270, 330]


def _unit(deg):
    r = math.radians(deg)
    return (math.cos(r), -math.sin(r))


def _frame(points, origin, u, v):
    det = u[0] * v[1] - u[1] * v[0]
    out = []
    for x, y in points:
        dx, dy = x - origin[0], y - origin[1]
        out.append(((dx * v[1] - dy * v[0]) / det, (u[0] * dy - u[1] * dx) / det))
    return out


def _raster(strokes_st, height, cx):
    half = 0.40 * height
    a = np.asarray(strokes_st, dtype=float).reshape(-1, 2, 2)
    k = np.linspace(0.0, 1.0, 24)[None, :, None]
    pts = (a[:, 0:1, :] + (a[:, 1:2, :] - a[:, 0:1, :]) * k).reshape(-1, 2)
    gx = ((pts[:, 0] - cx + half) / (2 * half) * GW).astype(int)
    gy = ((1.0 - pts[:, 1] / height) * GH).astype(int)
    ok = (gx >= 0) & (gx < GW) & (gy >= 0) & (gy < GH)
    grid = np.zeros((GH + 2, GW + 2))
    grid[gy[ok] + 1, gx[ok] + 1] = 1.0
    blur = grid[1:-1, 1:-1].copy()
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx or dy:
                blur += 0.5 * grid[1 + dy:GH + 1 + dy, 1 + dx:GW + 1 + dx]
    flat = blur.ravel()
    return flat / (np.linalg.norm(flat) or 1.0)


def glyph_vectors(word, u, v):
    """One feature vector per character; paths that overlap along the
    baseline are one character (a '4' is often two paths)."""
    origin = word[0]["c"]
    chars = []
    for g in word:
        st = _frame([p for s in g["strokes"] for p in s], origin, u, v)
        lo, hi = min(s for s, _t in st), max(s for s, _t in st)
        if chars:
            plo, phi, ppts = chars[-1]
            if min(hi, phi) - max(lo, plo) > 0.5 * min(hi - lo, phi - plo) or hi - lo < 1e-6:
                chars[-1] = (min(lo, plo), max(hi, phi), ppts + st)
                continue
        chars.append((lo, hi, st))
    chars.sort(key=lambda c: c[0])
    st_all = [c[2] for c in chars]
    t_min = min(t for st in st_all for _s, t in st)
    t_max = max(t for st in st_all for _s, t in st)
    height = (t_max - t_min) or 1.0
    vecs, widths = [], []
    for st in st_all:
        ss = [s for s, _t in st]
        cx = (min(ss) + max(ss)) / 2
        strokes = [((st[i][0], st[i][1] - t_min), (st[i + 1][0], st[i + 1][1] - t_min))
                   for i in range(0, len(st), 2)]
        vecs.append(_raster(strokes, height, cx))
        widths.append((max(ss) - min(ss)) / height)
    return vecs, widths, height


def load_templates(path=TEMPLATES):
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    return {k: {"np": np.asarray(v["vec"]), "width": v["width"]} for k, v in raw.items()}


def _classify(vec, width, templates):
    best = None
    for label, tv in templates.items():
        sim = float(vec @ tv["np"]) - 0.6 * abs(width - tv["width"])
        if best is None or sim > best[0]:
            best = (sim, label.split("~")[0])
    return best[1], best[0]


def read_word(word, templates, u_deg=None):
    """Best reading over the iso text frames -> (text, score, u_deg, v_deg, height)."""
    if u_deg is not None:
        u_cands = [u_deg]
    elif len(word) > 1:
        a, b = word[0]["c"], word[-1]["c"]
        ang = math.degrees(math.atan2(-(b[1] - a[1]), b[0] - a[0])) % 360
        u_cands = [min(ISO_DIRS, key=lambda d: abs((ang - d + 180) % 360 - 180))]
    else:
        u_cands = ISO_DIRS
    best = None
    for ud in u_cands:
        for vd in ISO_DIRS:
            diff = abs((vd - ud + 180) % 360 - 180)
            if diff < 45 or diff > 135:
                continue
            u, v = _unit(ud), _unit(vd)
            if u[0] * v[1] - u[1] * v[0] >= 0:
                continue
            vecs, widths, h = glyph_vectors(word, u, v)
            labels, scores = [], []
            for vec, w in zip(vecs, widths):
                lab, s = _classify(vec, w, templates)
                labels.append(lab)
                scores.append(s)
            score = sum(scores) / max(len(scores), 1)
            if best is None or score > best[1]:
                best = ("".join(labels), score, ud, vd, h, min(scores, default=0.0))
    return best


# ------------------------------------------------------------ page parse
class Page:
    def __init__(self, page, templates, index):
        self.index = index
        self.W, self.H = page.rect.width, page.rect.height
        self.templates = templates
        self.page = page
        # two CAD export styles: a wide pipe stored as filled triangle pairs
        # ("thick"), or a 0.72 pt pipe polyline with weld dots ("thin")
        self.thick = thick_segments(page)
        self.style = "thick"
        wide = sum(math.dist(a, b) for a, b, w in self.thick
                   if w >= 0.75 and _iso_angle(a, b) and math.dist(a, b) < 500)
        if wide < 700:                    # no wide pipe runs drawn
            self.style = "thin"
            self.dots = weld_dots(page)
            self.pipe_segs = thin_pipe_segments(page, self.dots)
        else:
            self.pipe_segs = [s for s in self.thick if s[2] >= 0.75]
        self._bubbles()
        self._legs()
        self._dims()
        self._supports()
        self._valves()

    def in_area(self, p):
        if self.style == "thin":
            return 25 < p[0] < 0.76 * self.W and 25 < p[1] < 0.80 * self.H
        return 25 < p[0] < 0.76 * self.W and 25 < p[1] < 0.70 * self.H

    # node bubbles
    def _bubbles(self):
        glyphs = glyph_paths(self.page)
        self.bubbles, self.bubble_seq = [], set()
        for e in ellipses(self.page):
            inside = [g for g in glyphs
                      if e[0] < g["c"][0] < e[2] and e[1] < g["c"][1] < e[3]
                      and g["box"][2] - g["box"][0] < 6]
            if not inside or not self.in_area(((e[0] + e[2]) / 2, (e[1] + e[3]) / 2)):
                continue
            inside.sort(key=lambda g: g["c"][0])
            text, score, *_ = read_word(inside, self.templates, u_deg=0)[:2]
            if text.isdigit() and score > 0.85:
                self.bubbles.append({"no": int(text), "score": score, "box": e,
                                     "c": ((e[0] + e[2]) / 2, (e[1] + e[3]) / 2)})
                self.bubble_seq.update(g["seq"] for g in inside)
        self.glyphs = [g for g in glyphs if g["seq"] not in self.bubble_seq]

    # pipe legs
    def _legs(self):
        per = collections.defaultdict(list)          # family -> [(c, t0, t1)]
        for a, b, w in self.pipe_segs:
            if not (self.in_area(a) and self.in_area(b)):
                continue
            L = math.dist(a, b)
            d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
            for fam, (u, _ax) in FAMILIES.items():
                if abs(d[0] * u[0] + d[1] * u[1]) > 0.998:
                    n = (-u[1], u[0])
                    c = (a[0] * n[0] + a[1] * n[1] + b[0] * n[0] + b[1] * n[1]) / 2
                    ta, tb = a[0] * u[0] + a[1] * u[1], b[0] * u[0] + b[1] * u[1]
                    per[fam].append((c, min(ta, tb), max(ta, tb)))
                    break
        legs = []
        for fam, items in per.items():
            u, _ax = FAMILIES[fam]
            n = (-u[1], u[0])
            items.sort()
            groups = []
            for it in items:                          # same line: offset within 1.5 pt
                if groups and abs(it[0] - groups[-1][-1][0]) < 1.5:
                    groups[-1].append(it)
                else:
                    groups.append([it])
            for grp in groups:
                c = sum(g[0] for g in grp) / len(grp)
                spans = sorted((g[1], g[2]) for g in grp)
                cur = list(spans[0])
                # thin style: the line stops at both sides of a valve body
                bridge = 30.0 if self.style == "thin" else 6.0
                for t0, t1 in spans[1:] + [(math.inf, math.inf)]:
                    if t0 - cur[1] <= bridge:
                        cur[1] = max(cur[1], t1)
                        continue
                    p0 = (cur[0] * u[0] + c * n[0], cur[0] * u[1] + c * n[1])
                    p1 = (cur[1] * u[0] + c * n[0], cur[1] * u[1] + c * n[1])
                    legs.append({"fam": fam, "p0": p0, "p1": p1,
                                 "len": cur[1] - cur[0]})
                    cur = [t0, t1]
        if self.style == "thin":
            # a short vertical tail hanging off another pipe (a drain /
            # vent / line drawn for reference) would split the run into a
            # false tee: drop it
            def touches(q, lg):
                return any(o is not lg and (_seg_dist(q, o["p0"], o["p1"]) < 1.5) for o in legs)
            legs = [lg for lg in legs if not (
                lg["fam"] == "Z" and lg["len"] < 25
                and touches(lg["p0"], lg) != touches(lg["p1"], lg))]
            # a branch whose line stops at a valve / flange symbol a little
            # short of the run it tees into: carry it on to that run
            for lg in legs:
                u = FAMILIES[lg["fam"]][0]
                for end in (0, 1):
                    q = lg["p1"] if end else lg["p0"]
                    out_dir = u if end else (-u[0], -u[1])
                    if any(math.dist(q, e) < 3.5 for o in legs if o is not lg for e in (o["p0"], o["p1"])):
                        continue
                    if any(_seg_dist(q, o["p0"], o["p1"]) < 1.5 for o in legs if o is not lg):
                        continue
                    best = None
                    for o in legs:
                        if o is lg or o["fam"] == lg["fam"]:
                            continue
                        uo = FAMILIES[o["fam"]][0]
                        # q + r*out_dir = o.p0 + s*uo
                        r, s = _solve(q, out_dir, (-uo[0], -uo[1]), o["p0"])
                        if 1.5 < r < 35 and 8 < s < o["len"] - 8 and (best is None or r < best[0]):
                            best = (r, s)
                    if best:
                        r = best[0]
                        q2 = (q[0] + out_dir[0] * r, q[1] + out_dir[1] * r)
                        if end:
                            lg["p1"] = q2
                        else:
                            lg["p0"] = q2
                        lg["len"] += r
                        lg["extended"] = True
        # tees: a leg end landing on the inside of another leg splits it
        changed = True
        while changed:
            changed = False
            for lg in list(legs):
                for q in (lg["p0"], lg["p1"]):
                    for other in legs:
                        if other is lg or other["fam"] == lg["fam"]:
                            continue
                        u = FAMILIES[other["fam"]][0]
                        t = (q[0] - other["p0"][0]) * u[0] + (q[1] - other["p0"][1]) * u[1]
                        # both run halves must be real pipe, not a symbol
                        # stroke the branch happens to touch
                        if not 8.0 < t < other["len"] - 8.0:
                            continue
                        foot = (other["p0"][0] + u[0] * t, other["p0"][1] + u[1] * t)
                        if math.dist(foot, q) > 1.5:
                            continue
                        legs.remove(other)
                        legs.append({"fam": other["fam"], "p0": other["p0"], "p1": foot, "len": t})
                        legs.append({"fam": other["fam"], "p0": foot, "p1": other["p1"],
                                     "len": other["len"] - t})
                        changed = True
                        break
                    if changed:
                        break
                if changed:
                    break
        # vertices: cluster leg ends
        verts = []

        def vid(p):
            for i, v in enumerate(verts):
                if math.dist(v["p"], p) < 3.5:
                    v["pts"].append(p)
                    return i
            verts.append({"p": p, "pts": [p], "legs": []})
            return len(verts) - 1

        for k, leg in enumerate(legs):
            leg["v"] = [vid(leg["p0"]), vid(leg["p1"])]
        # keep only components that carry node bubbles (drops the north
        # arrow, the axis triad and stray symbols)
        adj = collections.defaultdict(set)
        for k, leg in enumerate(legs):
            adj[leg["v"][0]].add(leg["v"][1])
            adj[leg["v"][1]].add(leg["v"][0])
        comp, cid = {}, 0
        for s in range(len(verts)):
            if s in comp:
                continue
            stack = [s]
            comp[s] = cid
            while stack:
                x = stack.pop()
                for y in adj[x]:
                    if y not in comp:
                        comp[y] = cid
                        stack.append(y)
            cid += 1
        near = collections.Counter()
        for b in self.bubbles:
            best = min(range(len(legs)), key=lambda k: _seg_dist(b["c"], legs[k]["p0"], legs[k]["p1"]),
                       default=None)
            if best is not None and _seg_dist(b["c"], legs[best]["p0"], legs[best]["p1"]) < 40:
                near[comp[legs[best]["v"][0]]] += 1
        keep = {c for c, n in near.items() if n >= 2}
        if self.style == "thin":
            # only pipe carries weld dots, so every component is pipe; drop
            # stubs too short to matter
            total = collections.Counter()
            for lg in legs:
                total[comp[lg["v"][0]]] += lg["len"]
            keep = {c for c, L in total.items() if L > 20}
        self.legs = [lg for lg in legs if comp[lg["v"][0]] in keep and lg["len"] > 1.0]
        for k, lg in enumerate(self.legs):
            for vi in lg["v"]:
                verts[vi]["legs"].append(k)
        self.verts = verts

    # dimensions
    def _dims(self):
        words = [w for w in tokens(self.glyphs) if self.in_area(w[0]["c"])]
        read = []
        for w in words:
            text, score, ud, vd, h, worst = read_word(w, self.templates)
            read.append((w, text, score if worst > 0.86 else min(score, 0.85), ud, vd, h))
        self.dims = []
        for w, text, score, ud, vd, h in read:
            fam = TEXT_FAMILY.get(ud % 180)
            if fam is None or score < 0.9 or not text.isdigit() or not 2 <= len(text) <= 5:
                continue
            val = int(text)
            if not 10 <= val <= 30000:
                continue
            u = _unit(ud)
            # a number that follows letters on the same baseline is a label
            # ("BOP EL 5420"), not a dimension
            first = w[0]["c"]
            label = False
            for w2, text2, score2, ud2, _vd2, h2 in read:
                if w2 is w or (score2 >= 0.9 and text2.isdigit()):
                    continue
                # real text: several characters, same direction and size
                if len(w2) < 2 or ud2 != ud or abs(h2 - h) > 0.35 * h:
                    continue
                last = w2[-1]["c"]
                dx, dy = first[0] - last[0], first[1] - last[1]
                along = dx * u[0] + dy * u[1]
                perp = abs(-dx * u[1] + dy * u[0])
                if 0 < along < 3.5 * h and perp < 0.6 * h:
                    label = True
                    break
            # "EL. 3811", "HOS-65A": a dot or dash right before the number
            if not label:
                for g in self.glyphs:
                    bw, bh = g["box"][2] - g["box"][0], g["box"][3] - g["box"][1]
                    if math.hypot(bw, bh) > 0.6 * h or g in w:
                        continue
                    dx, dy = first[0] - g["c"][0], first[1] - g["c"][1]
                    along = dx * u[0] + dy * u[1]
                    perp = -dx * u[1] + dy * u[0]
                    if not (0 < along < 2.6 * h and abs(perp) < 0.7 * h):
                        continue
                    # ... and the dot ends a word: a full-height character
                    # stands just before it on the same baseline
                    for g2 in self.glyphs:
                        if g2 is g or g2 in w:
                            continue
                        size = max(g2["box"][2] - g2["box"][0], g2["box"][3] - g2["box"][1])
                        dx2, dy2 = first[0] - g2["c"][0], first[1] - g2["c"][1]
                        al2 = dx2 * u[0] + dy2 * u[1]
                        pp2 = -dx2 * u[1] + dy2 * u[0]
                        if 0.6 * h < size < 1.4 * h and along < al2 < along + 2.0 * h and abs(pp2) < 0.5 * h:
                            label = True
                            break
                    if label:
                        break
            if label:
                continue
            cx = sum(g["c"][0] for g in w) / len(w)
            cy = sum(g["c"][1] for g in w) / len(w)
            self.dims.append({"val": val, "fam": fam, "c": (cx, cy),
                              "v": _unit(vd), "text": text})
        # each dimension to the nearest parallel leg, projected along the
        # text's up direction (= the extension-line direction)
        for lg in self.legs:
            lg["dims"] = []
        for d in self.dims:
            best = None
            for lg in self.legs:
                if lg["fam"] != d["fam"]:
                    continue
                u = FAMILIES[lg["fam"]][0]
                t, s = _solve(lg["p0"], u, d["v"], d["c"])
                if -12 <= t <= lg["len"] + 12 and abs(s) <= 50:
                    if best is None or abs(s) < best[0]:
                        best = (abs(s), lg, t)
            if best:
                t_d = min(max(best[2], 0.0), best[1]["len"])
                best[1]["dims"].append((t_d, d["val"]))
                d["leg"] = best[1]
                span = self._dim_span(best[1], d)
                if span:
                    best[1].setdefault("spans", {})[(t_d, d["val"])] = span
        for lg in self.legs:
            ds = sorted(lg["dims"])
            vals = [v for _t, v in ds]
            # an overall dimension repeated over its chain
            for i, v in enumerate(vals):
                if len(vals) > 2 and abs(v - (sum(vals) - v)) <= 1:
                    ds.pop(i)
                    break
            lg["dims"] = ds
            lg["mm"] = float(sum(v for _t, v in ds)) if ds else None
            lg["how"] = "dim" if ds else None
        # "(ALL TYP.)": an undimensioned leg copies a nearby parallel leg of
        # the same drawn length
        for lg in self.legs:
            if lg["mm"] is not None:
                continue
            mid = lambda g: ((g["p0"][0] + g["p1"][0]) / 2, (g["p0"][1] + g["p1"][1]) / 2)
            cands = [g for g in self.legs if g is not lg and g["how"] == "dim"
                     and g["fam"] == lg["fam"] and abs(g["len"] - lg["len"]) < 0.05 * lg["len"]
                     and math.dist(mid(g), mid(lg)) < 120]
            if cands:
                g = min(cands, key=lambda g: math.dist(mid(g), mid(lg)))
                lg["mm"], lg["how"] = g["mm"], "typ"
                lg["dims"] = [(lg["len"] * t / g["len"], v) for t, v in g["dims"]]
        # a free end with dimensions continuing beyond it (pipe drawn
        # through a valve / flange set): extend the leg by those values
        for lg in self.legs:
            u = FAMILIES[lg["fam"]][0]
            for end in (0, 1):
                if len(self.verts[lg["v"][end]]["legs"]) != 1:
                    continue
                extra = []
                for d in self.dims:
                    if d["fam"] != lg["fam"] or "leg" in d:
                        continue
                    t, s = _solve(lg["p0"], u, d["v"], d["c"])
                    beyond = -t if end == 0 else t - lg["len"]
                    if 0 < beyond < 90 and abs(s) <= 45:
                        extra.append((beyond, d))
                if extra:
                    extra.sort(key=lambda e: e[0])
                    lg.setdefault("ext", {})[end] = [(b, d["val"]) for b, d in extra]
                    for _b, d in extra:
                        d["leg"] = lg
            # fold the extension into the leg: lengthen the drawn leg past
            # the last text and add the values to the dimension chain
            ext = lg.get("ext")
            if not ext:
                continue
            if lg["mm"] is None:
                lg["mm"], lg["dims"] = 0.0, []
            dims = list(lg["dims"]) or [(lg["len"] / 2, None)]
            if 1 in ext:
                ts = [lg["len"] + b for b, _v in ext[1]]
                new_len = ts[-1] + (ts[-1] - (ts[-2] if len(ts) > 1 else lg["len"]))
                dims += [(t, v) for t, (_b, v) in zip(ts, ext[1])]
                lg["p1"] = (lg["p0"][0] + u[0] * new_len, lg["p0"][1] + u[1] * new_len)
                lg["len"] = new_len
            if 0 in ext:
                ts = [-b for b, _v in ext[0]]
                first = ts[-1] - ((ts[-2] if len(ts) > 1 else 0.0) - ts[-1])
                dims = [(t, v) for t, (_b, v) in zip(ts, ext[0])] + dims
                dims = [(t - first, v) for t, v in dims]
                lg["p0"] = (lg["p0"][0] + u[0] * first, lg["p0"][1] + u[1] * first)
                lg["len"] -= first
            lg["dims"] = sorted((t, v) for t, v in dims if v is not None)
            lg["mm"] = float(sum(v for _t, v in lg["dims"]))
            lg["how"] = "dim+ext"

    # rest supports: short vertical 0.6 pt arrows whose tip touches a leg
    def _supports(self):
        self.supports = []
        if self.style == "thin":
            # shafts are plain strokes; an arrow has a filled head at its tip
            M = self.page.rotation_matrix
            heads = []
            for g in self.page.get_drawings():
                if g.get("fill") is None:
                    continue
                pts = [((it[k] * M).x, (it[k] * M).y) for it in g["items"] if it[0] == "l" for k in (1, 2)]
                if pts:
                    heads.append(pts)
            dotset = getattr(self, "dots", [])
            cands = []
            for a, b in self._line_strokes():
                if abs(a[0] - b[0]) > 0.3 or not 6 < math.dist(a, b) < 40:
                    continue
                for tip in (a, b):
                    if any(math.dist(tip, d) < 2.5 for d in dotset):
                        continue
                    if any(all(math.dist(p, tip) < 7 for p in h)
                           and max(abs(p[1] - tip[1]) for p in h) > 2 for h in heads):
                        cands.append((a, b, 0.6, tip))
                        break
            # shafts drawn as thin filled bars, as in the thick style
            cands += [(a, b, w, None) for a, b, w in self.thick]
        else:
            cands = [(a, b, w, None) for a, b, w in thick_segments(self.page)]
        for a, b, w, head in cands:
            if not 0.42 <= w < 0.75:
                continue
            L = math.dist(a, b)
            if not 6 < L < (40 if self.style == "thin" else 30) or abs(a[0] - b[0]) > 0.3:
                continue
            # a stroke in line with a vertical pipe is pipe / symbol, not
            # a support arrow
            if any(lg["fam"] == "Z" and abs(lg["p0"][0] - a[0]) < 0.8
                   and min(lg["p0"][1], lg["p1"][1]) - 2 < max(a[1], b[1])
                   and max(lg["p0"][1], lg["p1"][1]) + 2 > min(a[1], b[1]) for lg in self.legs):
                continue
            best = None
            # a rest arrow points up at the pipe from below; a hanger rod
            # points down at it from above
            for tip, base, below in ((a, b, True), (b, a, True), (a, b, False), (b, a, False)):
                if below != (tip[1] < base[1]):
                    continue
                if head is not None and tip != head:
                    continue                  # the arrowhead must be at the pipe
                if not below and best is not None:
                    break                     # a rest from below wins
                for k, lg in enumerate(self.legs):
                    if lg["fam"] == "Z":
                        continue
                    u = FAMILIES[lg["fam"]][0]
                    t = (tip[0] - lg["p0"][0]) / u[0]
                    if not -1 <= t <= lg["len"] + 1:
                        continue
                    gap = tip[1] - (lg["p0"][1] + u[1] * t)
                    if not below:
                        gap = -gap
                    # thin style: the arrow tip is drawn onto the pipe line
                    lo_gap = -1.5 if self.style == "thin" else 0.0
                    if lo_gap <= gap < 7 and (best is None or abs(gap) < abs(best[0])):
                        best = (gap, k, t, tip, base, below)
            if best:
                _g, k, t, tip, base, below = best
                lg = self.legs[k]
                u = FAMILIES[lg["fam"]][0]
                q = (lg["p0"][0] + u[0] * t, lg["p0"][1] + u[1] * t)
                if any(math.dist(q, s["p"]) < 1.0 for s in self.supports):
                    continue
                self.supports.append({"leg": k, "t": t, "p": q, "tip": tip,
                                      "base": base, "page": self.index,
                                      "from_above": not below})
        self._classify_supports()

    def _valves(self):
        """In-line valves: a bow-tie outline (one quad path) with a solid
        dot (a fan of small filled triangles) at its centre on a pipe line."""
        M = self.page.rotation_matrix
        if self.style == "thin":
            self._valves_thin()
            return
        fan = collections.defaultdict(list)          # shared vertex -> others
        bows = []
        for g in self.page.get_drawings():
            kinds = [it[0] for it in g["items"]]
            if g.get("fill") is not None and (g.get("width") or 0) == 0 and kinds == ["l"] * 3:
                pts = [((it[1] * M).x, (it[1] * M).y) for it in g["items"]]
                if max(math.dist(a, b) for a in pts for b in pts) < 3.5:
                    for p in pts:
                        fan[(round(p[0], 1), round(p[1], 1))].append(pts)
            elif kinds == ["qu"] and abs((g.get("width") or 0) - 0.72) < 0.05:
                r = g["rect"] * M
                if 6 < max(r.width, r.height) < 30:
                    bows.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
        dots = []
        for c, tris in fan.items():
            if len(tris) < 8:
                continue
            rad = max(math.dist(c, p) for t in tris for p in t)
            if rad >= 2.0 and all(math.dist(c, d) > 1 for d in dots):
                dots.append(c)
        self.valves = []
        for c in dots:
            if not any(math.dist(c, b) < 4 for b in bows):
                continue
            for k, lg in enumerate(self.legs):
                u = FAMILIES[lg["fam"]][0]
                t, s = _solve(lg["p0"], u, (-u[1], u[0]), c)
                # the pipe line may stop at the valve flange
                if abs(s) < 1.5 and -25 < t < lg["len"] + 25:
                    self.valves.append({"leg": k, "t": min(max(t, 0.0), lg["len"]), "p": c})
                    break

    def leader_targets(self):
        """Where each bubble's leader line points: a stroke leaving the
        ellipse outline; its far end is the node."""
        if getattr(self, "_leaders", None) is not None:
            return self._leaders
        self._leaders = {}
        for bi, bb in enumerate(self.bubbles):
            x0, y0, x1, y1 = bb["box"]
            cx, cy = bb["c"]
            rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
            best = None
            for a, b in self._line_strokes():
                L = math.dist(a, b)
                if L < 4 or L > 120:
                    continue
                for near, far in ((a, b), (b, a)):
                    r = math.hypot((near[0] - cx) / rx, (near[1] - cy) / ry)
                    rf = math.hypot((far[0] - cx) / rx, (far[1] - cy) / ry)
                    if 0.85 < r < 1.25 and rf > 1.5 and (best is None or abs(r - 1) < best[0]):
                        best = (abs(r - 1), far)
            if best:
                self._leaders[bi] = best[1]
        return self._leaders

    def _valves_thin(self):
        """Thin style: a valve body is two open triangles (3-stroke paths)
        mirrored about a point on the pipe line, their axis along the pipe."""
        M = self.page.rotation_matrix
        tris = []
        for g in self.page.get_drawings():
            if g.get("fill") is not None or abs((g.get("width") or 0) - 0.72) > 0.05:
                continue
            its = g["items"]
            if len(its) != 3 or any(it[0] != "l" for it in its):
                continue
            pts = [((it[k] * M).x, (it[k] * M).y) for it in its for k in (1, 2)]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            if not 3 < max(max(xs) - min(xs), max(ys) - min(ys)) < 16:
                continue
            tris.append((sum(xs) / len(xs), sum(ys) / len(ys)))
        self.valves = []
        for i in range(len(tris)):
            for j in range(i + 1, len(tris)):
                a, b = tris[i], tris[j]
                L = math.dist(a, b)
                if not 3 < L < 16:
                    continue
                c = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                for k, lg in enumerate(self.legs):
                    u = FAMILIES[lg["fam"]][0]
                    if abs(d[0] * u[0] + d[1] * u[1]) < 0.9:
                        continue
                    t, s = _solve(lg["p0"], u, (-u[1], u[0]), c)
                    if abs(s) < 2.5 and 2 < t < lg["len"] - 2:
                        if all(math.dist(c, v["p"]) > 6 for v in self.valves):
                            self.valves.append({"leg": k, "t": t, "p": c})
                        break

    def _line_strokes(self):
        if getattr(self, "_strokes", None) is None:
            M = self.page.rotation_matrix
            self._strokes = []
            for g in self.page.get_drawings():
                if g.get("fill") is not None:
                    continue
                for it in g["items"]:
                    if it[0] == "l":
                        a, b = it[1] * M, it[2] * M
                        self._strokes.append(((a.x, a.y), (b.x, b.y)))
        return self._strokes

    def _dim_span(self, lg, d):
        """Where the dimension line under a text starts and ends along the
        leg (its ends sit on the extension lines)."""
        u = FAMILIES[lg["fam"]][0]
        v = d["v"]
        t_d, s_d = _solve(lg["p0"], u, v, d["c"])
        pieces = []
        for a, b in self._line_strokes():
            L = math.dist(a, b)
            if L < 3:
                continue
            if abs(((b[0] - a[0]) * u[0] + (b[1] - a[1]) * u[1]) / L) < 0.999:
                continue
            ta, sa = _solve(lg["p0"], u, v, a)
            tb, sb = _solve(lg["p0"], u, v, b)
            s = (sa + sb) / 2
            if abs(s - s_d) > 5 or abs(s) < 1.0:      # not the pipe itself
                continue
            pieces.append((min(ta, tb), max(ta, tb), s))
        # extension lines: strokes along v reaching from the pipe side to
        # this dimension line
        ext = lg.setdefault("ext_lines", set())
        for a, b in self._line_strokes():
            L = math.dist(a, b)
            if L < 3 or abs(((b[0] - a[0]) * v[0] + (b[1] - a[1]) * v[1]) / L) < 0.999:
                continue
            ta, sa = _solve(lg["p0"], u, v, a)
            tb, sb = _solve(lg["p0"], u, v, b)
            if abs(ta - tb) > 0.5 or not -1 <= ta <= lg["len"] + 1:
                continue
            lo, hi = min(sa, sb), max(sa, sb)
            if lo - 3 <= s_d <= hi + 3 or lo - 3 <= 0 <= hi + 3:
                if min(abs(lo), abs(hi)) < abs(s_d) + 3:
                    ext.add(round(ta, 1))
        inside = [p for p in pieces if p[0] - 0.5 <= t_d <= p[1] + 0.5]
        if inside:
            p = min(inside, key=lambda p: abs(p[2] - s_d))
            return (p[0], p[1])
        left = [p for p in pieces if p[1] <= t_d and t_d - p[1] < 30]
        right = [p for p in pieces if p[0] >= t_d and p[0] - t_d < 30]
        if left and right:
            lp = max(left, key=lambda p: p[1])
            rp = min((p for p in right if abs(p[2] - lp[2]) < 0.5), key=lambda p: p[0], default=None)
            if rp:
                return (lp[0], rp[1])
        return None

    def _classify_supports(self):
        """Legend symbol at each support arrow.

        Guide / stopper arrows are short strokes that point at the arrow
        shaft without crossing it: across the pipe (the other horizontal iso
        direction) = lateral, along the pipe = axial.  A spring is a zigzag
        on the shaft.  Rules fitted on the HOR-80A sheets: rest, guide and
        3-way checked against the reference PCF; hanger, spring and stopper
        follow the legend but had no example to check against."""
        M = self.page.rotation_matrix
        strokes = []
        for g in self.page.get_drawings():
            if g.get("fill") is not None:
                continue
            for it in g["items"]:
                if it[0] == "l":
                    a, b = it[1] * M, it[2] * M
                    strokes.append(((a.x, a.y), (b.x, b.y)))

        def family(a, b):
            ang = math.degrees(math.atan2(-(b[1] - a[1]), b[0] - a[0])) % 180
            for fam, k in (("Y", 30), ("Z", 90), ("X", 150)):
                if min(abs(ang - k), 180 - abs(ang - k)) < 8:
                    return fam
            return None

        for s in self.supports:
            tip, base = s["tip"], s["base"]
            x0 = base[0]
            lo, hi = min(tip[1], base[1]), max(tip[1], base[1])
            pipe_fam = self.legs[s["leg"]]["fam"]
            lat_fam = "Y" if pipe_fam == "X" else "X"
            lat = ax = zig = 0
            for a, b in strokes:
                L = math.dist(a, b)
                if not 1.0 < L < (24 if self.style == "thin" else 12) or abs(b[0] - a[0]) < 1e-6:
                    continue
                f = family(a, b)
                crosses = min(a[0], b[0]) < x0 - 0.5 and max(a[0], b[0]) > x0 + 0.5
                y = a[1] + (x0 - a[0]) / (b[0] - a[0]) * (b[1] - a[1])
                if self.style == "thin":
                    # thin style: one line across the shaft with an
                    # arrowhead on each side (guide / stopper)
                    if crosses and f in (lat_fam, pipe_fam) and lo + 1.5 <= y <= hi + 1.0 and L > 5:
                        if f == lat_fam:
                            lat += 3
                        else:
                            ax += 3
                        continue
                if L > 12:
                    continue
                if f is None:
                    # zigzag: short oblique strokes across the shaft
                    if crosses and L < 5 and lo + 1 < y < hi - 1:
                        zig += 1
                    continue
                # symbol arrows meet the shaft between pipe and base; the
                # dimension line (and its arrowheads) sits at the base
                end_y = base[1]
                if crosses or not lo + 1.5 <= y <= hi - 1.5 or abs(y - end_y) < 2.5:
                    continue
                if min(abs(a[0] - x0), abs(b[0] - x0)) > 7:
                    continue
                if f == lat_fam:
                    lat += 1
                elif f == pipe_fam:
                    ax += 1
            s["strokes"] = (lat, ax, zig)
            if zig >= 4:
                code = "VARIABLE-SPRING" if s["from_above"] else "SPRING-SUPPORT"
            elif s["from_above"]:
                code = "RIGID-HANGER"
            elif lat >= 3 and ax >= 2:
                code = "3-WAY"
            elif lat >= 3:
                code = "GUIDE-REST"
            elif ax >= 3:
                code = "DIR-STOPPER"
            elif ax == 2:
                code = "ONE-DIR-STOPPER"
            else:
                code = "RESTING"
            s["code"] = code
            s["guide"] = code in ("GUIDE-REST", "3-WAY")


def _seg_dist(p, a, b):
    ax, ay = b[0] - a[0], b[1] - a[1]
    L2 = ax * ax + ay * ay or 1e-9
    t = max(0.0, min(1.0, ((p[0] - a[0]) * ax + (p[1] - a[1]) * ay) / L2))
    return math.dist(p, (a[0] + t * ax, a[1] + t * ay))


def _solve(p0, u, v, q):
    """q = p0 + t*u + s*v -> (t, s)."""
    det = u[0] * v[1] - u[1] * v[0]
    dx, dy = q[0] - p0[0], q[1] - p0[1]
    return (dx * v[1] - dy * v[0]) / det, (u[0] * dy - u[1] * dx) / det


# --------------------------------------------------------------- route
def leg_knots(lg, scale):
    """Drawn position along the leg -> mm (piecewise linear through the
    dimension breakpoints)."""
    L = lg["len"]
    if not lg["dims"]:
        return [(0.0, 0.0), (L, L * scale)]
    ms = [t for t, _v in lg["dims"]]
    vals = [v for _t, v in lg["dims"]]
    spans = [lg.get("spans", {}).get(dv) for dv in lg["dims"]]
    knots = [(0.0, 0.0)]
    cum = 0.0
    for i, v in enumerate(vals[:-1]):
        cum += v
        # boundary between two chained dimensions: where their dimension
        # lines meet (an extension line); else midway between the texts
        ext = lg.get("ext_lines") or set()
        if spans[i] and spans[i + 1]:
            cands = [spans[i][1], spans[i + 1][0]]
            on_ext = [c for c in cands if any(abs(c - e) < 1.5 for e in ext)]
            if abs(cands[0] - cands[1]) < 2 or len(on_ext) != 1:
                b = sum(cands) / 2
            else:
                b = on_ext[0]                  # a dimension line drawn in pieces
        elif spans[i]:
            b = spans[i][1]
        elif spans[i + 1]:
            b = spans[i + 1][0]
        else:
            b = (ms[i] + ms[i + 1]) / 2
        b = min(max(b, knots[-1][0] + 1e-3), L)
        knots.append((b, cum))
    knots.append((L, cum + vals[-1]))
    return knots


def drawn_to_mm(knots, t):
    for (t0, m0), (t1, m1) in zip(knots, knots[1:]):
        if t <= t1 or (t1, m1) == knots[-1]:
            f = 0.0 if t1 == t0 else (t - t0) / (t1 - t0)
            return m0 + f * (m1 - m0)
    return knots[-1][1]


def convert(pdf_path, bore=80.0, od=88.9, templates=None):
    templates = templates or load_templates()
    doc = fitz.open(pdf_path)
    pages = [Page(doc[i], templates, i) for i in range(doc.page_count)]
    ratios = [lg["mm"] / lg["len"] for p in pages for lg in p.legs if lg["mm"] and lg["len"] > 15]
    scale = float(np.median(ratios)) if ratios else 30.0
    notes = []

    # free ends get the bubble number next to them; repeated numbers join
    ends = []
    for p in pages:
        for vi, v in enumerate(p.verts):
            if len(v["legs"]) == 1:
                b = min(p.bubbles, key=lambda b: math.dist(b["c"], v["p"]), default=None)
                no = b["no"] if b and math.dist(b["c"], v["p"]) < 40 else None
                ends.append((p.index, vi, no))
    by_no = collections.defaultdict(list)
    for e in ends:
        if e[2] is not None:
            by_no[e[2]].append(e)
    twin = {}

    def end_fam(e):
        p = pages[e[0]]
        return p.legs[p.verts[e[1]]["legs"][0]]["fam"]

    for no, es in by_no.items():
        # a break / continuation joins two ends of the same straight line
        if len(es) == 2 and end_fam(es[0]) == end_fam(es[1]):
            twin[es[0][:2]] = es[1][:2]
            twin[es[1][:2]] = es[0][:2]
    # a leg cut by a break mark carries its dimension on one side only
    for a_end, b_end in twin.items():
        la = pages[a_end[0]].legs[pages[a_end[0]].verts[a_end[1]]["legs"][0]]
        lb = pages[b_end[0]].legs[pages[b_end[0]].verts[b_end[1]]["legs"][0]]
        if la["fam"] == lb["fam"] and la["mm"] is None and lb["mm"] is not None:
            la["mm"], la["how"] = 0.0, "break"
    loose = [e for e in ends if e[:2] not in twin]
    loose.sort(key=lambda e: (e[0], e[2] is None, e[2] or 0))
    if not loose and not any(p.legs for p in pages):
        raise ValueError("no pipe found in the drawing")

    # depth-first walk; branches at tees are followed after the straight
    # run.  Each connected network (usually one per sheet/line) is a group.
    pos = {}
    groups = []
    seen_legs = set()

    def walk(cur, route, came_fam):
        stack = [(cur, came_fam)]
        while stack:
            cur, came_fam = stack.pop()
            p = pages[cur[0]]
            nxt = [k for k in p.verts[cur[1]]["legs"] if (cur[0], k) not in seen_legs]
            # straight on first: it is pushed last, so popped first
            nxt.sort(key=lambda k: p.legs[k]["fam"] == came_fam)
            if not nxt and cur in twin and twin[cur] not in pos:
                pos[twin[cur]] = pos[cur].copy()
                route.append(("join", cur, twin[cur]))
                stack.append((twin[cur], came_fam))
                continue
            for k in nxt:
                if (cur[0], k) in seen_legs:
                    continue
                seen_legs.add((cur[0], k))
                lg = p.legs[k]
                a, b = lg["v"]
                to = b if a == cur[1] else a
                u, ax = FAMILIES[lg["fam"]]
                dp = (p.verts[to]["p"][0] - p.verts[cur[1]]["p"][0],
                      p.verts[to]["p"][1] - p.verts[cur[1]]["p"][1])
                sign = 1.0 if dp[0] * u[0] + dp[1] * u[1] > 0 else -1.0
                mm = lg["mm"]
                if mm is None:
                    mm = round(lg["len"] * scale / 10) * 10
                    notes.append(f"sheet {cur[0] + 1}: {lg['fam']} leg without dimension, "
                                 f"scaled {lg['len']:.0f} pt -> {mm:.0f} mm")
                lg["mm_used"] = mm
                if (cur[0], to) not in pos:
                    pos[(cur[0], to)] = pos[cur] + sign * mm * np.asarray(ax, float)
                route.append(("leg", cur[0], k, cur[1], to, sign))
                stack.append(((cur[0], to), lg["fam"]))

    # the walk of each network starts at an end of its longest path; of
    # the two, the vertical one (an equipment nozzle riser) is preferred
    import heapq

    def neighbours(node):
        p = pages[node[0]]
        for k in p.verts[node[1]]["legs"]:
            lg = p.legs[k]
            to = lg["v"][1] if lg["v"][0] == node[1] else lg["v"][0]
            yield (node[0], to), (lg["mm"] if lg["mm"] is not None else lg["len"] * scale)
        if node in twin:
            yield twin[node], 0.0

    def dists(src):
        dist, heap = {src: 0.0}, [(0.0, src)]
        while heap:
            d0, n = heapq.heappop(heap)
            if d0 > dist[n]:
                continue
            for m, w in neighbours(n):
                if d0 + w < dist.get(m, math.inf):
                    dist[m] = d0 + w
                    heapq.heappush(heap, (d0 + w, m))
        return dist

    loose_nodes = [e[:2] for e in loose]
    starts, done = [], set()
    for e in loose_nodes:
        if e in done:
            continue
        d0 = dists(e)
        comp = [n for n in loose_nodes if n in d0]
        a = max(comp, key=d0.get)
        da = dists(a)
        b = max(comp, key=da.get)

        def is_z(n):
            p = pages[n[0]]
            return p.legs[p.verts[n[1]]["legs"][0]]["fam"] == "Z"
        starts.append(sorted({a, b}, key=lambda n: (not is_z(n), loose_nodes.index(n)))[0])
        done.update(comp)
    starts += loose_nodes
    for p in pages:                                  # closed loops, if any
        starts += [(p.index, lg["v"][0]) for lg in p.legs]
    for st in starts:
        p = pages[st[0]]
        if all((st[0], k) in seen_legs for k in p.verts[st[1]]["legs"]):
            continue
        pos.setdefault(st, np.zeros(3))
        route = []
        walk(st, route, None)
        if any(r[0] == "leg" for r in route):
            groups.append(route)
    return pages, groups, pos, notes, scale


# ------------------------------------------------------------ PCF writer
def _support_name(p, s):
    """Node number of a support: the bubble whose leader line points at it,
    else the bubble drawn straight below the arrow base, else the nearest."""
    best = None
    for bi, tgt in p.leader_targets().items():
        d = min(math.dist(tgt, s["tip"]), math.dist(tgt, s["p"]))
        if d < 6 and (best is None or d < best[0]):
            best = (d, p.bubbles[bi])
    if best:
        return best[1]["no"]
    below = [bb for bb in p.bubbles
             if abs(bb["c"][0] - s["base"][0]) < 8 and 0 < bb["c"][1] - s["base"][1] < 45]
    bub = min(below, key=lambda bb: bb["c"][1], default=None) or min(
        p.bubbles, key=lambda bb: math.dist(bb["c"], s["p"]), default=None)
    return bub["no"] if bub and math.dist(bub["c"], s["p"]) < 70 else None


def to_pcf(pdf_path, bore=80.0, od=88.9, name=None, gap=0.0,
           valve_type="GATE", valve_class=150, anchors="start"):
    """Convert every pipe network of the PDF.  Returns a list of results,
    one per network: dict(text, name, route, supports, notes) plus the
    shared pages / positions."""
    pages, groups, pos, notes, scale = convert(pdf_path, bore, od)
    base = name or os.path.splitext(os.path.basename(pdf_path))[0]
    out = []
    for gi, route in enumerate(groups):
        gname = base if len(groups) == 1 else f"{base}-{gi + 1}"
        text, sups, gnotes = _group_pcf(pages, route, pos, scale, bore, od, gname, gap,
                                        valve_type, valve_class, anchors)
        out.append({"text": text, "name": gname, "route": route, "supports": sups,
                    "notes": gnotes, "pages": sorted({s[1] for s in route if s[0] == "leg"})})
    return out, pages, pos, notes


def _group_pcf(pages, route, pos, scale, bore, od, gname, gap, valve_type, valve_class, anchors):
    R = 1.5 * {80: 76.2}.get(int(bore), bore)       # long-radius elbow
    from stress import valves as vlv
    nps = min(vlv.SIZES, key=lambda n: abs(n * 25.4 - bore))
    vdata = vlv.lookup(valve_type, valve_class, nps)
    notes = []
    runs = []                  # dict(A, B, brk, valves, sup)
    supports = []
    for step in route:
        if step[0] != "leg":
            continue
        _t, pi, k, va, vb, sign = step
        p = pages[pi]
        lg = p.legs[k]
        A, B = pos[(pi, va)], pos[(pi, vb)]
        L = float(np.linalg.norm(B - A))
        if L < 0.5:
            continue                       # zero piece at a break mark
        d = (B - A) / L
        knots = leg_knots(lg, lg["mm_used"] / lg["len"] if not lg["dims"] else scale)
        total = knots[-1][1] or 1.0
        f = L / total
        forward = lg["v"][0] == va

        def along(t):
            m = drawn_to_mm(knots, t) * f
            return m if forward else L - m

        breaks = sorted({round(m * f if forward else L - m * f, 1) for _t2, m in knots[1:-1]})
        for s in p.supports:
            if s["leg"] != k:
                continue
            m = along(s["t"])
            near = min(breaks + [0.0, L], key=lambda x: abs(x - m))
            if abs(near - m) < min(0.08 * L, 400.0):
                m = near
            elif min(abs(s["t"]), abs(lg["len"] - s["t"])) < 4.0:
                m = 0.0 if (abs(s["t"]) < 4.0) == forward else L
            s["dir3"] = d
            supports.append((A + d * m, _support_name(p, s), s))
            if 0 < m < L:
                breaks.append(round(m, 1))
        valves = []
        kmm = sorted((x * f if forward else L - x * f) for _t2, x in knots)
        for v in p.valves:
            if v["leg"] != k:
                continue
            m = min(max(along(v["t"]), 0.01), L - 0.01)
            lo = max((x for x in kmm if x <= m + 1e-6), default=0.0)
            hi = min((x for x in kmm if x > m + 1e-6), default=L)
            if hi - lo > 1.5 * vdata["face"] or p.style == "thin":
                # no face-to-face dimension around it: catalogue length
                lo, hi = max(m - vdata["face"] / 2, 0.0), min(m + vdata["face"] / 2, L)
                notes.append(f"valve on sheet {pi + 1}: face-to-face {vdata['face']:.0f} mm "
                             f"from the {valve_type} {valve_class}# catalogue (not dimensioned)")
            valves.append((lo, hi))
            breaks += [round(lo, 1), round(hi, 1)]
        runs.append({"A": A, "B": B, "brk": breaks, "valves": valves})

    # merge collinear runs meeting end to start at a vertex with no branch
    key = lambda v: tuple(np.round(v, 1))
    def degree_map():
        deg = collections.defaultdict(list)
        for i, r in enumerate(runs):
            deg[key(r["A"])].append((i, 0))
            deg[key(r["B"])].append((i, 1))
        return deg
    merged = True
    while merged:
        merged = False
        deg = degree_map()
        for vk, inc in deg.items():
            if len(inc) != 2:
                continue
            (i, ei), (j, ej) = inc
            if i == j:
                continue
            ri, rj = runs[i], runs[j]
            di = (ri["B"] - ri["A"]) / np.linalg.norm(ri["B"] - ri["A"])
            dj = (rj["B"] - rj["A"]) / np.linalg.norm(rj["B"] - rj["A"])
            if np.linalg.norm(np.cross(di, dj)) > 1e-6:
                continue
            # orient both so that i ends where j starts
            def flip(r):
                L = float(np.linalg.norm(r["B"] - r["A"]))
                return {"A": r["B"], "B": r["A"], "brk": [L - x for x in r["brk"]],
                        "valves": [(L - h, L - l) for l, h in r["valves"]]}
            if ei == 0:
                ri = flip(ri)
            if ej == 1:
                rj = flip(rj)
            Li = float(np.linalg.norm(ri["B"] - ri["A"]))
            new = {"A": ri["A"], "B": rj["B"],
                   "brk": ri["brk"] + [Li] + [Li + x for x in rj["brk"]],
                   "valves": ri["valves"] + [(Li + l, Li + h) for l, h in rj["valves"]]}
            runs[min(i, j)] = new
            runs.pop(max(i, j))
            merged = True
            break

    deg = degree_map()
    trim = collections.defaultdict(float)          # (run, end) -> cut back
    fittings = []
    for vk, inc in deg.items():
        if len(inc) == 2:
            (i, ei), (j, ej) = inc
            ri, rj = runs[i], runs[j]
            Li = float(np.linalg.norm(ri["B"] - ri["A"]))
            Lj = float(np.linalg.norm(rj["B"] - rj["A"]))
            if Li <= R + 1 or Lj <= R + 1:
                continue
            C = ri["B"] if ei == 1 else ri["A"]
            d_in = (C - (ri["A"] if ei == 1 else ri["B"])) / Li       # into the corner
            d_out = ((rj["B"] if ej == 0 else rj["A"]) - C) / Lj      # away from it
            if abs(float(d_in @ d_out)) > 0.01:
                continue
            trim[(i, ei)] = trim[(j, ej)] = R
            fittings.append(("ELBOW", C, d_in, d_out))
        elif len(inc) == 3:
            dirs = []
            for i, e in inc:
                r = runs[i]
                C = r["A"] if e == 0 else r["B"]
                far = r["B"] if e == 0 else r["A"]
                dirs.append((i, e, (far - C) / np.linalg.norm(far - C)))
            run_pair = [(a, b) for a in range(3) for b in range(a + 1, 3)
                        if float(dirs[a][2] @ dirs[b][2]) < -0.999]
            if not run_pair:
                continue
            a, b = run_pair[0]
            c = 3 - a - b
            for i, e, _d in dirs:
                trim[(i, e)] = od
            fittings.append(("TEE", C, dirs[a][2], dirs[b][2], dirs[c][2]))

    fmt = lambda v: " ".join(f"{x:.2f}" for x in v)
    b = f"{bore:g}"
    lines = ["ISOGEN-FILES ISOGEN.FLS", "UNITS-BORE MM", "UNITS-CO-ORDS MM",
             "UNITS-WEIGHT KGS", f"PIPELINE-REFERENCE {gname}",
             "    PROJECT-IDENTIFIER ISO2PCF"]
    fy, fkg = vdata["flange_y"], vdata["flange_kg"]

    def piece(kind, p, q, weight=None, code=None, end="BW"):
        lines.extend([kind, f"    END-POINT {fmt(p)} {b} {end}", f"    END-POINT {fmt(q)} {b} {end}"])
        if weight is not None:
            lines.append(f"    WEIGHT {weight:.2f}")
        if code:
            lines.append(f"    ITEM-CODE {code}")
        lines.append("    SKEY " + {"PIPE": "PIPE", "VALVE": "VALV", "FLANGE": "FLWN"}[kind])

    for ri, r in enumerate(runs):
        A, B = r["A"], r["B"]
        L = float(np.linalg.norm(B - A))
        d = (B - A) / L
        t0, t1 = trim[(ri, 0)], L - trim[(ri, 1)]
        # valve with its two mating weld-neck flanges as rigid pieces
        spans = []
        for lo, hi in r["valves"]:
            spans += [("FLANGE", max(lo - fy, t0), lo, fkg), ("VALVE", lo, hi, vdata["weight"]),
                      ("FLANGE", hi, min(hi + fy, t1), fkg)]
        stops = sorted({t0, t1, *[x for x in r["brk"] if t0 < x < t1],
                        *[x for s in spans for x in s[1:3] if t0 <= x <= t1]})
        for s0, s1 in zip(stops, stops[1:]):
            if s1 - s0 < 0.5:
                continue
            mid = (s0 + s1) / 2
            hit = next((s for s in spans if s[1] - 1e-6 <= mid <= s[2] + 1e-6), None)
            if hit:
                code = f"{valve_type}-{valve_class}" if hit[0] == "VALVE" else None
                piece(hit[0], A + d * s0, A + d * s1, hit[3], code, "FL")
            else:
                piece("PIPE", A + d * s0, A + d * s1)
    for fit in fittings:
        if fit[0] == "ELBOW":
            _k, C, d_in, d_out = fit
            e1, e2 = C - d_in * R, C + d_out * R
            mid = C + R * (1 - 1 / math.sqrt(2)) * (d_out - d_in)
            lines.extend(["ELBOW", f"    END-POINT {fmt(e1)} {b} BW", f"    CENTRE-POINT {fmt(mid)} {b}",
                          f"    END-POINT {fmt(e2)} {b} BW", f"    BEND-RADIUS {R:.2f}",
                          "    ANGLE 9000", "    SKEY ELBW"])
        else:
            _k, C, da, db, dc = fit
            lines.extend(["TEE", f"    END-POINT {fmt(C + da * od)} {b} BW",
                          f"    END-POINT {fmt(C + db * od)} {b} BW", f"    CENTRE-POINT {fmt(C)} {b}",
                          f"    BRANCH1-POINT {fmt(C + dc * od)} {b} BW", "    SKEY TEBW"])

    def sup(p, skey, nm, direction=None, g=0.0):
        lines.extend(["SUPPORT", f"    CO-ORDS {fmt(p)} {b}", f"    SKEY {skey}"])
        if direction:
            lines.append(f"    SUPPORT-DIRECTION {direction}")
        lines.append(f"    NAME {nm}")
        if g > 0:
            lines.append(f"    GAP {g:.3f}")

    for p, no, s in supports:
        nm = str(no) if no is not None else "S"
        code = s.get("code", "RESTING")
        axis = "XYZ"[int(np.argmax(np.abs(s["dir3"])))]
        lateral = "Y" if axis == "X" else "X"
        if code in ("RESTING", "GUIDE-REST", "3-WAY", "DIR-STOPPER", "ONE-DIR-STOPPER"):
            sup(p, "REST", nm)
            if code in ("GUIDE-REST", "3-WAY"):
                sup(p, "GUID", nm + " GUIDE", lateral, gap)
            if code in ("3-WAY", "DIR-STOPPER"):
                sup(p, "GUID", nm + " STOP", axis, gap)
            if code == "ONE-DIR-STOPPER":
                sup(p, "ONE-DIR-STOPPER", nm + " STOP1", axis, gap)
        else:
            sup(p, code, nm)
    # free ends: the first one (the walk's start) is the equipment nozzle
    free = [vk for vk, inc in deg.items() if len(inc) == 1]
    start = None
    for step in route:
        if step[0] == "leg":
            start = key(pos[(step[1], step[3])])
            break
    free.sort(key=lambda vk: vk != start)
    pick = {"both": free, "all": free, "start": free[:1], "end": free[1:], "none": []}[anchors]
    for vk in pick:
        sup(np.asarray(vk), "ANCH", "END-ANCHOR")
    return "\n".join(lines) + "\n", supports, notes


# --------------------------------------------------------- verification
def pcf_work_graph(text):
    """Work-line graph of a PCF: elbows replaced by their tangent
    intersection, tees by their centre; returns (points, adjacency)."""
    recs, cur = [], None
    for line in text.splitlines():
        if line and not line[0].isspace():
            cur = {"type": line.split()[0], "ends": [], "mid": None, "br": None}
            recs.append(cur)
        elif cur is not None:
            f = line.split()
            if not f:
                continue
            if f[0] == "END-POINT":
                cur["ends"].append(np.array([float(x) for x in f[1:4]]))
            elif f[0] == "CENTRE-POINT":
                cur["mid"] = np.array([float(x) for x in f[1:4]])
            elif f[0] == "BRANCH1-POINT":
                cur["br"] = np.array([float(x) for x in f[1:4]])
    pts, adj = [], collections.defaultdict(set)

    def pid(q):
        for i, p in enumerate(pts):
            if np.linalg.norm(p - q) < 0.5:
                return i
        pts.append(q)
        return len(pts) - 1

    def link(a, b):
        ia, ib = pid(a), pid(b)
        if ia != ib:
            adj[ia].add(ib)
            adj[ib].add(ia)

    k = 1 - 1 / math.sqrt(2)
    for r in recs:
        if len(r["ends"]) != 2:
            continue
        e1, e2 = r["ends"]
        if r["type"] in ("ELBOW", "BEND") and r["mid"] is not None:
            chord = e2 - e1
            Rr = float(np.linalg.norm(chord)) / math.sqrt(2)
            S = chord / Rr
            d1 = ((r["mid"] - e1) / Rr - k * S) / (1 - 2 * k)
            corner = e1 + Rr * d1
            link(e1, corner)
            link(corner, e2)
        elif r["type"] == "TEE" and r["mid"] is not None:
            for q in (e1, e2) + ((r["br"],) if r["br"] is not None else ()):
                link(r["mid"], q)
        else:
            link(e1, e2)
    return pts, adj


def pcf_corners(text):
    """Corner polyline from the first free end, straight on at tees."""
    pts, adj = pcf_work_graph(text)
    if not pts:
        return []
    starts = [i for i in range(len(pts)) if len(adj[i]) == 1] or [0]
    path, prev, cur, seen = [starts[0]], None, starts[0], {starts[0]}
    while True:
        nxt = [j for j in adj[cur] if j not in seen]
        if not nxt:
            break
        if prev is not None:
            d0 = pts[cur] - pts[prev]
            nxt.sort(key=lambda j: -float(d0 @ (pts[j] - pts[cur])) / (np.linalg.norm(pts[j] - pts[cur]) or 1))
        prev, cur = cur, nxt[0]
        seen.add(cur)
        path.append(cur)
    out = [pts[path[0]]]
    for i in range(1, len(path) - 1):
        a, b, c = out[-1], pts[path[i]], pts[path[i + 1]]
        u, v = b - a, c - b
        if np.linalg.norm(np.cross(u, v)) > 1e-3 * (np.linalg.norm(u) * np.linalg.norm(v) + 1e-9) \
                or len(adj[path[i]]) > 2:
            out.append(b)
    out.append(pts[path[-1]])
    return out


def pcf_legs(text):
    """Every straight work-line leg (corner/tee/end to corner/tee/end) as
    (axis, length)."""
    pts, adj = pcf_work_graph(text)
    def node(i):
        if len(adj[i]) != 2:
            return True
        u, v = (pts[j] - pts[i] for j in adj[i])
        # elbow corners rebuilt from a 2-decimal CENTRE-POINT are a few
        # hundredths off: compare directions, not raw cross products
        return np.linalg.norm(np.cross(u, v)) > 5e-3 * np.linalg.norm(u) * np.linalg.norm(v)
    out, done = [], set()
    for i in range(len(pts)):
        if not node(i):
            continue
        for j in adj[i]:
            if (i, j) in done:
                continue
            prev, cur = i, j
            while not node(cur):
                prev, cur = cur, [x for x in adj[cur] if x != prev][0]
            done.add((cur, prev))
            done.add((i, j))
            d = pts[cur] - pts[i]
            ax = int(np.argmax(np.abs(d)))
            out.append(("XYZ"[ax], round(float(abs(d[ax])), 1), i, cur))
    return out


def legs_of(corners):
    res = []
    for a, b in zip(corners, corners[1:]):
        d = b - a
        i = int(np.argmax(np.abs(d)))
        res.append(("+-"[int(d[i] < 0)] + "XYZ"[i], float(abs(d[i]))))
    return res


def compare(ref_text, our_text):
    import difflib
    A, B = legs_of(pcf_corners(ref_text)), legs_of(pcf_corners(our_text))
    sm = difflib.SequenceMatcher(a=[d for d, _ in A], b=[d for d, _ in B], autojunk=False)
    rows = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        for k in range(max(i2 - i1, j2 - j1)):
            ra = A[i1 + k] if i1 + k < i2 else None
            rb = B[j1 + k] if j1 + k < j2 else None
            rows.append((op, ra, rb))
    return A, B, rows


def compare_legs(ref_text, our_text, tol=1.5):
    """Match straight legs (axis, length) between two PCFs; returns
    (matched, only_ref, only_ours)."""
    A = [(a, l) for a, l, _i, _j in pcf_legs(ref_text)]
    B = [(a, l) for a, l, _i, _j in pcf_legs(our_text)]
    left = list(B)
    matched, only_ref = [], []
    for a, l in sorted(A, key=lambda x: -x[1]):
        hit = min((x for x in left if x[0] == a and abs(x[1] - l) <= tol),
                  key=lambda x: abs(x[1] - l), default=None)
        if hit:
            left.remove(hit)
            matched.append((a, l))
        else:
            only_ref.append((a, l))
    return matched, only_ref, left


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        prog="iso2pcf",
        description="Stress-ISO PDF (vector CAD export) -> PCF.  Every pipe network "
                    "found in the PDF is written to its own PCF.")
    ap.add_argument("pdf")
    ap.add_argument("-o", "--out", help="output PCF (a number is appended per network)")
    ap.add_argument("--bore", type=float, default=80.0)
    ap.add_argument("--ref", action="append", help="reference PCF to compare against (repeatable)")
    ap.add_argument("--gap", type=float, default=0.0,
                    help="guide / stopper gap in mm (the ISO rarely states it)")
    ap.add_argument("--valve-type", default="GATE")
    ap.add_argument("--valve-class", type=int, default=150)
    ap.add_argument("--anchors", choices=("start", "both", "end", "none"), default="start",
                    help="which free ends are anchored: start = the nozzle end where the "
                         "route begins (default), both = every free end")
    a = ap.parse_args(argv)
    results, pages, _pos, notes = to_pcf(a.pdf, a.bore, gap=a.gap, valve_type=a.valve_type,
                                         valve_class=a.valve_class, anchors=a.anchors)
    stem = os.path.splitext(a.out or (os.path.splitext(a.pdf)[0] + ".iso2pcf.pcf"))[0]
    for p in pages:
        print(f"sheet {p.index + 1} ({p.style} style): {len(p.legs)} legs, {len(p.bubbles)} bubbles, "
              f"{len(p.dims)} dims, {len(p.supports)} supports, {len(p.valves)} valves")
    for n in notes:
        print("note:", n)
    written = []
    for k, r in enumerate(results):
        out = stem + ".pcf" if len(results) == 1 else f"{stem}-{k + 1}.pcf"
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(r["text"])
        written.append(out)
        sheets = ", ".join(str(i + 1) for i in r["pages"])
        print(f"wrote {out}  (sheet {sheets}: {len(pcf_legs(r['text']))} legs, "
              f"{len(r['supports'])} supports)")
        for n in sorted(set(r["notes"])):
            print("   note:", n)
    for ref in a.ref or []:
        with open(ref, encoding="utf-8") as fh:
            rtext = fh.read()
        best = max(results, key=lambda r: len(compare_legs(rtext, r["text"])[0]))
        m, only_ref, only_ours = compare_legs(rtext, best["text"])
        print(f"compare {os.path.basename(ref)} vs {best['name']}: {len(m)} legs match, "
              f"{len(only_ref)} only in reference, {len(only_ours)} only in converted")
        print("   only in reference:", " ".join(f"{x[0]}{x[1]:g}" for x in sorted(only_ref)))
        print("   only in converted:", " ".join(f"{x[0]}{x[1]:g}" for x in sorted(only_ours)))
    return written


if __name__ == "__main__":
    main()
