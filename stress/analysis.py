"""Linear static analysis and ASME B31.3 stress checks.

Units: mm, N, MPa. Vertical axis is global Z (up).
"""

import math

from . import model as mdl
from . import pipe_tables as pt
from .beam import Beam

GAP_TOL = 1e-4            # mm, the pipe has reached the stop
FRICTION_TOL = 1e-4       # mm, sliding small enough to carry no friction
MAX_CONTACT_ITER = 80


# --------------------------------------------------------------------- solver
def gauss(A, b):
    """Gaussian elimination with row-scaled partial pivoting."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    scale = [max((abs(v) for v in row), default=0.0) or 1.0 for row in A]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]) / scale[r])
        if abs(M[piv][col]) <= 1e-12 * scale[piv]:
            raise ValueError("singular stiffness matrix - check supports")
        M[col], M[piv] = M[piv], M[col]
        p = M[col][col]
        for r in range(col + 1, n):
            f = M[r][col] / p
            if f:
                for c in range(col, n + 1):
                    M[r][c] -= f * M[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = M[r][n] - sum(M[r][c] * x[c] for c in range(r + 1, n))
        x[r] = s / M[r][r]
    return x


def solve(model, beams, force_vectors, op_scale=1.0, min_scale=None):
    """Solve every load case; returns {case: (u, reactions)}.

    Restraints with free travel (node.gap) and friction (node.mu) are handled
    nonlinearly, see _case() and _with_friction().
    op_scale: the operating-to-analysis thermal strain ratio, which scales
    imposed movements (given at the analysis temperature) for the OCC base.
    """
    K, fixed, gaps, preload, extra = _assemble(model, beams)
    f_w = force_vectors.get("W")
    constant = {}
    if extra["constant"] and f_w is not None:
        # constant-effort hangers are sized to the sustained load: solve the
        # weight case with them held, then replace each by that force
        b_w = [f_w[d] + preload[d] for d in range(len(f_w))]
        _u, r_c, _s, _ok = _case(K, b_w, fixed | extra["constant"], gaps)
        for d in extra["constant"]:
            constant[d] = r_c.get(d, 0.0)
            preload[d] += constant[d]
    snubbers = extra["snubber"]
    # imposed anchor/nozzle movements act with temperature (OPE, OCC)
    imposed = {6 * node.id + k: node.disp[k]
               for node in model.nodes if node.disp
               for k in range(3) if 6 * node.id + k in fixed}
    has_top = "TOP" in force_vectors
    imposed_op = ({d: v * op_scale for d, v in imposed.items()}
                  if has_top else imposed)

    results = {}
    normal = {}
    ope_states = None
    state = {"contacts": {}, "friction": {}, "converged": True,
             "constant": {model.nodes[d // 6].name: f
                          for d, f in constant.items()}}
    for name, fvec in force_vectors.items():
        if name in ("T", "TOP", "TMIN") and f_w is not None:
            # With one-sided shoes and gaps the response is not linear, so the
            # thermal case cannot be solved alone: solve OPE = W+T and take
            # EXP = OPE - SUS, as CAESAR does (L31 = L2 - L14).
            fvec = [f_w[d] + fvec[d] for d in range(len(fvec))]
        b = [fvec[d] + preload[d] for d in range(len(fvec))]
        moves = (None if name == "W" else imposed if name == "T"
                 else {d: v * (min_scale or 0.0) for d, v in imposed.items()}
                 if name == "TMIN" else imposed_op)
        held = fixed
        if snubbers and name.startswith("OCC"):
            # a snubber locks where the operating case left the pipe
            base_u = (results.get("OPE_OCC") or results.get("OPE")
                      or (None,))[0]
            if base_u is not None:
                held = fixed | snubbers
                moves = dict(moves or {})
                moves.update({d: base_u[d] for d in snubbers})
        u, reactions, stops, ok = _case(K, b, held, gaps, moves)
        if name == "W":
            # the normal force a friction support carries comes from weight
            normal = {node.id: abs(reactions.get(6 * node.id + 2, 0.0))
                      for node in model.nodes if node.mu > 0}
        elif normal and (name in ("T", "TOP", "TMIN") or
                         name.startswith("OCC")):
            # OPE and OPE+wind/seismic carry stick/slip friction; an OCC case
            # starts from the states its operating base settled in
            base = name.startswith("OCC")
            run = _with_friction(K, b, held, gaps, u, model, normal, moves,
                                 start=ope_states if base else None)
            if run is not None:
                (u, reactions, stops, ok2, friction, stuck, _applied,
                 states) = run
                ok = ok and ok2
                if not base and name != "TMIN":
                    ope_states = states      # TOP (when present) comes last
                if name == "T":
                    state["friction"] = friction
                    state["stuck"] = [model.nodes[n].name for n in stuck]
        if name == "TOP":
            state["converged"] = state["converged"] and ok
            results["OPE_OCC"] = (u, reactions)
            continue
        if name == "TMIN":
            # operating at MDMT (CAESAR L6 = W+T2+P1+H); the full-range
            # expansion is OPE - this (L22 = L3 - L6)
            state["converged"] = state["converged"] and ok
            results["OPE_MIN"] = (u, reactions)
            continue
        state["contacts"].update(stops)
        state["converged"] = state["converged"] and ok
        if name == "T" and "W" in results:
            results["OPE"] = (u, reactions)
            u_w, r_w = results["W"]
            u = [u[d] - u_w[d] for d in range(len(u))]
            reactions = {d: reactions.get(d, 0.0) - r_w.get(d, 0.0)
                         for d in set(reactions) | set(r_w)}
            state.setdefault("lifted", {})
            state["lifted"]["OPE"] = sorted(
                d for d, (gap, vertical) in gaps.items()
                if vertical is True and gap <= 0 and d not in stops)
        elif name == "W":
            state.setdefault("lifted", {})
            state["lifted"]["SUS"] = sorted(
                d for d, (gap, vertical) in gaps.items()
                if vertical is True and gap <= 0 and d not in stops)
        results[name] = (u, reactions)
    # B31.3 302.3.5(c): where supports are active in some conditions and
    # inactive in others, SL must also be taken with the operating support
    # state - the weight carried without the shoes that lift off in OPE.
    lifted = (state.get("lifted") or {}).get("OPE") or []
    if f_w is not None and lifted:
        gaps_op = {d: g for d, g in gaps.items() if d not in set(lifted)}
        b_w = [f_w[d] + preload[d] for d in range(len(f_w))]
        try:
            u2, r2, _s, _ok = _case(K, b_w, fixed, gaps_op)
            results["W_OPE"] = (u2, r2)
        except ValueError:
            model.warnings.append(
                "sustained case with the operating support state is unstable "
                "(too many shoes lift off): SL taken from the installed state")
    if not state["converged"]:
        model.warnings.append(
            "gap contact iteration did not settle: a restraint is neither "
            "closed nor open - check its gap and the load path")
    results["state"] = state
    return results


def _assemble(model, beams):
    """Stiffness, rigidly held DOFs, free-travel DOFs and spring preload."""
    nn = len(model.nodes)
    ndof = 6 * nn
    K = [[0.0] * ndof for _ in range(ndof)]
    for el, beam in zip(model.elements, beams):
        base_i, base_j = 6 * el.i, 6 * el.j
        for r in range(12):
            gr = base_i + r if r < 6 else base_j + (r - 6)
            for c in range(12):
                gc = base_i + c if c < 6 else base_j + (c - 6)
                K[gr][gc] += beam.kg[r][c]

    fixed, gaps = set(), {}
    extra = {"constant": set(), "snubber": set()}
    for node in model.nodes:
        for kind, _label in node.restraints:
            if kind == "SPRING":
                # a real spring enters as stiffness; without a rate (or on a
                # node a rigid restraint already holds) it is held rigid
                if not mdl.effective_spring(node):
                    fixed.add(6 * node.id + 2)
                continue
            if kind == "CONSTANT":
                # constant-effort hanger: carries its sustained load at any
                # travel, so it is a force, not a restraint (see solve())
                extra["constant"].add(6 * node.id + 2)
                continue
            if kind == "SNUBBER":
                # hydraulic snubber: free for slow thermal movement, locked
                # under sudden (occasional) loads
                extra["snubber"].update(6 * node.id + d
                                        for d in _dofs("LATERAL", node, model))
                continue
            if kind == "SWAY":
                # sway brace: a preloaded lateral spring
                for d in _dofs("LATERAL", node, model):
                    dof = 6 * node.id + d
                    K[dof][dof] += node.sway_k or mdl.SWAY_K_DEFAULT
                continue
            if kind == "AXIAL1":
                # one-directional stopper: stops movement towards -axis only
                for d in _dofs("AXIAL", node, model):
                    dof = 6 * node.id + d
                    if dof not in fixed:
                        gaps[dof] = (0.0, "neg")
                continue
            gap = node.gap.get(kind, 0.0)
            for d in _dofs(kind, node, model):
                dof = 6 * node.id + d
                if dof in fixed:
                    continue
                if kind == "Z" and gap <= 0 and node.liftoff:
                    # a shoe only pushes up: a zero-gap one-sided stop
                    gaps[dof] = (0.0, True)
                elif gap > 0:
                    # the pipe reaches the stop only after travelling `gap`
                    gaps[dof] = (gap, kind == "Z")
                else:
                    gaps.pop(dof, None)
                    fixed.add(dof)

    # real spring supports: stiffness into K, cold load into the sustained case
    preload = [0.0] * ndof
    for node in model.nodes:
        spring = mdl.effective_spring(node)
        if spring is None:
            continue
        dof = 6 * node.id + 2          # vertical spring, B31.3 practice
        K[dof][dof] += spring["k"]
        preload[dof] += spring["cold"]
    extra["constant"] -= fixed           # a rigid restraint there wins
    extra["snubber"] -= fixed
    return K, fixed, gaps, preload, extra


_SPARSE = {}


def _sparse(K):
    """Nonzeros of each stiffness row, cached for the K being solved."""
    hit = _SPARSE.get(id(K))
    if hit and hit[0] is K:
        return hit[1]
    rows = [{c: v for c, v in enumerate(row) if v} for row in K]
    _SPARSE.clear()
    _SPARSE[id(K)] = (K, rows)
    _ORDER.clear()
    return rows


_ORDER = {}


def _order(K, rows):
    """One bandwidth ordering of all DOFs per stiffness matrix: dropping the
    held DOFs from it keeps the profile narrow, so it is not redone for every
    contact / friction state (that was most of the solve time)."""
    hit = _ORDER.get(id(K))
    if hit and hit[0] is K:
        return hit[1]
    order = _rcm(list(range(len(rows))), rows)
    _ORDER.clear()
    _ORDER[id(K)] = (K, order)
    return order


def _rcm(free, rows):
    """Reverse Cuthill-McKee order of the free DOFs: a narrow profile, so the
    skyline factorisation stays cheap even when split nodes come last."""
    inside = set(free)
    adj = {d: [c for c in rows[d] if c in inside and c != d] for d in free}
    seen, order = set(), []
    for start in sorted(free, key=lambda d: len(adj[d])):
        if start in seen:
            continue
        seen.add(start)
        queue = [start]
        head = 0
        while head < len(queue):
            d = queue[head]
            head += 1
            order.append(d)
            for c in sorted((c for c in adj[d] if c not in seen),
                            key=lambda c: len(adj[c])):
                seen.add(c)
                queue.append(c)
    order.reverse()
    return order


def _skyline_solve(rows, order, rhs_by_dof):
    """LDL^T of the symmetric positive definite free-DOF stiffness, on its
    skyline. Raises ValueError when a pivot vanishes (a mechanism)."""
    pos = {d: i for i, d in enumerate(order)}
    n = len(order)
    first, A = [0] * n, [None] * n
    for i, d in enumerate(order):
        cols = {pos[c]: v for c, v in rows[d].items()
                if c in pos and pos[c] <= i}
        fi = min(cols) if cols else i
        line = [0.0] * (i - fi + 1)
        for j, v in cols.items():
            line[j - fi] = v
        first[i], A[i] = fi, line
    L, D = [None] * n, [0.0] * n
    big = max((abs(A[i][-1]) for i in range(n)), default=1.0) or 1.0
    for i in range(n):
        fi, g = first[i], A[i]
        for j in range(fi, i):
            fj, Lj = first[j], L[j]
            k0 = max(fi, fj)
            s = g[j - fi]
            for k in range(k0, j):
                s -= g[k - fi] * Lj[k - fj]
            g[j - fi] = s
        Li = [g[k - fi] / D[k] for k in range(fi, i)]
        d = g[i - fi] - sum(g[k - fi] * Li[k - fi] for k in range(fi, i))
        if d <= 1e-13 * big:
            raise ValueError("singular stiffness matrix - check supports")
        L[i], D[i] = Li, d
    y = [rhs_by_dof[d] for d in order]
    for i in range(n):
        fi, Li = first[i], L[i]
        s = y[i]
        for k in range(fi, i):
            s -= Li[k - fi] * y[k]
        y[i] = s
    for i in range(n):
        y[i] /= D[i]
    for i in range(n - 1, -1, -1):
        fi, Li, xi = first[i], L[i], y[i]
        for k in range(fi, i):
            y[k] -= Li[k - fi] * xi
    return {d: y[i] for i, d in enumerate(order)}


def _held_solve(K, b, held):
    """Solve K u = b with the DOFs in `held` (dof -> value) prescribed."""
    ndof = len(b)
    rows = _sparse(K)
    free = [d for d in range(ndof) if d not in held]
    rhs = {d: b[d] - sum(v * held[c] for c, v in rows[d].items() if c in held)
           for d in free}
    try:
        x = _skyline_solve(rows, [d for d in _order(K, rows) if d not in held],
                           rhs)
    except ValueError:
        # not positive definite: let the pivoting solver decide (it raises
        # the same message for a true mechanism)
        sol = gauss([[K[r][c] for c in free] for r in free],
                    [rhs[d] for d in free])
        x = dict(zip(free, sol))
    u = [0.0] * ndof
    for d, v in x.items():
        u[d] = v
    for d, v in held.items():
        u[d] = v
    return u


def _reaction(K, u, b, dof):
    """External force at `dof` (the support's force on the pipe)."""
    return sum(v * u[c] for c, v in _sparse(K)[dof].items()) - b[dof]


def _case(K, b, fixed, gaps, imposed=None, start=None):
    """One load case, with gap stops iterated to a stable active set.

    A gap DOF is free until the pipe reaches the stop; then it is held at the
    stop (u = +/-gap) for as long as the stop pushes the pipe inward. A
    vertical stop is one-sided (a shoe only pushes up), a horizontal guide has
    a stop on each side. Returns (u, forces, stops, converged).
    start: a contact state to begin from (a re-solve of nearly the same case
    then settles in one or two passes instead of from scratch).
    """
    held = {d: (imposed or {}).get(d, 0.0) for d in fixed}
    if start is not None:
        stops = {d: v for d, v in start.items()
                 if d in gaps and d not in held}
    else:
        # one-sided rests start seated, so a line held only by shoes stays
        # solvable
        stops = {d: 0.0 for d, (gap, vertical) in gaps.items()
                 if vertical and gap <= 0 and d not in held}
    converged = False
    history = []
    for _ in range(MAX_CONTACT_ITER):
        u = _held_solve(K, b, {**held, **stops})
        key = tuple(sorted(stops.items()))
        if key in history:
            # Two active sets alternate (a guide at both ends of a stiff run).
            # Engage both sides and take that answer: it is the stiffer, and
            # therefore conservative, of the two.
            for dof, value in history[-1]:
                stops.setdefault(dof, value)
            u = _held_solve(K, b, {**held, **stops})
            converged = True
            break
        history.append(key)
        changed = False
        for dof, (gap, vertical) in gaps.items():
            if dof in held:
                continue
            if dof in stops:
                # the stop may only push inward: pull means no contact. A stop
                # below the pipe (vertical, or at -gap) must push up (+); a
                # one-way stop on the + side ("pos") must push back (-).
                inward = (1.0 if vertical == "pos" else
                          -1.0 if (vertical or stops[dof] < 0) else 1.0)
                if _reaction(K, u, b, dof) * inward > GAP_TOL:
                    del stops[dof]
                    changed = True
                continue
            if vertical == "pos":
                if u[dof] >= (GAP_TOL if gap <= 0 else gap - GAP_TOL):
                    stops[dof] = gap
                    changed = True
            elif vertical:
                # a lifted shoe re-seats only when the pipe would sink into it
                reach = -GAP_TOL if gap <= 0 else -gap + GAP_TOL
                if u[dof] <= reach:
                    stops[dof] = -gap
                    changed = True
            elif u[dof] >= gap - GAP_TOL:
                stops[dof] = gap
                changed = True
            elif u[dof] <= -gap + GAP_TOL:
                stops[dof] = -gap
                changed = True
        if not changed:
            converged = True
            break
    forces = {d: _reaction(K, u, b, d) for d in list(held) + list(stops)}
    return u, forces, stops, converged


MAX_FRICTION_ITER = 60


def _with_friction(K, b, fixed, gaps, u, model, normal, imposed=None,
                   start=None):
    """Re-solve a case with Coulomb stick/slip friction at the supports.

    Each friction support either sticks (its free horizontal DOFs held where
    the pipe was installed, the reaction checked against Mu*N) or slips (a
    force Mu*N against the direction it slides). The states are iterated
    until they agree with the solution, like CAESAR's friction restraints:
    a support whose sliding force cannot overcome Mu*N holds the pipe.
    N is the support's own vertical reaction in this case, so a shoe that
    lifts off carries no friction.

    Returns (u, forces, stops, ok, loads, stuck, applied, states) or None
    when no support has friction.
    """
    nodes = [n for n in model.nodes if n.mu > 0]
    if not nodes:
        return None
    hdofs = {n.id: [6 * n.id + k for k in (0, 1) if 6 * n.id + k not in fixed]
             for n in nodes}
    nodes = [n for n in nodes if hdofs[n.id]]
    if not nodes:
        return None
    N = {n.id: max(normal.get(n.id, 0.0), 0.0) for n in nodes}
    states = {}
    for n in nodes:
        if start and n.id in start:
            states[n.id] = start[n.id]
            continue
        s = [u[d] for d in hdofs[n.id]]
        mag = math.hypot(*s)
        states[n.id] = (("slip", [c / mag for c in s]) if mag > FRICTION_TOL
                        else ("stick", None))

    ok = True
    history = []
    prev_stops = None
    for _ in range(MAX_FRICTION_ITER):
        b2 = list(b)
        held = set(fixed)
        for n in nodes:
            kind, direction = states[n.id]
            if kind == "stick" and N[n.id] > 0:
                held.update(hdofs[n.id])
            elif kind == "slip" and N[n.id] > 0:
                for d, c in zip(hdofs[n.id], direction):
                    b2[d] -= n.mu * N[n.id] * c
        # each pass changes the loads only a little: start from the contact
        # state the previous pass settled in
        u, forces, stops, ok = _case(K, b2, held, gaps, imposed,
                                     start=prev_stops)
        prev_stops = dict(stops)

        changed = False
        for n in nodes:
            new_n = max(forces.get(6 * n.id + 2, 0.0), 0.0)
            if abs(new_n - N[n.id]) > 1e-3 * max(N[n.id], 1.0):
                changed = True
            N[n.id] = new_n
            kind, direction = states[n.id]
            limit = n.mu * N[n.id]
            if kind == "stick":
                if N[n.id] <= 0:
                    continue
                r = [forces.get(d, 0.0) for d in hdofs[n.id]]
                mag = math.hypot(*r)
                if mag > limit * (1.0 + 1e-6) + 1e-6:
                    # the support cannot hold it: slide away from the reaction
                    states[n.id] = ("slip", [-c / mag for c in r])
                    changed = True
            else:
                s = [u[d] for d in hdofs[n.id]]
                mag = math.hypot(*s)
                if mag <= FRICTION_TOL or sum(
                        a * c for a, c in zip(s, direction)) <= 0.0:
                    # friction turned the pipe back: it sticks there instead
                    states[n.id] = ("stick", None)
                    changed = True
                else:
                    new_dir = [c / mag for c in s]
                    if sum(a * c for a, c in zip(new_dir, direction)) < 0.9995:
                        changed = True
                    states[n.id] = ("slip", new_dir)
        key = tuple(sorted((k, v[0]) for k, v in states.items()))
        if not changed:
            break
        if history.count(key) >= 3:
            break                 # stick/slip set cycles: keep the last one
        history.append(key)
    else:
        ok = False

    loads, applied, stuck = {}, {}, []
    for n in nodes:
        kind, direction = states[n.id]
        if N[n.id] <= 0:
            continue
        if kind == "slip":
            loads[n.id] = n.mu * N[n.id]
            vec = [0.0, 0.0]
            for d, c in zip(hdofs[n.id], direction):
                vec[d - 6 * n.id] = -n.mu * N[n.id] * c
            applied[n.id] = tuple(vec)
        else:
            r = [forces.get(d, 0.0) for d in hdofs[n.id]]
            loads[n.id] = math.hypot(*r)
            stuck.append(n.id)
    return u, forces, stops, ok, loads, stuck, applied, states


def _dofs(kind, node, model):
    if kind == "ANCHOR":
        return [0, 1, 2, 3, 4, 5]
    if kind in ("X", "Y", "Z"):
        return [{"X": 0, "Y": 1, "Z": 2}[kind]]
    axis = _axis(node, model)
    if kind == "AXIAL":
        return [max(range(3), key=lambda k: abs(axis[k]))]
    if kind == "LATERAL":
        # a guide restrains horizontally, perpendicular to the pipe axis
        lat = [-axis[1], axis[0], 0.0]          # Z x axis, in the horizontal plane
        n = math.hypot(lat[0], lat[1])
        if n < 1e-6:                            # vertical pipe: both horizontals
            return [0, 1]
        return [max((0, 1, 2), key=lambda k: abs(lat[k]))]
    if kind == "SPRING":
        # never resolved here: solve() turns a spring into stiffness, or into a
        # rigid vertical restraint when it has no rate
        raise ValueError("SPRING is handled by solve(), not _dofs()")
    return [2]                  # unknown support key: treat as a vertical rest


def _axis(node, model):
    for el in model.elements:
        if node.id == el.i or node.id == el.j:
            other = el.j if node.id == el.i else el.i
            a, b = node.pos, model.nodes[other].pos
            d = [b[k] - a[k] for k in range(3)]
            n = math.sqrt(sum(c * c for c in d))
            if n > 0:
                return [c / n for c in d]
    return (1.0, 0.0, 0.0)


# --------------------------------------------------------------------- model
def _weight_per_length(el, cond):
    rho = pt.MATERIALS[cond.material]["rho"]
    mass = el.sec.A * 1e-6 * rho                       # kg/m
    mass += el.sec.area_fluid * 1e-6 * cond.fluid_density
    if cond.insulation_mm > 0:
        # a thickness without a density still weighs: rock wool is ~130 kg/m3
        density = cond.insulation_density or 130.0
        mass += el.sec.area_ins * 1e-6 * density
    return mass * 9.80665 / 1000.0                     # N/mm


def analyse(pcf_text, conditions, f_default=1.0, method="sqrt", supports=None):
    return analyse_model(mdl.build(pcf_text, conditions, supports=supports),
                         conditions, f_default, method)


def analyse_model(model, conditions, f_default=1.0, method="sqrt"):
    """Solve a model that has already been built (so edited geometry works)."""
    if not model.nodes:
        raise ValueError("PCF has no usable geometry")
    if not model.elements:
        raise ValueError("PCF has no usable piping elements")

    conds = {}
    for pipeline in {el.line for el in model.elements}:
        for src in (conditions.get(pipeline), conditions.get("DEFAULT"),
                    conditions.get("default")):
            if src:
                conds[pipeline] = (src if isinstance(src, mdl.LineConditions)
                                   else mdl.LineConditions.from_dict(src))
                break
        else:
            conds[pipeline] = mdl.LineConditions()
            model.warnings.append(
                f"line {pipeline!r}: no conditions given, defaults used "
                f"(A106-B, Sch 40, no pressure, 20 degC)")

    for cond in conds.values():
        pt.material(cond.material)      # fails early with the available keys

    # insulation is a condition, not geometry: keep the sections in step with
    # it so an edited thickness reaches the weight without rebuilding
    for el in model.elements:
        if el.sec.area_ins != el.sec.with_insulation(conds[el.line].insulation_mm):
            el.sec.area_ins = el.sec.with_insulation(conds[el.line].insulation_mm)

    for node in model.nodes:
        if not mdl.has_spring(node):
            continue
        if mdl.rigid_vertical(node):
            model.warnings.append(
                f"node {node.name}: spring sits on a rigid vertical restraint "
                f"and is ignored (its cold load would double-count)")
        elif not node.spring:
            model.warnings.append(
                f"node {node.name}: spring support without a positive stiffness "
                f"is held rigid vertically - enter k (N/mm) and cold load")

    beams, weights = [], []
    for el in model.elements:
        cond = conds[el.line]
        E = pt.MATERIALS[cond.material]["E"] / 1e6       # MPa
        G = E / (2.0 * (1.0 + pt.NU_STEEL))
        beams.append(Beam(el.kind, model.nodes[el.i].pos,
                          model.nodes[el.j].pos, el.sec, E, G, el.radius))
        weights.append(_weight_per_length(el, cond))

    ndof = 6 * len(model.nodes)
    line_conds = [conds[e.line] for e in model.elements]
    f_w = [0.0] * ndof
    f_t = [0.0] * ndof
    f_top = [0.0] * ndof            # thermal load at the operating temperature
    f_tmin = [0.0] * ndof           # thermal load at MDMT (full range)
    t_range = []                    # fixed-end thermal force over the range
    thermal = []
    wind = {"X": [], "Z": []}
    quake = {"X": [], "Z": []}
    for el, beam, weight, cond in zip(model.elements, beams, weights,
                                      line_conds):
        q_local = beam_to_local(beam, [0.0, 0.0, -weight])
        f_eq = beam.uniform_load_local(q_local)
        f_glob = beam.to_global(f_eq)
        for k in range(12):
            dof = 6 * el.i + k if k < 6 else 6 * el.j + (k - 6)
            f_w[dof] += f_glob[k]

        # a valve/reducer weight sits at its two ends, half each
        if el.weight_kg:
            for dof in (6 * el.i + 2, 6 * el.j + 2):
                f_w[dof] -= el.weight_kg * 9.80665 / 2.0

        strain = pt.thermal_strain(cond.material, cond.t1_c, cond.analysis_temp)
        fq = beam.thermal_local(strain, 1.0) if strain else [0.0] * 12
        fg = beam.to_global(fq)
        # occasional loads act in normal operation: CAESAR's OCC base is
        # W+T1+P1 at the operating temperature even when EXP is checked at
        # the design temperature (L6 = W+T1+P1+WIN1, L15 = L6 - L2)
        strain_op = pt.thermal_strain(cond.material, cond.t1_c, cond.t2_c)
        fq_op = (fq if strain_op == strain else
                 beam.thermal_local(strain_op, 1.0) if strain_op else [0.0] * 12)
        fg_op = fg if fq_op is fq else beam.to_global(fq_op)
        for k in range(12):
            dof = 6 * el.i + k if k < 6 else 6 * el.j + (k - 6)
            f_t[dof] += fg[k]
            f_top[dof] += fg_op[k]
        thermal.append(fq)
        # MDMT below the installation temperature: the pipe also contracts,
        # so the expansion range runs from MDMT to the analysis temperature
        mdmt = cond.mdmt
        strain_min = (pt.thermal_strain(cond.material, cond.t1_c, mdmt)
                      if mdmt is not None else 0.0)
        if strain_min:
            fq_min = beam.thermal_local(strain_min, 1.0)
            fg_min = beam.to_global(fq_min)
            for k in range(12):
                dof = 6 * el.i + k if k < 6 else 6 * el.j + (k - 6)
                f_tmin[dof] += fg_min[k]
            t_range.append([fq[k] - fq_min[k] for k in range(12)])
        else:
            t_range.append(fq)
        # N/m2 on the exposed diameter (mm) -> N/mm. The wind sees the
        # insulation jacket, as in CAESAR (OD + 2 x insulation). CAESAR
        # carries X and Z as separate vectors.
        exposed = el.sec.od + 2.0 * max(cond.insulation_mm, 0.0)
        wind["X"].append(cond.wind_x * exposed / 1e6)
        wind["Z"].append(cond.wind_z * exposed / 1e6)
        # seismic acts on all mass: the line weight and the valve/flange
        # weight the element carries (spread over it, same end forces)
        mass = weight + (el.weight_kg * 9.80665 / beam.L if beam.L else 0.0)
        quake["X"].append(cond.quake_x * mass)
        quake["Z"].append(cond.quake_z * mass)

    cases = {"W": f_w, "T": f_t}
    occasional = _occasional_cases(model, beams, wind, quake, ndof)
    if occasional and f_top != f_t:
        cases["TOP"] = f_top        # the operating base the OCC cases sit on
    for name, (vector, _loads) in occasional.items():
        # OPE + wind/seismic, as CAESAR defines its OCC cases
        cases[name] = [f_w[k] + f_top[k] + vector[k] for k in range(ndof)]

    # imposed movements are given at the analysis temperature; the OCC base
    # (operating) gets them scaled by the strain ratio of the first line
    op_scale = 1.0
    if "TOP" in cases and line_conds:
        c0 = line_conds[0]
        s_an = pt.thermal_strain(c0.material, c0.t1_c, c0.analysis_temp)
        s_op = pt.thermal_strain(c0.material, c0.t1_c, c0.t2_c)
        op_scale = s_op / s_an if s_an else 1.0
    min_scale = None
    if any(f_tmin):
        # solved last, so the OCC friction base stays the operating one
        cases["TMIN"] = f_tmin
        c0 = line_conds[0]
        s_an = pt.thermal_strain(c0.material, c0.t1_c, c0.analysis_temp)
        s_mn = (pt.thermal_strain(c0.material, c0.t1_c, c0.mdmt)
                if c0.mdmt is not None else 0.0)
        min_scale = s_mn / s_an if s_an else 0.0
    results = solve(model, beams, cases, op_scale, min_scale)

    report = _report(model, beams, weights, conds, results, thermal, f_default,
                     method, occasional, t_range)
    return model, report


def _occasional_cases(model, beams, wind, quake, ndof):
    """Wind and seismic load cases, each as a horizontal line load.

    B31.3 302.3.6 checks sustained plus occasional against 1.33*Sh, so the
    occasional loads are solved on their own and added to the sustained stress.
    """
    out = {}
    for label, axes in (("Wind", wind), ("Seismic", quake)):
        if not any(any(v) for v in axes.values()):
            continue
        # CAESAR is Y-up: its horizontal Z is our PCF Y (index 1); our Z is
        # vertical, so idx 2 here would push wind/seismic downward/upward
        for axis, idx in (("X", 0), ("Z", 1)):
            magnitude = axes[axis]
            if not any(magnitude):
                continue
            for sign, tag in ((1.0, "+"), (-1.0, "-")):
                vector = [0.0] * ndof
                loads = []
                for el, beam, q in zip(model.elements, beams, magnitude):
                    vec = [0.0, 0.0, 0.0]
                    vec[idx] = sign * q
                    q_local = beam_to_local(beam, vec)
                    loads.append(q_local)
                    if not q:
                        continue
                    f_glob = beam.to_global(beam.uniform_load_local(q_local))
                    for k in range(12):
                        dof = 6 * el.i + k if k < 6 else 6 * el.j + (k - 6)
                        vector[dof] += f_glob[k]
                out[f"OCC {label}({tag}{axis})"] = (vector, loads)
    return out


def beam_to_local(beam, vec_global):
    """Global vector expressed in element local axes: q_local = R q_global."""
    R = beam.R
    return [sum(R[i][k] * vec_global[k] for k in range(3)) for i in range(3)]


# ------------------------------------------------------------------ B31.3
def _report(model, beams, weights, conds, results, thermal, f_default,
            method="sqrt", occasional=None, t_range=None):
    elements = []
    # full expansion range MDMT -> hot (B31.3 319.3.1): OPE - OPE at MDMT
    u_range = None
    if "OPE_MIN" in results and "OPE" in results and t_range:
        u_op, u_mn = results["OPE"][0], results["OPE_MIN"][0]
        u_range = [u_op[d] - u_mn[d] for d in range(len(u_op))]
    max_full = {"value": 0.0, "ratio": 0.0, "loc": None}
    max_sus = {"value": 0.0, "ratio": 0.0, "loc": None, "allow": 0.0}
    max_exp = {"value": 0.0, "ratio": 0.0, "loc": None, "allow": 0.0}
    max_hoop = {"value": 0.0, "ratio": 0.0, "loc": None, "allow": 0.0}
    max_occ = {"value": 0.0, "ratio": 0.0, "loc": None, "allow": 0.0,
               "case": None}
    occ_cases = {}
    u_w, r_w = results["W"]
    u_t, r_t = results["T"]
    state = results.get("state") or {}
    contacts = state.get("contacts") or {}
    friction = state.get("friction") or {}

    for grade in {c.material for c in conds.values()}:
        for msg in pt.material_warnings(grade):
            if msg not in model.warnings:
                model.warnings.append(msg)

    for idx, (el, beam, weight) in enumerate(zip(model.elements, beams, weights)):
        cond = conds[el.line]
        mat = pt.MATERIALS[cond.material]
        E = mat["E"] / 1e6
        sh = pt.allowable(cond.material, cond.analysis_temp)
        sc = pt.allowable(cond.material, cond.t1_c)
        # B31.3 302.3.5(d): f = 6 N^-0.2 <= fm, never above fm
        f_used, f_note = expansion_factor(cond, f_default)
        if f_note and f_note not in model.warnings:
            model.warnings.append(f_note)
        sa_1a = f_used * (1.25 * sc + 0.25 * sh)

        u_wl = _local_disp(beam, u_w, el)
        u_tl = _local_disp(beam, u_t, el)
        q_wl = beam.uniform_load_local(
            beam_to_local(beam, [0.0, 0.0, -weight]))
        f_w = beam.end_forces(u_wl, q_wl)
        f_w_op = (beam.end_forces(_local_disp(beam, results["W_OPE"][0], el),
                                  q_wl) if "W_OPE" in results else None)
        f_t = beam.end_forces(u_tl, thermal[idx])
        n_s, mi_s, mj_s, mt_s = beam.stress_resultants(f_w)
        n_t, mi_t, mj_t, mt_t = beam.stress_resultants(f_t)
        f_r = (beam.end_forces(_local_disp(beam, u_range, el), t_range[idx])
               if u_range is not None else None)
        mt_r = beam.stress_resultants(f_r)[3] if f_r is not None else 0.0

        t_eff = el.sec.wall * (1.0 - cond.mill_tol_pct / 100.0) - cond.corrosion_mm
        if t_eff <= 0:
            t_eff = el.sec.wall
        p_an = cond.analysis_pressure
        hoop = p_an * el.sec.od / (2.0 * t_eff) if p_an else 0.0
        # B31.3-2016 320.2: sustained (and occasional) stresses use the
        # section less allowances (c), not the mill tolerance: Slp from the
        # pressure end force on that wall, Sb = Ii M / Z with that Z.
        z_s, slp = sustained_section(el.sec, cond.corrosion_mm, p_an)

        ends = []
        for label in ("i", "j"):
            sb_s = intensified_moment(beam, f_w, el, label, True) / z_s
            sb_t = intensified_moment(beam, f_t, el, label, False) / el.sec.Z
            st_s = mt_s / (2.0 * z_s)
            st_t = mt_t / (2.0 * el.sec.Z)
            if method == "additive":
                sl = slp + sb_s + st_s
            else:
                sl = math.hypot(slp + sb_s, 2.0 * st_s)
            se = math.sqrt(sb_t ** 2 + 4.0 * st_t ** 2)
            se_install = se
            se_full = None
            if f_r is not None:
                sb_r = intensified_moment(beam, f_r, el, label, False) / el.sec.Z
                st_r = mt_r / (2.0 * el.sec.Z)
                se_full = math.sqrt(sb_r ** 2 + 4.0 * st_r ** 2)
                se = max(se, se_full)
            # B31.3 302.3.5(c): with supports active in some conditions and
            # inactive in others, SL is the larger of the installed and the
            # operating support state (a shoe that lifts off carries nothing)
            sl_installed = sl
            sl_ope = (_sl_from(beam, f_w_op, el, label, slp, z_s, method)
                      if f_w_op is not None else sl)
            if str(cond.sl_support_state).lower() != "installed":
                sl = max(sl, sl_ope)
            if cond.liberal_allowable and sh > sl:
                sa = f_used * (1.25 * (sc + sh) - sl)            # eq. (1b)
                sa_eq = "1b"
            else:
                sa = sa_1a                                       # eq. (1a)
                sa_eq = "1a"
            ends.append({
                "end": label,
                "node": model.nodes[el.i if label == "i" else el.j].name,
                "SL": sl, "Sh": sh, "SL_ratio": sl / sh if sh else 0.0,
                "SE": se, "SA": sa, "SE_ratio": se / sa if sa else 0.0,
                "SA_eq": sa_eq, "SL_installed": sl_installed,
                "SE_install": se_install, "SE_full_range": se_full,
                "SL_operating_state": sl_ope,
                "f": f_used, "Sc": sc, "Sh": sh,
                "Sb": sb_s, "St": st_s, "Mt": mt_s, "N": n_s,
            })

        # Occasional check, B31.3 302.3.6, as CAESAR builds it: the case
        # OPE+wind (W+T+P+wind, gaps and friction included) minus OPE is the
        # occasional load alone (L15 = L6 - L2), and its stress is added to
        # the sustained stress (L23 = L14 + L15, ABS).
        if "OPE_OCC" in results:          # design-basis EXP, operating OCC
            u_opl = _local_disp(beam, results["OPE_OCC"][0], el)
        else:
            u_opl = [a + b for a, b in zip(u_wl, u_tl)]
        occ_entry = {}
        for name, (_vector, loads) in (occasional or {}).items():
            u_ol = _local_disp(beam, results[name][0], el)
            q_o = beam.uniform_load_local(loads[idx])
            s_occ = _code_stress(
                beam, [u_ol[k] - u_opl[k] for k in range(12)], q_o,
                el, 0.0, method, z_s)
            for end in ends:
                label = end["end"]
                value = end["SL"] + s_occ[label]
                allow = 1.33 * sh
                ratio = value / allow if allow else 0.0
                occ_entry[name] = max(occ_entry.get(name, 0.0), value)
                seen = occ_cases.setdefault(
                    name, {"case": name, "max_value": 0.0, "location": None,
                           "allowable": allow, "ratio": 0.0})
                if value > seen["max_value"]:
                    seen.update({"max_value": value, "ratio": ratio,
                                 "location": f"{el.comp} {end['node']}"})
                if value > max_occ["value"]:
                    max_occ = {"value": value, "ratio": ratio, "allow": allow,
                               "loc": f"{el.comp} {end['node']}", "case": name}
        entry = {
            "element": idx + 1,
            "from": model.nodes[el.i].name,
            "to": model.nodes[el.j].name,
            "type": el.comp,
            "line": el.line,
            "od_mm": el.sec.od, "wall_mm": el.sec.wall,
            "sif": el.sif, "length_mm": beam.L,
            "material": cond.material,
            "pressure_mpa": cond.pressure_mpa,
            "pressure_op_mpa": cond.op_pressure,
            "t_design_c": cond.design_temp,
            "t_op_c": cond.t2_c,
            "basis": cond.basis,
            "analysis_pressure_mpa": p_an,
            "analysis_t_c": cond.analysis_temp,
            "f_factor": f_used, "Sc_mpa": sc, "Sh_mpa": sh,
            "hoop_mpa": hoop,
            "weight_kg": el.weight_kg,
            "ends": ends,
        }
        if occ_entry:
            entry["occasional_mpa"] = {k: round(v, 2)
                                      for k, v in occ_entry.items()}
        elements.append(entry)

        for e in ends:
            loc = f"{el.comp} {e['node']}"
            if e["SL"] > max_sus["value"]:
                max_sus = {"value": e["SL"], "ratio": e["SL_ratio"],
                           "loc": loc, "allow": sh}
            if e["SE"] > max_exp["value"]:
                max_exp = {"value": e["SE"], "ratio": e["SE_ratio"],
                           "loc": loc, "allow": e["SA"]}
            if e["SE_full_range"] is not None and \
                    e["SE_full_range"] > max_full["value"]:
                max_full = {"value": e["SE_full_range"], "loc": loc,
                            "ratio": e["SE_full_range"] / e["SA"]
                            if e["SA"] else 0.0,
                            "install": e["SE_install"]}
        if hoop > max_hoop["value"]:
            max_hoop = {"value": hoop, "loc": f"{el.comp} {el.line}",
                        "ratio": hoop / sh if sh else 0.0, "allow": sh}

    # a check that never sees stress still has an allowable to show
    if elements:
        first = elements[0]["ends"][0]
        if not max_sus["allow"]:
            max_sus["allow"] = first["Sh"]
        if not max_exp["allow"]:
            max_exp["allow"] = first["SA"]

    supports = []
    for node in model.nodes:
        if not node.restraints:
            continue
        fw = [r_w.get(6 * node.id + d, 0.0) for d in range(3)]
        ft = [r_t.get(6 * node.id + d, 0.0) for d in range(3)]
        entry = {
            "node": node.name,
            "type": ",".join(sorted({k for k, _ in node.restraints})),
            "skey": ",".join(sorted({l for _, l in node.restraints})),
            "position_mm": [round(c, 1) for c in node.pos],
        }
        if node.gap:
            entry["gaps"] = {
                kind: {"free_travel_mm": free,
                       "state": ("closed" if 6 * node.id +
                                 {"X": 0, "Y": 1, "Z": 2}[kind] in contacts
                                 else "open")}
                for kind, free in node.gap.items()}
        if node.mu:
            entry["mu"] = node.mu
            entry["friction_N"] = round(friction.get(node.id, 0.0), 1)
        if mdl.effective_spring(node):
            uz_w = u_w[6 * node.id + 2]
            uz_t = u_t[6 * node.id + 2]
            f_sus = mdl.spring_force(node, uz_w)
            f_op = mdl.spring_force(node, uz_w + uz_t)
            # a spring adds to whatever rigid restraint the node may also have
            fw[2] += f_sus
            ft[2] += f_op - f_sus
            entry.update({
                "spring": True,
                "spring_k_N_mm": round(node.spring["k"], 2),
                "spring_cold_N": round(node.spring["cold"], 1),
                "spring_sustained_N": round(f_sus, 1),
                "spring_operating_N": round(f_op, 1),
                "spring_travel_mm": round(uz_w + uz_t, 2),
                "spring_settle_mm": round(uz_w, 2),
                "spring_thermal_mm": round(uz_t, 2),
            })
        const = (state.get("constant") or {}).get(node.name)
        if const is not None:
            # a constant-effort hanger carries the same load hot and cold
            fw[2] += const
            entry["constant_N"] = round(const, 1)
        entry["sustained_N"] = [round(c, 1) for c in fw]
        entry["thermal_N"] = [round(c, 1) for c in ft]
        entry["operating_N"] = [round(fw[i] + ft[i], 1) for i in range(3)]
        entry["vertical_operating_N"] = entry["operating_N"][2]
        # moments (N·m) and every load case, for nozzle / anchor tables
        mw = [r_w.get(6 * node.id + d, 0.0) / 1000.0 for d in (3, 4, 5)]
        mt = [r_t.get(6 * node.id + d, 0.0) / 1000.0 for d in (3, 4, 5)]
        entry["sustained_Nm"] = [round(c, 1) for c in mw]
        entry["thermal_Nm"] = [round(c, 1) for c in mt]
        entry["operating_Nm"] = [round(mw[i] + mt[i], 1) for i in range(3)]
        cases = {"SUS": fw + mw, "OPE": [fw[i] + ft[i] for i in range(3)]
                 + [mw[i] + mt[i] for i in range(3)], "EXP": ft + mt}
        if "OPE_MIN" in results:
            r_mn = results["OPE_MIN"][1]
            mn = ([r_mn.get(6 * node.id + d, 0.0) for d in range(3)]
                  + [r_mn.get(6 * node.id + d, 0.0) / 1000.0
                     for d in (3, 4, 5)])
            if mdl.effective_spring(node):
                mn[2] += mdl.spring_force(
                    node, results["OPE_MIN"][0][6 * node.id + 2])
            cases["OPE@MDMT"] = mn
            cases["EXP(full)"] = [cases["OPE"][k] - mn[k] for k in range(6)]
        for name, (_v, _l) in (occasional or {}).items():
            r_o = results[name][1]
            oc = ([r_o.get(6 * node.id + d, 0.0) for d in range(3)]
                  + [r_o.get(6 * node.id + d, 0.0) / 1000.0
                     for d in (3, 4, 5)])
            if mdl.effective_spring(node):
                oc[2] += mdl.spring_force(node, results[name][0][6 * node.id + 2])
            cases[name] = oc
        entry["cases"] = {k: [round(c, 1) for c in v] for k, v in cases.items()}
        if "OPE_MIN" in results:
            entry["min_operating_N"] = entry["cases"]["OPE@MDMT"][:3]
        supports.append(entry)

    disp = []
    for node in model.nodes:
        d = [u_t[6 * node.id + k] for k in range(3)]
        g = [u_w[6 * node.id + k] for k in range(3)]
        total = [d[k] + g[k] for k in range(3)]
        disp.append({"node": node.name, "position_mm": node.pos,
                     "thermal_mm": d, "sustained_mm": g,
                     "magnitude_mm": math.sqrt(sum(c * c for c in total)),
                     "thermal_magnitude_mm": math.sqrt(
                         sum(c * c for c in d))})
    worst = max(disp, key=lambda d: d["thermal_magnitude_mm"]) if disp else None

    total_weight = (sum(w * b.L for w, b in zip(weights, beams))
                    + sum(el.weight_kg * 9.80665 for el in model.elements))
    sum_reaction = sum(r_w.get(6 * n.id + 2, 0.0) for n in model.nodes
                       if n.restraints)
    for node in model.nodes:
        if mdl.effective_spring(node):
            sum_reaction += mdl.spring_force(node, u_w[6 * node.id + 2])
    sum_reaction += sum((state.get("constant") or {}).values())

    ok = (max_sus["ratio"] <= 1.0 and max_exp["ratio"] <= 1.0
          and max_hoop["ratio"] <= 1.0
          and (not max_occ["case"] or max_occ["ratio"] <= 1.0))
    recs = []
    if not ok:
        recs.append("Code stress or hoop stress ratio exceeds 1.0: add "
                    "flexibility (loops/offsets) or revise supports.")
    if max_sus["ratio"] > 0.8:
        recs.append("Sustained stress above 80% of allowable: review span "
                    "and support spacing.")
    if max_exp["ratio"] > 0.8:
        recs.append("Expansion stress above 80% of allowable: add an expansion "
                    "loop or reduce restraint.")
    if max_occ["case"] and max_occ["ratio"] > 0.8:
        recs.append("Occasional stress above 80% of 1.33*Sh: check wind/seismic "
                    "restraint spacing.")
    if not recs:
        recs.append("All checks within allowable for the modelled cases.")

    return {
        "units": {"length": "mm", "force": "N", "stress": "MPa",
                  "temperature": "degC"},
        "code": "ASME B31.3",
        "material_table": {
            "edition": pt.EDITION,
            "materials_used": sorted({c.material for c in conds.values()}),
            "edition_by_material": {g: pt.edition_of(g)
                                    for g in sorted({c.material
                                                     for c in conds.values()})},
            "provenance_by_material": {g: pt.material(g)["provenance"]
                                       for g in sorted({c.material
                                                        for c in conds.values()})},
            "note": pt.VERIFY_NOTE,
        },
        "method": method,
        "cases": (["W+P (sustained)", "OPE = W+T+P",
                   "EXP = OPE - SUS"] + sorted(occ_cases)),
        "support_model": {
            "free_travel": "one-sided gap vertically, two-sided on a guide",
            "liftoff": "shoes/rests are one-sided (+Y): the pipe may lift off",
            "friction": "Coulomb stick/slip at Mu * the support's own normal "
                        "force, iterated in OPE and each OCC case",
            "contacts_closed": len(contacts),
            "friction_supports": len(friction),
            "friction_stuck": state.get("stuck", []),
            "lifted_sus": [model.nodes[d // 6].name
                           for d in (state.get("lifted") or {}).get("SUS", [])],
            "lifted_ope": [model.nodes[d // 6].name
                           for d in (state.get("lifted") or {}).get("OPE", [])],
            "imposed_movements": {n.name: n.disp for n in model.nodes
                                  if n.disp},
            "converged": state.get("converged", True),
        },
        "formula": ("SL = hypot(Slp + Ii*Mb/Z, 2*St), Ii = max(0.75i, 1); "
                    "Slp = P*d^2/(D^2-d^2), Z on t-c; "
                    "OCC = SL + S(OPE+occ - OPE); "
                    "SE = sqrt(Sb^2 + 4*St^2); SA = f*(1.25*Sc + 0.25*Sh)"),
        "stress_results": {
            "code_compliance": "pass" if ok else "fail",
            "sustained_stress": {"max_value": round(max_sus["value"], 2),
                                 "allowable": round(max_sus["allow"], 2),
                                 "location": max_sus["loc"],
                                 "ratio": round(max_sus["ratio"], 3)},
            "expansion_stress": {"max_value": round(max_exp["value"], 2),
                                 "allowable": round(max_exp["allow"], 2),
                                 "location": max_exp["loc"],
                                 "ratio": round(max_exp["ratio"], 3)},
            "hoop_stress": {"max_value": round(max_hoop["value"], 2),
                            "allowable": round(max_hoop["allow"], 2),
                            "location": max_hoop["loc"],
                            "ratio": round(max_hoop["ratio"], 3)},
            "occasional_stress": {
                "max_value": round(max_occ["value"], 2),
                "allowable": round(max_occ["allow"], 2),
                "location": max_occ["loc"],
                "ratio": round(max_occ["ratio"], 3),
                "case": max_occ["case"],
                "modelled": bool(max_occ["case"]),
            },
        },
        "occasional_cases": [
            {"case": c["case"], "max_value": round(c["max_value"], 2),
             "allowable": round(c["allowable"], 2),
             "location": c["location"], "ratio": round(c["ratio"], 3)}
            for c in sorted(occ_cases.values(), key=lambda c: c["case"])],
        "equilibrium": {
            "total_weight_N": round(total_weight, 2),
            "sum_vertical_reaction_N": round(sum_reaction, 2),
            "residual_N": round(sum_reaction - total_weight, 2),
        },
        "node_displacements": disp,
        "support_schedule": supports,
        "nozzle_loads": nozzle_table(supports),
        "expansion_full_range": ({
            "mdmt_c": min((c.mdmt for c in conds.values()
                           if c.mdmt is not None), default=None),
            "max_value": round(max_full["value"], 2),
            "ratio": round(max_full["ratio"], 3),
            "location": max_full["loc"],
            "install_basis_mpa": round(max_full.get("install") or 0.0, 2),
        } if u_range is not None else None),
        "thermal_movements": {
            "max_displacement": round(worst["thermal_magnitude_mm"], 2)
            if worst else 0.0,
            "location": worst["node"] if worst else None,
        },
        "elements": elements,
        "warnings": model.warnings,
        "recommendations": recs,
    }


CASE_ORDER = ("SUS", "OPE", "EXP", "OPE@MDMT", "EXP(full)")


def nozzle_table(supports):
    """Anchor (nozzle / equipment) loads per load case and the governing
    value of each component with the case it comes from, as a stress
    report tables them (FX FY FZ N, MX MY MZ N·m)."""
    out = []
    for s in supports:
        if "ANCHOR" not in s["type"].split(","):
            continue
        cases = s.get("cases") or {}
        order = [c for c in CASE_ORDER if c in cases] + sorted(
            c for c in cases if c not in CASE_ORDER)
        rows = [{"case": c, "values": cases[c]} for c in order]
        governing = []
        for k in range(6):
            best = max(rows, key=lambda r: abs(r["values"][k]), default=None)
            governing.append({"value": best["values"][k] if best else 0.0,
                              "case": best["case"] if best else None})
        out.append({"node": s["node"], "skey": s["skey"],
                    "position_mm": s["position_mm"], "rows": rows,
                    "max": governing})
    return out


def expansion_factor(cond, f_default=1.0):
    """(f, warning) per B31.3 302.3.5(d): f = 6.0 N^-0.2 <= fm.

    fm = 1.2 for ferrous materials with SMTS <= 517 MPa at metal temperatures
    <= 371 C, otherwise 1.0. A given f above fm is cut back to fm (and said
    so): a larger f is not a code allowable, it only hides overstress.
    """
    mat = pt.MATERIALS[cond.material]
    ferrous = not str(mat.get("spec", "")).upper().startswith(("ASTM B", "B"))
    smts = mat.get("smts_mpa", 0.0) or 0.0
    fm = 1.2 if (ferrous and 0 < smts <= 517.0
                 and cond.analysis_temp <= 371.0) else 1.0
    if cond.cycles and cond.cycles > 0:
        return min(6.0 * cond.cycles ** -0.2, fm), None
    f = cond.f_factor if cond.f_factor > 0 else f_default
    if f > fm + 1e-9:
        return fm, (f"{cond.material}: f = {f:g} exceeds the B31.3 302.3.5(d) "
                    f"limit fm = {fm:g}; f = {fm:g} used")
    return f, None


def _sl_from(beam, f_local, el, label, slp, z_s, method):
    """Sustained code stress at one end from local end forces."""
    _n, _mi, _mj, mt = beam.stress_resultants(f_local)
    sb = intensified_moment(beam, f_local, el, label, True) / z_s
    st = mt / (2.0 * z_s)
    return slp + sb + st if method == "additive" else math.hypot(slp + sb,
                                                                 2.0 * st)


def sustained_index(sif):
    """B31.3-2016 320.2: Ii = Io = 0.75 i, but not less than 1.0."""
    return max(0.75 * sif, 1.0)


def sustained_section(sec, corrosion_mm, pressure_mpa):
    """(Z, Slp) on the wall less corrosion, B31.3-2016 320.2.

    Corrosion is taken from the bore. Slp = P d^2 / (D^2 - d^2), the
    pressure end force over the metal area - what CAESAR II reports as the
    sustained axial stress.
    """
    D = sec.od
    t = sec.wall - (corrosion_mm or 0.0)
    if t <= 0:
        t = sec.wall
    d = D - 2.0 * t
    z = math.pi * (D ** 4 - d ** 4) / (32.0 * D)
    slp = pressure_mpa * d * d / (D * D - d * d) if pressure_mpa else 0.0
    return z, slp


def intensified_moment(beam, f_local, el, end, sustained):
    """sqrt((ii Mi)^2 + (io Mo)^2) at one end, B31.3 319.4.4 / 320.2.

    Mi is the in-plane moment of a bend (about its plane normal), Mo the
    out-of-plane one. Sustained/occasional use Ii = max(0.75 ii, 1) and
    Io = max(0.75 io, 1). Straight pipe and fittings without a bend plane
    use their single SIF.
    """
    my, mz = (f_local[4], f_local[5]) if end == "i" else (f_local[10],
                                                          f_local[11])
    ii, io = mdl.bend_sifs(el)
    if sustained:
        ii, io = sustained_index(ii), sustained_index(io)
    total = math.hypot(my, mz)
    if not el.normal or ii == io:
        return ii * total
    R = beam.R
    mg = [my * R[1][k] + mz * R[2][k] for k in range(3)]
    m_in = abs(sum(mg[k] * el.normal[k] for k in range(3)))
    m_out = math.sqrt(max(total * total - m_in * m_in, 0.0))
    return math.hypot(ii * m_in, io * m_out)


def _code_stress(beam, u_local, f_eq_local, el, slp, method, z=None):
    """Sustained/occasional code stress at both ends: Slp + Ii Mb/Z."""
    f = beam.end_forces(u_local, f_eq_local)
    _n, _m_i, _m_j, m_t = beam.stress_resultants(f)
    z = z or el.sec.Z
    out = {}
    for label in ("i", "j"):
        sb = intensified_moment(beam, f, el, label, True) / z
        st = abs(m_t) / (2.0 * z)
        out[label] = (slp + sb + st if method == "additive"
                      else math.hypot(slp + sb, 2.0 * st))
    return out


def _local_disp(beam, u, el):
    gi = u[6 * el.i:6 * el.i + 6]
    gj = u[6 * el.j:6 * el.j + 6]
    return gi + gj
