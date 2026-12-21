"""Valve and companion-flange data for placing in-line valves.

A valve enters the stress model as rigid elements (10× pipe stiffness, as
CAESAR does) carrying its own weight: the weight loads the sustained case
and the supports, the stiffness changes how the line flexes.

Lengths (mm, raised face, flanged):
  * face to face: ASME B16.10 — Class 150 gate confirmed against the
    Milwaukee 1550CB2M sheet; the others are the B16.10 tabulated values.
  * weld-neck flange hub length (Y) and weight: ASME B16.5 typical.
Weights (kg, cast carbon steel WCB, bolted bonnet, handwheel operator):
  * Class 150 gate: Walworth 5202RF catalogue values.
  * everything else: typical catalogue figures, to be replaced by the
    vendor's data sheet (type a weight in the panel to override). A gear
    operator or actuator adds weight that is not in these figures.
"""

SIZES = (2.0, 2.5, 3.0, 4.0, 6.0, 8.0, 10.0, 12.0)

# code: (label, PCF component type)
TYPES = {
    "GATE": ("게이트 밸브", "VALVE-GATE"),
    "GLOBE": ("글로브 밸브", "VALVE-GLOBE"),
    "CHECK": ("스윙 체크 밸브", "VALVE-CHECK"),
    "BALL": ("볼 밸브", "VALVE-BALL"),
    "BUTTERFLY": ("버터플라이 (러그)", "VALVE"),
}

# face to face, mm — {(type, class): {nps: mm}}
FACE = {
    ("GATE", 150): dict(zip(SIZES, (178, 191, 203, 229, 267, 292, 330, 356))),
    ("GATE", 300): dict(zip(SIZES, (216, 241, 283, 305, 403, 419, 457, 502))),
    ("GLOBE", 150): dict(zip(SIZES, (203, 216, 241, 292, 406, 495, 622, 698))),
    ("GLOBE", 300): dict(zip(SIZES, (267, 292, 318, 356, 444, 559, 622, 711))),
    ("CHECK", 150): dict(zip(SIZES, (203, 216, 241, 292, 356, 495, 622, 698))),
    ("CHECK", 300): dict(zip(SIZES, (267, 292, 318, 356, 444, 533, 622, 711))),
    ("BALL", 150): dict(zip(SIZES, (178, 191, 203, 229, 394, 457, 533, 610))),
    ("BALL", 300): dict(zip(SIZES, (216, 241, 283, 305, 403, 502, 568, 648))),
    ("BUTTERFLY", 150): dict(zip(SIZES, (43, 46, 46, 52, 56, 60, 68, 78))),
    ("BUTTERFLY", 300): dict(zip(SIZES, (43, 46, 48, 54, 59, 73, 83, 92))),
}

# valve weight, kg
WEIGHT = {
    ("GATE", 150): dict(zip(SIZES, (19, 30, 32, 48, 77, 132, 199, 271))),
    ("GATE", 300): dict(zip(SIZES, (30, 40, 50, 80, 145, 225, 330, 470))),
    ("GLOBE", 150): dict(zip(SIZES, (24, 32, 40, 60, 110, 180, 290, 400))),
    ("GLOBE", 300): dict(zip(SIZES, (35, 48, 60, 95, 180, 300, 450, 620))),
    ("CHECK", 150): dict(zip(SIZES, (17, 23, 28, 42, 75, 125, 190, 270))),
    ("CHECK", 300): dict(zip(SIZES, (25, 33, 42, 65, 125, 200, 300, 420))),
    ("BALL", 150): dict(zip(SIZES, (15, 21, 27, 42, 90, 150, 240, 350))),
    ("BALL", 300): dict(zip(SIZES, (20, 28, 38, 62, 130, 220, 340, 500))),
    ("BUTTERFLY", 150): dict(zip(SIZES, (3, 4, 5, 7, 11, 17, 26, 38))),
    ("BUTTERFLY", 300): dict(zip(SIZES, (5, 6, 8, 11, 19, 31, 46, 68))),
}
SOURCE = {("GATE", 150): "Walworth 5202RF 카탈로그"}

# weld-neck flange (B16.5): hub length Y mm and weight kg, per flange
FLANGE_Y = {
    150: dict(zip(SIZES, (62, 62, 68, 75, 87, 100, 100, 113))),
    300: dict(zip(SIZES, (68, 75, 78, 84, 97, 110, 116, 129))),
}
FLANGE_KG = {
    150: dict(zip(SIZES, (2.9, 4.5, 5.4, 7.7, 11.8, 19.5, 26.8, 40.0))),
    300: dict(zip(SIZES, (4.1, 5.9, 7.7, 12.7, 21.8, 33.0, 47.0, 68.0))),
}
CLASSES = (150, 300)


def _nearest(table, nps):
    if nps in table:
        return table[nps], True
    key = min(table, key=lambda n: abs(n - nps))
    return table[key], False


def lookup(vtype, klass, nps):
    """{'face', 'weight', 'flange_y', 'flange_kg', 'exact', 'source'}"""
    klass = int(klass)
    face, ok1 = _nearest(FACE[(vtype, klass)], nps)
    weight, ok2 = _nearest(WEIGHT[(vtype, klass)], nps)
    fy, _ = _nearest(FLANGE_Y[klass], nps)
    fkg, _ = _nearest(FLANGE_KG[klass], nps)
    return {"face": float(face), "weight": float(weight),
            "flange_y": float(fy), "flange_kg": float(fkg),
            "exact": ok1 and ok2,
            "source": SOURCE.get((vtype, klass), "대표 카탈로그값 (벤더값으로 확인)")}
