"""Minimal ISOGEN PCF (Piping Component File) reader.

Keeps the ordered geometry points of every top-level record, because a bend
carries two END-POINTs in flow order. Unknown record types are reported.
"""

from dataclasses import dataclass, field

UNIT_KEYS = {"UNITS-BORE": "units_bore", "UNITS-CO-ORDS": "units_coords",
             "UNITS-COORDS": "units_coords", "UNITS-WEIGHT": "units_weight",
             "UNITS-BOLT-DIA": "units_bolt_dia",
             "UNITS-BOLT-LENGTH": "units_bolt_length"}

SKIP_TYPES = {"ISOGEN-FILES", "WELD", "TEXT", "MESSAGE-SQUARE",
              "ISO-SPLIT-POINT", "MATERIALS", "END-POSITION-OPEN",
              "END-CONNECTION-PIPELINE", "END-CONNECTION-EQUIPMENT"}

RIGID_TYPES = {"FLANGE", "VALVE", "VALVE-ANGLE", "VALVE-GATE", "VALVE-GLOBE",
               "VALVE-BALL", "VALVE-CHECK", "GASKET", "COUPLING", "UNION",
               "INSTRUMENT", "MISC-COMPONENT", "TRAP", "FILTER", "BOLT"}

BEND_TYPES = {"ELBOW", "BEND"}

TWO_POINT_TYPES = {"PIPE", "REDUCER-CONCENTRIC", "REDUCER-ECCENTRIC",
                   "EXPANSION-JOINT"} | (RIGID_TYPES - {"BOLT"})


@dataclass
class Component:
    type: str
    pipeline: str
    points: list = field(default_factory=list)   # [(KEY, (x, y, z, bore, end))]
    attrs: dict = field(default_factory=dict)
    line_no: int = 0

    def all(self, key):
        return [p for k, p in self.points if k == key]

    @property
    def ends(self):
        return self.all("END-POINT")

    @property
    def centre(self):
        pts = self.all("CENTRE-POINT")
        return pts[0] if pts else None

    @property
    def branch(self):
        pts = self.all("BRANCH1-POINT")
        return pts[0] if pts else None

    @property
    def coords(self):
        pts = self.all("CO-ORDS")
        return pts[0] if pts else None

    @property
    def skey(self):
        return self.attrs.get("SKEY", "")

    @property
    def item_code(self):
        return self.attrs.get("ITEM-CODE", "")

    def weight_kg(self):
        try:
            return float(self.attrs.get("WEIGHT", 0) or 0)
        except ValueError:
            return 0.0


@dataclass
class Pcf:
    units_bore: str = "MM"
    units_coords: str = "MM"
    units_weight: str = "KGS"
    units_bolt_dia: str = "MM"
    units_bolt_length: str = "MM"
    components: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def pipelines(self):
        seen, order = set(), []
        for c in self.components:
            if c.pipeline and c.pipeline not in seen:
                seen.add(c.pipeline)
                order.append(c.pipeline)
        return order


def _point(text):
    """x y z [bore] [end-type]; the bore is optional on CENTRE-POINT/CO-ORDS."""
    parts = text.split()
    if len(parts) < 3:
        raise ValueError("expected at least x y z")
    x, y, z = (float(parts[i]) for i in range(3))
    bore = None
    rest = []
    if len(parts) > 3:
        try:
            bore = float(parts[3])
            rest = parts[4:]
        except ValueError:
            rest = parts[3:]
    return (x, y, z, bore, " ".join(rest))


def parse(text: str) -> Pcf:
    pcf = Pcf()
    pipeline = ""
    current = None
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if not line[0].isspace():
            keyword = line.split(None, 1)[0].upper()
            rest = line[len(keyword):].strip()
            if keyword in UNIT_KEYS:
                setattr(pcf, UNIT_KEYS[keyword], rest.upper())
                current = None
            elif keyword == "PIPELINE-REFERENCE":
                pipeline = rest
                current = None
            elif keyword in SKIP_TYPES:
                current = None
            else:
                current = Component(keyword, pipeline, [], {}, line_no)
                pcf.components.append(current)
                continue
            continue

        if current is None:
            continue
        key, _, value = line.strip().partition(" ")
        key, value = key.upper(), value.strip()
        if key in ("END-POINT", "CENTRE-POINT", "BRANCH1-POINT",
                   "BRANCH2-POINT", "CO-ORDS", "PORT-POINT"):
            try:
                current.points.append((key, _point(value)))
            except (ValueError, IndexError):
                pcf.warnings.append(f"line {line_no}: unreadable {key} {value!r}")
        else:
            current.attrs[key] = value

    known = BEND_TYPES | TWO_POINT_TYPES | {"TEE", "OLET", "SUPPORT", "CAP",
                                            "PIPE-BEND", "BOLT"}
    for comp in pcf.components:
        if comp.type not in known:
            pcf.warnings.append(
                f"line {comp.line_no}: unsupported record {comp.type!r} "
                f"(geometry ignored)")
    return pcf
