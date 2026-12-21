"""Build a beam model from a parsed PCF.

Vertical axis is global Z, as plant-design PCF coordinates are written.
Units: millimetres.
"""

import math
from dataclasses import dataclass, field

from . import pcf as pcfmod
from . import pipe_tables as pt
from .beam import Section

TOL = 1.0          # mm, endpoint coincidence
MERGE_TOL = 2.0    # mm, endpoint merge for rounding in PCF writers


@dataclass
class LineConditions:
    material: str = "A106-B"
    schedule: str = "40"
    wall_mm: float = 0.0
    pressure_mpa: float = 0.0          # design pressure: hoop, SL, wall check
    pressure_op_mpa: float = 0.0       # operating pressure (0 -> design)
    t1_c: float = 20.0                 # installation temperature
    t2_c: float = 20.0                 # operating temperature: expansion
    t_design_c: float = 0.0            # design temperature (0 -> t2)
    # minimum design metal temperature (MDMT). Below t1 it widens the
    # expansion range: B31.3 319.3.1 takes the full range from the lowest to
    # the highest metal temperature (CAESAR L22 = OPE(T1) - OPE(T2=MDMT)).
    # None -> the range starts at the installation temperature t1.
    t_min_c: float | None = None
    basis: str = "design"              # "design" or "oper": what analysis uses
    corrosion_mm: float = 0.0
    mill_tol_pct: float = 12.5
    fluid_density: float = 1000.0
    insulation_mm: float = 0.0
    insulation_density: float = 0.0
    wind_n_m2: float = 0.0         # occasional: wind pressure on the pipe OD
    seismic_g: float = 0.0         # occasional: horizontal ground acceleration
    wind_x_n_m2: float | None = None   # per-axis overrides; None -> wind_n_m2
    wind_z_n_m2: float | None = None
    seismic_x_g: float | None = None   # None -> seismic_g
    seismic_z_g: float | None = None
    f_factor: float = 1.0
    # B31.3 302.3.5(d): equivalent full cycles N; when given, f = 6 N^-0.2
    cycles: float = 0.0
    # B31.3 eq. (1b): SA = f[1.25(Sc + Sh) - SL] where Sh > SL (CAESAR's
    # "liberal" allowable); False keeps eq. (1a), SA = f(1.25 Sc + 0.25 Sh)
    liberal_allowable: bool = True
    # which support state SL is taken in: "installed" (default) = CAESAR's
    # default L14 (W+P1) only; "both" = the larger of installed and
    # operating (shoes that lift off in OPE carry nothing), the conservative
    # B31.3 302.3.5(c) reading where supports are active in some conditions
    # and inactive in others
    sl_support_state: str = "installed"

    @classmethod
    def from_dict(cls, d):
        fields = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in fields})

    @property
    def design_temp(self):
        """Temperature that selects the basic allowable stress (B31.3 Sh)."""
        return self.t_design_c if self.t_design_c > 0 else self.t2_c

    @property
    def op_pressure(self):
        return self.pressure_op_mpa if self.pressure_op_mpa > 0 else self.pressure_mpa

    @property
    def analysis_pressure(self):
        """Pressure the code check is run at: design, or operating when asked."""
        return self.op_pressure if self.basis == "oper" else self.pressure_mpa

    @property
    def analysis_temp(self):
        return self.t2_c if self.basis == "oper" else self.design_temp

    @property
    def mdmt(self):
        """MDMT when it lies below the installation temperature, else None."""
        if self.t_min_c is None:
            return None
        try:
            t = float(self.t_min_c)
        except (TypeError, ValueError):
            return None
        return t if t < self.t1_c - 0.01 else None

    # CAESAR defines wind and seismic as separate per-direction load vectors,
    # so each axis can carry its own magnitude; a missing one falls back to the
    # single wind_n_m2 / seismic_g value.
    @property
    def wind_x(self):
        return self.wind_n_m2 if self.wind_x_n_m2 is None else self.wind_x_n_m2

    @property
    def wind_z(self):
        return self.wind_n_m2 if self.wind_z_n_m2 is None else self.wind_z_n_m2

    @property
    def quake_x(self):
        return self.seismic_g if self.seismic_x_g is None else self.seismic_x_g

    @property
    def quake_z(self):
        return self.seismic_g if self.seismic_z_g is None else self.seismic_z_g


@dataclass
class Node:
    id: int
    pos: tuple
    name: str
    restraints: list = field(default_factory=list)   # [(kind, label)]
    tags: list = field(default_factory=list)
    spring: dict = None            # {"k": N/mm, "cold": N} for SPRING supports
    gap: dict = field(default_factory=dict)   # {kind: free travel mm}
    mu: float = 0.0                # friction coefficient at this support
    # vertical rest that only pushes up (CAESAR "+Y"): the pipe may lift off.
    # None = no vertical rest yet; False once a two-way vertical restraint
    # (U-bolt, clamp, explicit Z) sits here, which then holds both ways.
    liftoff: bool = None
    # imposed operating movement [dx, dy, dz] mm of a restrained node (a nozzle
    # that grows with its vessel/header): applied in OPE and OCC, not in SUS
    disp: list = None
    # lateral spring rate (N/mm) of a sway brace at this node
    sway_k: float = 0.0


@dataclass
class Element:
    i: int
    j: int
    sec: Section
    kind: str
    comp: str
    line: str
    sif: float = 1.0
    radius: float = 0.0
    rigid: bool = False
    weight_kg: float = 0.0         # component weight (valve, reducer, ...)
    # bend plane normal (global unit vector) of an elbow, so its moments split
    # into in-plane and out-of-plane parts for B31.3 App. D ii / io
    normal: tuple = None


@dataclass
class Model:
    nodes: list = field(default_factory=list)
    elements: list = field(default_factory=list)
    lines: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    pcf: object = None


# Support types as spoolyard names them (src/core/components.ts, category
# 'supports'), each mapped to the DOFs this solver can restrain.  The last
# three are extensions the spoolyard catalogue has no name for.
SUPPORT_TYPES = (
    ("ANCHOR", "앵커", "ANCHOR"),
    ("SHOE", "파이프 슈", "Z"),
    ("BASE-SUPPORT", "베이스 서포트", "Z"),
    ("DUMMY-LEG", "더미 레그", "Z"),
    ("TRUNNION", "트러니언", "Z"),
    ("U-BOLT", "U-볼트", "Z"),
    ("HANGER", "행거", "Z"),
    ("GUIDE", "가이드", "LATERAL"),
    ("BASE-GUIDE", "베이스 가이드", "LATERAL"),
    ("SPRING-SUPPORT", "스프링 서포트", "SPRING"),
    ("SPRING-HANGER", "스프링 행거", "SPRING"),
    ("GUIDE-X", "가이드 (X축)", "X"),
    ("GUIDE-Y", "가이드 (Y축)", "Y"),
    ("AXSTOP", "축스톱", "AXIAL"),
    ("RISER-CLAMP", "라이저 클램프", "Z"),
    ("RISER-GUIDE", "라이저 가이드", "LATERAL"),
    ("TRUNNION-SHOE", "트루니언+슈", "Z"),
    ("TRUNNION-GUIDE", "트루니언+가이드", "LATERAL"),
    # stress-isometric legend types. A kind joined by "+" restrains each part
    # (a guide that also rests, a 3-way restraint, a stopper on a rest).
    ("RESTING", "레스팅", "Z"),
    ("RIGID-HANGER", "리지드 행거", "Z"),
    ("ONLY-GUIDE", "온리 가이드", "LATERAL"),
    ("GUIDE-REST", "가이드+레스팅", "LATERAL+Z"),
    ("3-WAY", "3방향 구속", "X+Y+Z"),
    ("DIR-STOPPER", "방향 스토퍼", "AXIAL+Z"),
    ("ONE-DIR-STOPPER", "단방향 스토퍼", "AXIAL1+Z"),
    ("VARIABLE-SPRING", "베리어블 스프링", "SPRING"),
    ("CONSTANT-SPRING", "콘스턴트 스프링", "CONSTANT"),
    ("SNUBBER", "유압 스너버", "SNUBBER"),
    ("SWAY-BRACE", "스웨이 브레이스", "SWAY"),
    ("SWAY-STRUT", "스웨이 스트럿", "LATERAL"),
)
SUPPORT_KIND = {code: kind for code, _label, kind in SUPPORT_TYPES}
SUPPORT_LABEL = {code: label for code, label, _kind in SUPPORT_TYPES}
SUPPORT_CODE = {}
for _code, _label, _kind in SUPPORT_TYPES:
    SUPPORT_CODE.setdefault(_kind, _code)
# restraint kinds a solver DOF set exists for (composite kinds split into these)
BASE_KINDS = ("ANCHOR", "X", "Y", "Z", "LATERAL", "AXIAL", "AXIAL1", "SPRING",
              "CONSTANT", "SNUBBER", "SWAY")
SUPPORT_CODE.setdefault("AXIAL1", "ONE-DIR-STOPPER")
SWAY_K_DEFAULT = 26.3        # N/mm (150 lb/in), a typical sway brace rate


def kind_parts(kind):
    """'LATERAL+Z' -> ['LATERAL', 'Z']."""
    return [k for k in str(kind or "").split("+") if k]

SUPPORT_SKEY = {
    "ANCH": "ANCHOR", "ANC": "ANCHOR", "ANCHOR": "ANCHOR",
    "REST": "Z", "REST1": "Z", "SUP": "Z", "SHOE": "Z", "GT": "Z",
    "SKID": "Z", "BASE": "Z", "RSR": "Z",
    "GUID": "LATERAL", "GUIDE": "LATERAL", "GU": "LATERAL",
    "LIM": "AXIAL", "STOP": "AXIAL", "AX": "AXIAL",
    "01HG": "SPRING", "02HG": "SPRING", "HG": "SPRING", "SH": "SPRING",
    "RH": "SPRING", "CH": "SPRING", "SPRG": "SPRING", "HANG": "SPRING",
}
# Our own type codes also act as SKEYs, so a saved PCF reloads its supports.
SUPPORT_SKEY.update({code: kind for code, _label, kind in SUPPORT_TYPES})

# SUPPORT-DIRECTION values to a restrained global axis
DIRECTION_AXIS = {
    "X": "X", "+X": "X", "-X": "X", "EAST": "X", "WEST": "X",
    "Y": "Y", "+Y": "Y", "-Y": "Y", "NORTH": "Y", "SOUTH": "Y",
    "Z": "Z", "+Z": "Z", "-Z": "Z", "UP": "Z", "DOWN": "Z",
    "NORTH UP": "Z", "VERTICAL": "Z",
}


# Vertical rests the pipe merely sits on: one-sided, it can lift off them
# (CAESAR "+Y"). U-bolts, riser clamps, hangers and an explicit vertical
# SUPPORT-DIRECTION stay two-way.
ONE_SIDED = {"SHOE", "BASE-SUPPORT", "DUMMY-LEG", "TRUNNION", "TRUNNION-SHOE",
             "REST", "REST1", "SUP", "GT", "SKID", "BASE", "RSR",
             # legend types that sit on the pipe or hang it on a rod: a rod
             # carries tension only, so neither can pull the pipe down
             "RESTING", "RIGID-HANGER", "GUIDE-REST", "DIR-STOPPER",
             "ONE-DIR-STOPPER"}
UPWARD_DIRECTIONS = {"+Y", "+Z", "UP"}


def mark_vertical(node, one_sided):
    """Record whether the node's vertical rest is one-sided (see Node.liftoff)."""
    if not one_sided:
        node.liftoff = False
    elif node.liftoff is None:
        node.liftoff = True


SPRING_KEYS = ("SPRING-RATE", "SPRING-CONSTANT", "SPRING-K", "SPRING STIFFNESS")
COLD_KEYS = ("COLD-LOAD", "INSTALLED-LOAD", "SPRING-COLD-LOAD")
MU_KEYS = ("MU", "FRICTION", "FRICTION-COEFFICIENT")
GAP_KEYS = ("GAP", "CLEARANCE")


def _number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def has_spring(node):
    """The node carries a SPRING restraint, with or without a rate."""
    return any(kind == "SPRING" for kind, _ in node.restraints)


def rigid_vertical(node):
    """A rigid restraint already fixes the vertical DOF here."""
    return any(kind in ("ANCHOR", "Z") for kind, _ in node.restraints)


def effective_spring(node):
    """The spring actually carrying load, or None.

    A spring on a node that a rigid restraint already fixes vertically cannot
    move, so its cold load would count the reaction twice: it is ignored (and
    analyse() warns). Without a positive rate the node is held rigid instead.
    """
    if not node.spring or not has_spring(node) or rigid_vertical(node):
        return None
    return node.spring


def spring_force(node, uz):
    """Spring force on the pipe (+Z) at upward displacement `uz`.

    F = cold - k uz: a hanger relaxes as the pipe rises, and a base spring
    under the pipe also unloads as it rises, so one rule covers both.
    """
    spring = effective_spring(node)
    if spring is None:
        return 0.0
    return spring["cold"] - spring["k"] * uz


def _free_travel(attrs):
    """Gap (mm) of a support: a GAP attribute, or a CAESAR-style NAME.

    Isometrics name a gapped restraint 'Z Gap3.000', so that spelling is read
    too; without one the support touches the pipe at installation.
    """
    gap = next((v for v in (_number(attrs.get(key)) for key in GAP_KEYS)
                if v is not None), None)
    if gap is None:
        name = str(attrs.get("NAME", ""))
        at = name.upper().find("GAP")
        if at >= 0:
            words = name[at + 3:].strip().split()
            gap = _number(words[0]) if words else None
    return gap if gap and gap > 0 else 0.0


DISP_KEYS = ("DISPLACEMENT", "THERMAL-MOVEMENT", "MOVEMENT", "ANCHOR-MOVEMENT")


def _vector(value):
    """'dx dy dz' (or a 3-list) as floats, else None."""
    if value is None:
        return None
    parts = value if isinstance(value, (list, tuple)) else \
        str(value).replace(",", " ").split()
    nums = [_number(p) for p in parts[:3]]
    if len(nums) != 3 or any(v is None for v in nums):
        return None
    return nums if any(nums) else None


def _movement(attrs):
    """Imposed operating movement of an anchor, mm (CAESAR D1): the nozzle
    or header it is welded to grows thermally and carries the pipe with it."""
    return next((v for v in (_vector(attrs.get(key)) for key in DISP_KEYS)
                 if v), None)


def _friction(attrs):
    """Friction coefficient of a support, 0 when it slides freely."""
    mu = next((v for v in (_number(attrs.get(key)) for key in MU_KEYS)
               if v is not None), None)
    return mu if mu and mu > 0 else 0.0


def _spring_attrs(attrs):
    """Spring rate and cold load from a PCF support record, if it carries them."""
    k = next((v for v in (_number(attrs.get(key)) for key in SPRING_KEYS)
              if v and v > 0), None)
    cold = next((v for v in (_number(attrs.get(key)) for key in COLD_KEYS)
                 if v is not None), None)
    if k is None:
        return None
    return {"k": k, "cold": cold or 0.0}


def _plane_normal(a, c, b):
    """Unit normal of the plane through three bend points, or None."""
    u = [c[k] - a[k] for k in range(3)]
    v = [b[k] - c[k] for k in range(3)]
    n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2],
         u[0] * v[1] - u[1] * v[0]]
    size = math.sqrt(sum(x * x for x in n))
    return tuple(x / size for x in n) if size > 1e-9 else None


def bend_sifs(el):
    """(ii, io) of an element, B31.3 App. D: a bend has 0.9/h^(2/3) in plane
    and 0.75/h^(2/3) out of plane; anything else keeps its single SIF."""
    if el.kind == "elbow" and el.radius > 0 and el.normal:
        h = max(el.sec.wall * el.radius / el.sec.rm ** 2, 1e-6)
        return (max(0.9 / h ** (2.0 / 3.0), 1.0),
                max(0.75 / h ** (2.0 / 3.0), 1.0))
    return el.sif, el.sif


def _sif(kind, sec, radius):
    """Stress intensification factor, B31.3 App. D (single conservative value)."""
    if kind == "elbow" and radius > 0:
        h = sec.wall * radius / sec.rm ** 2
        h = max(h, 1e-6)
        return max(0.9 / h ** (2.0 / 3.0), 1.0)
    if kind == "tee":
        # B31.3 App. D welding tee (B16.9): h = 3.1 T/r, io = 0.9/h^(2/3)
        # (4.4 T/r is the B31.1 value and gives a ~20 % lower SIF)
        h = max(3.1 * sec.wall / sec.rm, 1e-6)
        return max(0.9 / h ** (2.0 / 3.0), 1.0)
    if kind == "olet":
        h = max(3.3 * sec.wall / sec.rm, 1e-6)
        return max(0.9 / h ** (2.0 / 3.0), 1.0)
    return 1.0


class _Builder:
    def __init__(self, conditions):
        self.conditions = conditions
        self.model = Model()
        self._index = {}
        self._forced = []      # [(pos, nid)] zero-gap joints (gaskets)
        self.scale = 1.0

    # ------------------------------------------------------------- node store
    def node(self, pos):
        pos = (pos[0] * self.scale, pos[1] * self.scale, pos[2] * self.scale)
        for forced_pos, nid in self._forced:
            if math.dist(forced_pos, pos) <= MERGE_TOL:
                return nid
        key = (round(pos[0] / MERGE_TOL), round(pos[1] / MERGE_TOL),
               round(pos[2] / MERGE_TOL))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for nid in self._index.get(
                            (key[0] + dx, key[1] + dy, key[2] + dz), ()):
                        n = self.model.nodes[nid]
                        if math.dist(n.pos, pos[:3]) <= MERGE_TOL:
                            return nid
        nid = len(self.model.nodes)
        self.model.nodes.append(Node(nid, pos[:3], f"N{nid + 1}"))
        self._index.setdefault(key, []).append(nid)
        return nid

    def line_conditions(self, pipeline):
        return (self.conditions.get(pipeline.upper())
                or self.conditions.get("DEFAULT") or LineConditions())

    def section(self, comp, point, cond, pipeline):
        bore = point[3]
        if bore is None:                    # CENTRE-POINT/CO-ORDS carry no bore
            bores = [p[3] for _k, p in comp.points if p[3] is not None]
            if not bores:
                raise ValueError("no bore on this record")
            bore = bores[0]
        nps = pt.nps_from_bore(bore, self.model.pcf.units_bore)
        od = pt.outside_diameter(nps)
        # a component may carry its own wall (mixed schedules on one line)
        own = _number(comp.attrs.get("WALL-THICKNESS"))
        wall = own or cond.wall_mm or pt.wall_thickness(nps, cond.schedule)
        sec = Section(od, wall)
        sec.area_ins = sec.with_insulation(cond.insulation_mm)
        return sec

    def component_weight(self, comp):
        """A valve/reducer weight in kg; PCF may write it in lb."""
        weight = comp.weight_kg()
        if weight and self.model.pcf.units_weight.upper().startswith("LB"):
            weight *= 0.45359237
        return weight

    def add(self, i, j, sec, kind, comp_type, pipeline, radius=0.0,
            rigid=False, weight_kg=0.0):
        if i == j:
            return None
        el = Element(i, j, sec, kind, comp_type, pipeline,
                     _sif(kind, sec, radius), radius, rigid, weight_kg)
        self.model.elements.append(el)
        return el

    # ------------------------------------------------------------------ build
    def build(self, text):
        p = pcfmod.parse(text)
        self.model.pcf = p
        self.model.warnings.extend(p.warnings)
        self.scale = 25.4 if p.units_coords.upper().startswith("INCH") else 1.0

        for comp in p.components:
            cond = self.line_conditions(comp.pipeline)
            try:
                self.component(comp, cond)
            except Exception as exc:      # keep going: report the record
                self.model.warnings.append(
                    f"line {comp.line_no}: {comp.type} skipped ({exc})")

        self.split_all_overlapping()
        return self.model

    def component(self, comp, cond):
        t = comp.type
        if t in pcfmod.BEND_TYPES:
            ends, centre = comp.ends, comp.centre
            if len(ends) == 2 and centre:
                a, c, b = ends[0], centre, ends[1]
                sec = self.section(comp, a, cond, comp.pipeline)
                radius = float(comp.attrs.get("BEND-RADIUS", 0) or 0)
                if radius <= 0:
                    radius = 1.5 * sec.od
                na, nc, nb = self.node(a), self.node(c), self.node(b)
                # three points span the plane; a single chord written back by
                # to_pcf carries it as BEND-NORMAL instead
                normal = _plane_normal(a, c, b) or (
                    tuple(_vector(comp.attrs.get("BEND-NORMAL")) or ()) or None)
                for i, j in ((na, nc), (nc, nb)):
                    el = self.add(i, j, sec, "elbow", t, comp.pipeline, radius)
                    if el is not None:
                        el.normal = normal
            elif len(ends) == 2:
                sec = self.section(comp, ends[0], cond, comp.pipeline)
                self.add(self.node(ends[0]), self.node(ends[1]), sec, "pipe",
                         t, comp.pipeline)
            else:
                raise ValueError("bend without two end points")
            return

        if t == "TEE":
            ends, centre, branch = comp.ends, comp.centre, comp.branch
            if len(ends) < 2 or not centre or not branch:
                raise ValueError("tee without run/branch points")
            sec = self.section(comp, ends[0], cond, comp.pipeline)
            nc = self.node(centre)
            self.add(self.node(ends[0]), nc, sec, "tee", t, comp.pipeline)
            self.add(nc, self.node(ends[1]), sec, "tee", t, comp.pipeline)
            self.add(nc, self.node(branch), sec, "tee", t, comp.pipeline)
            return

        if t == "OLET":
            centre, branch = comp.centre, comp.branch
            if not centre or not branch:
                raise ValueError("olet without centre/branch point")
            sec = self.section(comp, branch, cond, comp.pipeline)
            header = self.node(centre)
            self.add(header, self.node(branch), sec, "olet", t, comp.pipeline)
            return

        if t == "SUPPORT":
            coords = comp.coords
            if not coords:
                raise ValueError("support without CO-ORDS")
            nid = self.support_node(coords[:3])
            kind = SUPPORT_SKEY.get(comp.skey.upper())
            if kind is None:
                kind = "Z"
                self.model.warnings.append(
                    f"line {comp.line_no}: support SKEY {comp.skey!r} not "
                    f"mapped, modelled as a vertical rest")
            direction = comp.attrs.get("SUPPORT-DIRECTION", "").strip().upper()
            axis = DIRECTION_AXIS.get(direction)
            if axis and kind not in ("ANCHOR",) and "+" not in kind:
                kind = axis
            label = comp.skey or "SUP"
            if direction:
                label = f"{label}/{direction}"
            node = self.model.nodes[nid]
            gap = _free_travel(comp.attrs)
            for part in kind_parts(kind):     # e.g. GUIDE-REST: LATERAL + Z
                node.restraints.append((part, label))
                if part == "Z":
                    name = str(comp.attrs.get("NAME", "")).strip().upper()
                    mark_vertical(node, (comp.skey.upper() in ONE_SIDED
                                         and direction in ("",
                                                           *UPWARD_DIRECTIONS))
                                  or direction in UPWARD_DIRECTIONS
                                  or name in UPWARD_DIRECTIONS)
                if part == "SPRING":
                    node.spring = _spring_attrs(comp.attrs)
                if part == "SWAY":
                    rate = _spring_attrs(comp.attrs)
                    node.sway_k = (rate or {}).get("k") or SWAY_K_DEFAULT
                if gap and part in ("X", "Y", "Z") and "+" not in kind:
                    node.gap[part] = gap
            mu = _friction(comp.attrs)
            if mu:
                node.mu = mu
            move = _movement(comp.attrs)
            if move:
                node.disp = move
            return

        if t in ("BOLT",):
            return

        if t == "GASKET":
            # A gasket is a joint, not a member: its faces are one point.
            # Modelling its 3 mm as a full-section beam makes the stiffness
            # matrix ill-conditioned by many orders of magnitude.
            ends = comp.ends
            if len(ends) < 2:
                raise ValueError("gasket without two end points")
            nid = self.node(ends[0])
            self._forced.append((self._scaled(ends[1]), nid))
            return

        if t == "CAP":
            self.model.warnings.append(
                f"line {comp.line_no}: CAP adds no stiffness (ignored)")
            return

        if t in pcfmod.TWO_POINT_TYPES:
            ends = comp.ends
            if len(ends) < 2:
                raise ValueError("component without two end points")
            sec = self.section(comp, ends[0], cond, comp.pipeline)
            rigid = t in pcfmod.RIGID_TYPES
            kind = ("rigid" if rigid else
                    "expjt" if t == "EXPANSION-JOINT" else "pipe")
            self.add(self.node(ends[0]), self.node(ends[1]), sec, kind, t,
                     comp.pipeline, rigid=rigid,
                     weight_kg=self.component_weight(comp))
            return

        raise ValueError("unsupported record")

    # ------------------------------------------------------------------ splits
    def support_node(self, pos):
        return self.node(pos)

    def _scaled(self, point):
        return (point[0] * self.scale, point[1] * self.scale,
                point[2] * self.scale)

    def split_all_overlapping(self):
        """Split elements where another record created a node inside them.

        Supports and olets are placed by coordinate, not by node, so they land
        in the middle of a pipe and must be joined to it.
        """
        for node in list(self.model.nodes):
            for el in list(self.model.elements):
                if node.id in (el.i, el.j):
                    continue
                on = _project_on(el, self.model.nodes, node.pos)
                if on is not None:
                    self._split(el, node.id, on)
                    break

    def _split(self, el, node_id, t):
        a = self.model.nodes[el.i]
        b = self.model.nodes[el.j]
        self.model.elements.remove(el)
        self.add(el.i, node_id, el.sec, el.kind, el.comp, el.line,
                 el.radius, el.rigid, el.weight_kg / 2.0)
        self.add(node_id, el.j, el.sec, el.kind, el.comp, el.line,
                 el.radius, el.rigid, el.weight_kg / 2.0)
        assert a.id != b.id


def _project_on(el, nodes, p, tol=1.0):
    a = nodes[el.i].pos
    b = nodes[el.j].pos
    ab = [b[k] - a[k] for k in range(3)]
    ap = [p[k] - a[k] for k in range(3)]
    L2 = sum(c * c for c in ab)
    if L2 == 0:
        return None
    t = sum(ab[k] * ap[k] for k in range(3)) / L2
    if not (0.02 < t < 0.98):
        return None
    proj = [a[k] + t * ab[k] for k in range(3)]
    if math.dist(proj, p) > tol:
        return None
    return t


def support_kind(value):
    """The restrained DOFs for a support type code, PCF SKEY or legacy name."""
    text = str(value or "").strip().upper()
    if text in SUPPORT_KIND:
        return SUPPORT_KIND[text]
    if text in BASE_KINDS or all(p in BASE_KINDS for p in kind_parts(text)):
        return text
    return SUPPORT_SKEY.get(text, "Z")


def support_code(value):
    """The spoolyard type code for a code, kind or legacy name."""
    text = str(value or "").strip().upper()
    if text in SUPPORT_KIND:
        return text
    return SUPPORT_CODE.get(support_kind(text), "SHOE")


def has_spring_type(value):
    return support_kind(value) in ("SPRING", "SWAY")


def _split_at(model, el, pos):
    """Insert a node inside `el` at `pos` and split it in two."""
    nid = len(model.nodes)
    model.nodes.append(Node(nid, tuple(pos), f"S{nid}"))
    idx = model.elements.index(el)
    model.elements[idx:idx + 1] = [
        Element(el.i, nid, el.sec, el.kind, el.comp, el.line, el.sif,
                el.radius, el.rigid, el.weight_kg / 2.0, el.normal),
        Element(nid, el.j, el.sec, el.kind, el.comp, el.line, el.sif,
                el.radius, el.rigid, el.weight_kg / 2.0, el.normal),
    ]
    return model.nodes[nid]


def add_support_at(model, pos, kind, label):
    """Place a restraint at a point: snap to a node, else split the pipe."""
    pos = tuple(float(c) for c in pos)
    near = min(model.nodes, key=lambda n: math.dist(n.pos, pos))
    if math.dist(near.pos, pos) <= 2.0:
        node = near
    else:
        best = (None, 1e18, None)
        for el in model.elements:
            a = model.nodes[el.i].pos
            b = model.nodes[el.j].pos
            ab = [b[k] - a[k] for k in range(3)]
            L2 = sum(c * c for c in ab)
            if L2 <= 0:
                continue
            ap = [pos[k] - a[k] for k in range(3)]
            t = sum(ab[k] * ap[k] for k in range(3)) / L2
            if not (0.02 < t < 0.98):
                continue
            p = [a[k] + t * ab[k] for k in range(3)]
            d = math.dist(p, pos)
            if d < best[1]:
                best = (el, d, p)
        if best[0] is None or best[1] > 200.0:
            node = near
        else:
            node = _split_at(model, best[0], best[2])
    node.restraints.append((kind, label))
    return node


def _add_restraint(model, spec, kind, label):
    """Place one restraint, addressed by coordinate or by node name."""
    at = spec.get("at")
    if at and len(at) == 3:
        node = add_support_at(model, at, kind, label)
    else:
        name = spec.get("node")
        node = next((n for n in model.nodes if n.name == str(name)), None)
        if node is None:
            return None
        node.restraints.append((kind, label))

    # PCF writers repeat identical GUIDs at one coordinate
    seen = [k for k, _ in node.restraints]
    if seen.count(kind) > 1:
        node.restraints = [(k, l) for k, l in node.restraints if k != kind]
        node.restraints.append((kind, label))

    if kind == "Z":
        # the type decides (a U-bolt holds both ways, a shoe only pushes up);
        # an explicit one_sided only refines the generic SHOE a restraint
        # list round-trips to, e.g. a PCF rest that was two-way ("Y" in CAESAR)
        code = support_code(spec.get("type"))
        one_sided = spec.get("one_sided")
        if code != "SHOE" or one_sided is None:
            one_sided = code in ONE_SIDED
        mark_vertical(node, bool(one_sided))

    if kind == "SPRING":
        k = _number(spec.get("k"))
        cold = _number(spec.get("cold"))
        node.spring = ({"k": k, "cold": cold or 0.0}
                       if k is not None and k > 0 else None)
    if kind == "SWAY":
        k = _number(spec.get("k"))
        node.sway_k = k if k and k > 0 else SWAY_K_DEFAULT

    node.gap.pop(kind, None)
    gap = _number(spec.get("gap"))
    if gap and gap > 0 and kind in ("X", "Y", "Z"):
        node.gap[kind] = gap
    mu = _number(spec.get("mu"))
    if mu and mu > 0:          # a shaft and its guide share one mu
        node.mu = mu
    move = _vector(spec.get("disp"))
    if move:
        node.disp = move
    return node


def _pcf_bore(od):
    """PCF END-POINT bore (DN, mm) for an outside diameter."""
    nps = pt.nps_from_od(od)
    for dn, n in pt.DN_NPS.items():
        if abs(n - nps) < 1e-9:
            return dn
    return round(od)


def to_project(model, supports=None, conditions=None, source=""):
    """The edited model as JSON: exact, unlike a PCF export (bends keep SIF)."""
    return {
        "format": "pcf-stress/1",
        "source": source,
        "conditions": dict(conditions or {}),
        "supports": [dict(s) for s in (supports or [])],
        "nodes": [{"id": n.id, "pos": list(n.pos), "name": n.name,
                   "restraints": [list(r) for r in n.restraints],
                   "tags": list(n.tags), "spring": n.spring,
                   "gap": dict(n.gap), "mu": n.mu, "liftoff": n.liftoff,
                   "disp": n.disp, "sway_k": n.sway_k}
                  for n in model.nodes],
        "elements": [{"i": e.i, "j": e.j, "od": e.sec.od,
                      "wall": e.sec.wall, "kind": e.kind, "comp": e.comp,
                      "line": e.line,                       "sif": e.sif, "radius": e.radius,
                      "rigid": e.rigid, "weight_kg": e.weight_kg,
                      "normal": list(e.normal) if e.normal else None}
                     for e in model.elements],
    }


def from_project(data):
    """Inverse of to_project: (model, supports, conditions)."""
    model = Model()
    model.nodes = [Node(n["id"], tuple(n["pos"]), n["name"],
                        [tuple(r) for r in n.get("restraints", [])],
                        list(n.get("tags", [])), n.get("spring"),
                        dict(n.get("gap") or {}), n.get("mu") or 0.0,
                        n.get("liftoff"), n.get("disp"),
                        n.get("sway_k") or 0.0)
                   for n in data.get("nodes", [])]
    model.elements = [Element(e["i"], e["j"], Section(e["od"], e["wall"]),
                              e.get("kind", "pipe"), e.get("comp", "PIPE"),
                              e.get("line", "DEFAULT"),                               e.get("sif", 1.0),
                              e.get("radius", 0.0), e.get("rigid", False),
                              e.get("weight_kg", 0.0),
                              tuple(e["normal"]) if e.get("normal") else None)
                      for e in data.get("elements", [])]
    model.warnings = []
    return model, data.get("supports", []), data.get("conditions") or {}


def to_pcf(model, supports=None, project="EDITED"):
    """Write the model back as a PCF that rebuilds the same analysis model.

    Every element keeps what it is: an elbow pair becomes one ELBOW (its mid
    node as CENTRE-POINT, radius kept, so SIF, flexibility and the bend plane
    come back), the three legs of a tee one TEE, an olet an OLET, valves and
    flanges their own record with WEIGHT, reducers and expansion joints
    likewise; each carries its WALL-THICKNESS. Supports keep their type,
    gap, friction, spring rate and imposed movement. Line conditions are not
    PCF data: save them beside the file (<name>.conditions.json).
    """
    nodes = model.nodes
    out = ["ISOGEN-FILES ISOGEN.FLS", "UNITS-BORE MM", "UNITS-CO-ORDS MM",
           "UNITS-WEIGHT KGS", "UNITS-BOLT-DIA MM", "UNITS-BOLT-LENGTH MM"]

    def xyz(p):
        return f"{p[0]:.3f} {p[1]:.3f} {p[2]:.3f}"

    def ep(nid, od):
        return f"    END-POINT {xyz(nodes[nid].pos)} {_pcf_bore(od)}"

    incident = {}
    for idx, el in enumerate(model.elements):
        incident.setdefault(el.i, []).append(idx)
        incident.setdefault(el.j, []).append(idx)

    def other(idx, nid):
        el = model.elements[idx]
        return el.j if el.i == nid else el.i

    def away(nid, idx):
        a = nodes[nid].pos
        b = nodes[other(idx, nid)].pos
        d = [b[k] - a[k] for k in range(3)]
        n = math.sqrt(sum(c * c for c in d)) or 1.0
        return [c / n for c in d]

    def tail(el, rec):
        lines = [f"    WALL-THICKNESS {el.sec.wall:.3f}"]
        if el.weight_kg:
            lines.append(f"    WEIGHT {el.weight_kg:.3f}")
        return rec + lines

    done = set()
    records = {}                       # pipeline -> [lines]

    def emit(el, rec):
        records.setdefault(el.line, []).extend(tail(el, rec))

    for idx, el in enumerate(model.elements):
        if idx in done:
            continue
        if el.kind == "elbow":
            # the elbow's two chords meet at its mid node, which nothing else
            # touches; a lone chord (an elbow split by a support) is written
            # with its own mid point as CENTRE-POINT
            pair = None
            for mid in (el.j, el.i):
                legs = [k for k in incident.get(mid, []) if k != idx]
                if (len(legs) == 1 and legs[0] not in done
                        and model.elements[legs[0]].kind == "elbow"
                        and abs(model.elements[legs[0]].radius - el.radius)
                        < 1e-6):
                    pair = (mid, legs[0])
                    break
            if pair:
                mid, k = pair
                a, b = other(idx, mid), other(k, mid)
                done.update((idx, k))
            else:
                a, b, mid = el.i, el.j, None
                done.add(idx)
            # a lone chord: CENTRE-POINT on its far end rebuilds exactly one
            # element; its bend plane travels as BEND-NORMAL
            centre = nodes[mid].pos if mid is not None else nodes[b].pos
            rec = [el.comp if el.comp in ("ELBOW", "BEND") else "ELBOW",
                   ep(a, el.sec.od),
                   f"    CENTRE-POINT {xyz(centre)} {_pcf_bore(el.sec.od)}",
                   ep(b, el.sec.od),
                   f"    BEND-RADIUS {el.radius:.3f}"]
            if mid is None and el.normal:
                rec.append("    BEND-NORMAL " + " ".join(
                    f"{c:.6f}" for c in el.normal))
            emit(el, rec)
            continue
        if el.kind == "tee":
            # the three tee legs share their centre node
            for c in (el.i, el.j):
                legs = [k for k in incident.get(c, [])
                        if model.elements[k].kind == "tee" and k not in done]
                if len(legs) == 3:
                    break
            else:
                legs = None
            if legs:
                best = min(((i, j) for i in legs for j in legs if i < j),
                           key=lambda p: sum(x * y for x, y in
                                             zip(away(c, p[0]), away(c, p[1]))))
                branch = next(k for k in legs if k not in best)
                done.update(legs)
                bel = model.elements[branch]
                emit(el, ["TEE", ep(other(best[0], c), el.sec.od),
                          ep(other(best[1], c), el.sec.od),
                          f"    CENTRE-POINT {xyz(nodes[c].pos)} "
                          f"{_pcf_bore(el.sec.od)}",
                          f"    BRANCH1-POINT {xyz(nodes[other(branch, c)].pos)}"
                          f" {_pcf_bore(bel.sec.od)}"])
                continue
            # a tee leg that lost its partners (edited): plain pipe
        done.add(idx)
        if el.kind == "olet":
            emit(el, ["OLET",
                      f"    CENTRE-POINT {xyz(nodes[el.i].pos)} "
                      f"{_pcf_bore(el.sec.od)}",
                      f"    BRANCH1-POINT {xyz(nodes[el.j].pos)} "
                      f"{_pcf_bore(el.sec.od)}"])
            continue
        if el.kind == "expjt":
            emit(el, ["EXPANSION-JOINT", ep(el.i, el.sec.od),
                      ep(el.j, el.sec.od)])
            continue
        if el.comp.startswith("REDUCER"):
            # second bore: the pipe that continues beyond the reducer
            nxt = [model.elements[k] for k in incident.get(el.j, [])
                   if k != idx]
            od2 = nxt[0].sec.od if nxt else el.sec.od
            emit(el, [el.comp, ep(el.i, el.sec.od), ep(el.j, od2)])
            continue
        comp = (el.comp if el.rigid and el.comp in pcfmod.RIGID_TYPES
                and el.comp not in ("GASKET", "BOLT")
                else "VALVE" if el.rigid else "PIPE")
        emit(el, [comp, ep(el.i, el.sec.od), ep(el.j, el.sec.od)])

    for line, recs in records.items():
        out.append(f"PIPELINE-REFERENCE {line if line != 'DEFAULT' else project}")
        out += recs

    for spec in supports or []:
        pos = spec.get("at")
        if not pos:
            continue
        code = support_code(spec.get("type"))
        kind = support_kind(code)
        if kind == "Z" and spec.get("one_sided") is False and code in ONE_SIDED:
            code = "U-BOLT"                 # a two-way vertical restraint
        near = min(model.elements, key=lambda e: min(
            math.dist(nodes[e.i].pos, pos), math.dist(nodes[e.j].pos, pos)),
            default=None)
        bore = _pcf_bore(near.sec.od) if near else 0
        out += ["SUPPORT", f"    CO-ORDS {xyz(pos)} {bore}",
                f"    SKEY {code}",
                f"    NAME {spec.get('label') or code}"]
        if spec.get("gap"):
            out.append(f"    GAP {float(spec['gap']):.3f}")
        if spec.get("mu"):
            out.append(f"    MU {float(spec['mu']):.3f}")
        move = _vector(spec.get("disp"))
        if move:
            out.append("    DISPLACEMENT " + " ".join(f"{v:.3f}" for v in move))
        if kind == "SPRING":
            out.append(f"    SPRING-RATE {float(spec.get('k') or 0):.3f}")
            out.append(f"    COLD-LOAD {float(spec.get('cold') or 0):.3f}")
        if kind == "SWAY":
            out.append(f"    SPRING-RATE "
                       f"{float(spec.get('k') or SWAY_K_DEFAULT):.3f}")
    return "\n".join(out) + "\n"


def apply_supports(model, specs):
    """Replace every restraint with the editor's list.

    Each spec is {"type": ..., "at": [x, y, z]} mm in global coordinates, or
    {"node": "N3"}; a SPRING also takes {"k": N/mm, "cold": N}, and any
    restraint takes {"gap": free travel mm, "mu": friction coefficient}.
    The list is authoritative, so removing a support in the editor really
    removes it.
    """
    for node in model.nodes:
        node.restraints = []
        node.spring = None
        node.gap = {}
        node.mu = 0.0
        node.liftoff = None
        node.disp = None
        node.sway_k = 0.0
    for spec in specs or []:
        kind = support_kind(spec.get("type"))
        label = (spec.get("label") or str(spec.get("type") or "SUP")).upper()
        for part in kind_parts(kind):        # a 3-way restraint: X, Y and Z
            _add_restraint(model, spec, part, label)
    return model


def build(text, conditions, supports=None):
    """conditions: {pipeline: dict or LineConditions, 'default': ...}

    supports: optional editor override, see apply_supports().
    """
    conds = {}
    for key, value in (conditions or {}).items():
        conds[key.upper()] = (value if isinstance(value, LineConditions)
                              else LineConditions.from_dict(value))
    b = _Builder(conds)
    model = b.build(text)
    # case-insensitive pipeline lookup
    b.conditions = {k.upper(): v for k, v in conds.items()}
    if supports is not None:
        apply_supports(model, supports)
    return model
