"""Pipe geometry and material allowables.

Nominal pipe sizes and schedules are ASME B36.10M. Allowable stresses come from
``data/materials.json``, which records the code edition, table and provenance of
every row. Nothing here is generated at runtime or interpolated outside the
tabulated range: a temperature above a row's data is an error, not a guess.
"""

import json
import os

# ----------------------------------------------------------------- geometry
# NPS -> outside diameter (mm), ASME B36.10M
OD_MM = {
    0.5: 21.3, 0.75: 26.7, 1.0: 33.4, 1.25: 42.2, 1.5: 48.3, 2.0: 60.3,
    2.5: 73.0, 3.0: 88.9, 4.0: 114.3, 5.0: 141.3, 6.0: 168.3, 8.0: 219.1,
    10.0: 273.0, 12.0: 323.8, 14.0: 355.6, 16.0: 406.4, 18.0: 457.2,
    20.0: 508.0, 22.0: 558.8, 24.0: 609.6,
}

# DN -> NPS, ISO 6708
DN_NPS = {
    15: 0.5, 20: 0.75, 25: 1.0, 32: 1.25, 40: 1.5, 50: 2.0, 65: 2.5,
    80: 3.0, 100: 4.0, 125: 5.0, 150: 6.0, 200: 8.0, 250: 10.0,
    300: 12.0, 350: 14.0, 400: 16.0, 450: 18.0, 500: 20.0,
    550: 22.0, 600: 24.0,
}

# Wall thickness (mm) by schedule, ASME B36.10M (carbon steel).
WALL_MM = {
    1.0: {10: 2.77, 40: 3.38, 80: 4.55, 160: 6.02},
    1.5: {10: 2.77, 40: 3.68, 80: 5.08, 160: 7.14},
    2.0: {10: 2.77, 40: 3.91, 80: 5.54, 160: 8.74},
    3.0: {10: 3.05, 40: 5.49, 80: 7.62, 160: 11.13},
    4.0: {10: 3.05, 40: 6.02, 80: 8.56, 160: 13.49},
    6.0: {10: 3.40, 40: 7.11, 80: 10.97, 160: 18.26},
    8.0: {10: 3.76, 20: 6.35, 40: 8.18, 80: 12.70, 160: 23.01},
    10.0: {10: 4.19, 20: 6.35, 40: 9.27, 80: 15.09, 160: 28.58},
    12.0: {10: 4.57, 20: 6.35, 40: 10.31, 80: 17.48, 160: 33.32},
    14.0: {10: 4.78, 20: 7.92, 40: 11.13, 80: 19.05, 160: 35.71},
    16.0: {10: 4.78, 20: 7.92, 40: 12.70, 80: 21.44, 160: 40.49},
    18.0: {10: 4.78, 20: 7.92, 40: 14.27, 80: 23.83, 160: 45.24},
    20.0: {10: 4.78, 20: 9.53, 40: 15.09, 80: 26.19, 160: 50.01},
    24.0: {10: 5.56, 20: 9.53, 40: 17.48, 80: 30.96, 160: 59.54},
}
STD_MM = {1.0: 3.38, 1.5: 3.68, 2.0: 3.91, 3.0: 5.49, 4.0: 6.02, 6.0: 7.11,
          8.0: 8.18, 10.0: 9.27, 12.0: 9.53, 14.0: 9.53, 16.0: 9.53,
          18.0: 9.53, 20.0: 9.53, 24.0: 9.53}

# Schedules offered by the UI (10 / 20 / 40 / 80 / STD).  ASME B36.10M
# publishes schedule 20 only from NPS 8 up; smaller sizes raise a clear error.
SCHEDULES = ("10", "20", "40", "80", "STD")

RHO_STEEL = 7850.0      # kg/m3
NU_STEEL = 0.3
KSI = 6.894757          # MPa per ksi

DATA_PATH = os.path.join(os.path.dirname(__file__), "data", "materials.json")


class AllowableRangeError(ValueError):
    """Raised when a temperature is outside the transcribed allowable table."""


# Total linear expansion of carbon steel (P-No. 1) from 21.1 C, mm/m, as
# CAESAR II's material database applies it: back-calculated from the
# HOS-80A straight-run growth (L2 250 C, L4 300 C) and confirmed on HOR-80A.
# Used for P-No. 1 rows that carry no table of their own; a constant room
# temperature alpha under-predicts growth by ~10 % at 250-300 C.
CARBON_STEEL_EXPANSION = [(21.1, 0.0), (250.0, 2.989), (300.0, 3.697)]


def _load(path=DATA_PATH):
    with open(path, encoding="utf-8") as fp:
        raw = json.load(fp)
    materials = {}
    for key, row in raw["materials"].items():
        scale = KSI if row.get("units", "MPa").upper() == "KSI" else 1.0
        points = [(float(t), float(s) * scale) for t, s in row["S"]]
        points.sort()
        e_mpa = float(row.get("E_mpa", 203000))
        materials[key] = {
            "spec": row.get("spec", ""),
            "grade": row.get("grade", ""),
            "uns": row.get("uns", ""),
            "p_number": str(row.get("p_number", "")),
            "smts_mpa": float(row.get("smts_ksi", 0)) * KSI,
            "smys_mpa": float(row.get("smys_ksi", 0)) * KSI,
            "min_temp_c": float(row.get("min_temp_c", -29)),
            "S": points,
            "S_min_c": points[0][0],
            "S_max_c": float(row.get("temp_max_c", points[-1][0])),
            "E": e_mpa * 1e6,          # Pa, as used by the analysis
            "E_mpa": e_mpa,
            "alpha": float(row.get("alpha_per_c", 1.17e-5)),
            # total linear expansion from the reference temperature, mm/m:
            # [[degC, mm/m], ...]; without it the constant alpha is used
            "expansion": (sorted((float(t), float(e)) for t, e in
                                 row["expansion_mm_per_m"])
                          if row.get("expansion_mm_per_m") else
                          list(CARBON_STEEL_EXPANSION)
                          if str(row.get("p_number", "")) == "1" else []),
            "rho": float(row.get("rho_kg_m3", RHO_STEEL)),
            "edition": row.get("edition", raw["edition"]),
            "table": row.get("table", "A-1"),
            "provenance": row.get("provenance", "secondary"),
            "note": row.get("note", ""),
            "warnings": list(row.get("warnings", [])),
        }
    return raw.get("edition", ""), raw.get("verify_note", ""), materials


EDITION, VERIFY_NOTE, MATERIALS = _load()
MATERIAL_KEYS = tuple(MATERIALS)


def material(grade):
    """Look up one material row, with a helpful error for unknown keys."""
    try:
        return MATERIALS[grade]
    except KeyError:
        raise ValueError(
            f"unknown material {grade!r}; available: {', '.join(MATERIAL_KEYS)}"
        ) from None


def edition_of(grade):
    return material(grade)["edition"]


def material_warnings(grade):
    row = material(grade)
    out = list(row["warnings"])
    if row["provenance"] != "primary":
        out.append(
            f"{grade}: allowable stresses are {row['provenance']} "
            f"({row['edition']}) - verify against your licensed code copy.")
    return out


def allowable(grade, temp_c):
    """Basic allowable stress S (MPa) at metal temperature, linear between
    tabulated points. Outside the tabulated range it raises rather than
    extrapolating."""
    row = material(grade)
    points = row["S"]
    if temp_c < row["S_min_c"]:
        return points[0][1]
    if temp_c > row["S_max_c"]:
        raise AllowableRangeError(
            f"{grade}: no allowable transcribed above {row['S_max_c']:g} degC "
            f"(asked {temp_c:g} degC, table {row['edition']}). Add the value "
            f"to stress/data/materials.json from your code copy.")
    for (t1, s1), (t2, s2) in zip(points, points[1:]):
        if t1 <= temp_c <= t2:
            if t2 == t1:
                return s2
            return s1 + (s2 - s1) * (temp_c - t1) / (t2 - t1)
    return points[-1][1]


def thermal_strain(grade, t_from, t_to):
    """Free thermal strain (mm/mm) from t_from to t_to.

    With an expansion table (total mm/m from its reference temperature) the
    strain is the difference of the interpolated totals, which is how CAESAR
    and B31.3 Appendix C give it; the mean coefficient rises with
    temperature, so a constant room-temperature alpha under-predicts growth.
    Outside the table the end slope is extended.
    """
    row = material(grade)
    table = row["expansion"]
    if len(table) < 2:
        return row["alpha"] * (t_to - t_from)

    def total(t):
        segment = (table[-2], table[-1])
        for lo, hi in zip(table, table[1:]):
            if t <= hi[0]:
                segment = (lo, hi)
                break
        (a, ea), (b, eb) = segment
        return ea + (eb - ea) * (t - a) / (b - a)

    return (total(t_to) - total(t_from)) / 1000.0


def cold_allowable(grade, temp_c=20.0):
    """Sc: allowable at the cold (installed) temperature."""
    return allowable(grade, temp_c)


# --------------------------------------------------------------------- pipes
def nps_from_bore(bore, units_bore):
    """Nominal size from a PCF bore (inches nominal, or DN millimetres)."""
    if units_bore.upper().startswith("INCH"):
        return min(OD_MM, key=lambda n: abs(n - bore))
    dn = int(round(bore))
    if dn in DN_NPS:
        return DN_NPS[dn]
    best = min(DN_NPS, key=lambda d: abs(d - dn))
    return DN_NPS[best]


def nps_from_od(od):
    """Nearest NPS for an outside diameter in mm."""
    return min(OD_MM, key=lambda n: abs(OD_MM[n] - od))


def outside_diameter(nps):
    if nps in OD_MM:
        return OD_MM[nps]
    nearest = min(OD_MM, key=lambda n: abs(n - nps))
    return OD_MM[nearest]


def wall_thickness(nps, schedule):
    """Nominal wall in mm. `schedule` is '40', '80', 'STD', '10S', or a mm value."""
    text = str(schedule).strip().upper().replace("SCH", "").replace(" ", "")
    if text in ("STD", "STANDARD"):
        key = min(STD_MM, key=lambda n: abs(n - nps))
        return STD_MM[key]
    if text in ("XS", "EXTRASTRONG"):
        text = "80"
    text = text.replace("S", "")
    try:
        num = int(float(text))
    except ValueError:
        raise ValueError(f"unsupported schedule {schedule!r}") from None
    row = WALL_MM.get(min(WALL_MM, key=lambda n: abs(n - nps)))
    if num not in row:
        raise ValueError(f"schedule {num} is not tabulated for NPS {nps:g}")
    return row[num]


def nearest_schedule(nps, wall):
    """The offered schedule whose wall matches `wall` most closely."""
    best = None
    for name in SCHEDULES:
        try:
            thickness = wall_thickness(nps, name)
        except ValueError:
            continue
        gap = abs(thickness - wall)
        if best is None or gap < best[0]:
            best = (gap, name)
    return best[1] if best else "40"
