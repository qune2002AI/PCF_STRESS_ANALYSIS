"""3D frame (beam) element for the pipe stress engine.

Units: millimetres, newtons, megapascals.
"""

import math


# Expansion joint (bellows): axial and bending stiffness as a fraction of the
# pipe it replaces.  A real bellows rate comes from the vendor; this keeps the
# matrix well conditioned while letting the joint absorb the leg's growth.
EXPJT_SOFT = (1e-4, 1e-2)
RIGID_FACTOR = 10.0      # valve / flange stiffness relative to its pipe


def sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]]


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def unit(a):
    n = math.sqrt(dot(a, a))
    if n == 0:
        raise ValueError("zero-length vector")
    return [a[0] / n, a[1] / n, a[2] / n]


class Section:
    """Circular hollow section from outside diameter and nominal wall."""

    __slots__ = ("od", "wall", "di", "A", "I", "J", "Z", "rm", "area_fluid",
                 "area_ins")

    def __init__(self, od, wall):
        di = od - 2.0 * wall
        if di <= 0:
            raise ValueError(f"wall {wall} leaves no bore in OD {od}")
        self.od = od
        self.wall = wall
        self.di = di
        self.A = math.pi / 4.0 * (od ** 2 - di ** 2)          # mm2
        self.I = math.pi / 64.0 * (od ** 4 - di ** 4)         # mm4
        self.J = 2.0 * self.I
        self.Z = self.I / (od / 2.0)                          # mm3
        self.rm = (od - wall) / 2.0                           # mean radius
        self.area_fluid = math.pi / 4.0 * di ** 2
        self.area_ins = 0.0

    def with_insulation(self, thickness):
        if thickness <= 0:
            return 0.0
        return math.pi / 4.0 * ((self.od + 2.0 * thickness) ** 2 - self.od ** 2)


class Beam:
    """Two-noded 3D beam element (12 dof) in global coordinates."""

    __slots__ = ("kind", "pi", "pj", "sec", "E", "G", "radius", "L", "R", "kl",
                 "kg", "T")

    def __init__(self, kind, pi, pj, sec, E, G, radius=0.0):
        self.kind = kind
        self.pi = pi
        self.pj = pj
        self.sec = sec
        self.E = E
        self.G = G
        self.radius = radius or 0.0
        d = sub(pj, pi)
        self.L = math.sqrt(dot(d, d))
        if self.L <= 0.0:
            raise ValueError("zero-length element")
        ex = unit(d)
        ref = (0.0, 0.0, 1.0) if abs(ex[2]) < 0.99 else (0.0, 1.0, 0.0)
        ey = unit(cross(ref, ex))
        ez = cross(ex, ey)
        self.R = [ex, ey, ez]
        self.kl = self._local_stiffness()
        self.T = self._transform()
        self.kg = self._congruent(self.T, self.kl)

    # ---------------------------------------------------------------- matrices
    def _local_stiffness(self):
        A, I, J, L = self.sec.A, self.sec.I, self.sec.J, self.L
        E, G = self.E, self.G
        # a rigid item (valve, flange) is stiffer than the pipe: CAESAR models
        # it with ten times the pipe stiffness
        soft = (EXPJT_SOFT if self.kind == "expjt" else
                (RIGID_FACTOR, RIGID_FACTOR) if self.kind == "rigid"
                else (1.0, 1.0))
        ea = E * A / L * soft[0]
        gj = G * J / L * (RIGID_FACTOR if self.kind == "rigid" else 1.0)
        eiz = E * I * soft[1]
        eiy = E * I * soft[1]
        # Bend flexibility: CAESAR-style elbow flexibility factor k = 1.65/h,
        # h = t*R/r^2, reduces bending stiffness (axial/torsion unchanged).
        if self.kind == "elbow" and getattr(self, "radius", 0.0) > 0:
            h = self.sec.wall * self.radius / self.sec.rm ** 2
            h = max(h, 1e-6)
            k = 1.65 / h
            if k > 1.0:
                eiz /= k
                eiy /= k
        k = [[0.0] * 12 for _ in range(12)]

        def put(i, j, v):
            k[i][j] = v
            k[j][i] = v

        put(0, 0, ea)
        put(0, 6, -ea)
        put(6, 6, ea)

        put(3, 3, gj)
        put(3, 9, -gj)
        put(9, 9, gj)

        # bending in the local x-y plane (about z)
        put(1, 1, 12 * eiz / L ** 3)
        put(1, 5, 6 * eiz / L ** 2)
        put(1, 7, -12 * eiz / L ** 3)
        put(1, 11, 6 * eiz / L ** 2)
        put(5, 5, 4 * eiz / L)
        put(5, 7, -6 * eiz / L ** 2)
        put(5, 11, 2 * eiz / L)
        put(7, 7, 12 * eiz / L ** 3)
        put(7, 11, -6 * eiz / L ** 2)
        put(11, 11, 4 * eiz / L)

        # bending in the local x-z plane (about y)
        put(2, 2, 12 * eiy / L ** 3)
        put(2, 4, -6 * eiy / L ** 2)
        put(2, 8, -12 * eiy / L ** 3)
        put(2, 10, -6 * eiy / L ** 2)
        put(4, 4, 4 * eiy / L)
        put(4, 8, 6 * eiy / L ** 2)
        put(4, 10, 2 * eiy / L)
        put(8, 8, 12 * eiy / L ** 3)
        put(8, 10, 6 * eiy / L ** 2)
        put(10, 10, 4 * eiy / L)
        return k

    def _transform(self):
        T = [[0.0] * 12 for _ in range(12)]
        for blk in range(4):
            for r in range(3):
                for c in range(3):
                    T[blk * 3 + r][blk * 3 + c] = self.R[r][c]
        return T

    @staticmethod
    def _congruent(T, k):
        # kg = T^T k T
        n = 12
        tmp = [[sum(T[p][i] * k[p][q] for p in range(n)) for q in range(n)]
               for i in range(n)]
        return [[sum(tmp[i][q] * T[q][j] for q in range(n)) for j in range(n)]
                for i in range(n)]

    # ------------------------------------------------------------ load vectors
    def thermal_local(self, alpha, dT):
        """Equivalent nodal loads (local) for a uniform temperature change."""
        force = self.E * self.sec.A * alpha * dT
        if self.kind == "expjt":
            force *= EXPJT_SOFT[0]
        f = [0.0] * 12
        f[0] = -force
        f[6] = force
        return f

    def uniform_load_local(self, q):
        """Consistent nodal loads for a uniform load q = (qx, qy, qz) local."""
        L = self.L
        qx, qy, qz = q
        f = [0.0] * 12
        f[0] = f[6] = qx * L / 2.0
        f[1] = f[7] = qy * L / 2.0
        f[5] = qy * L ** 2 / 12.0
        f[11] = -qy * L ** 2 / 12.0
        f[2] = f[8] = qz * L / 2.0
        f[4] = -qz * L ** 2 / 12.0
        f[10] = qz * L ** 2 / 12.0
        return f

    def to_global(self, local):
        """Transform a 12-vector from local to global coordinates."""
        T = self.T
        return [sum(T[k][i] * local[k] for k in range(12)) for i in range(12)]

    def end_forces(self, u_global, f_eq_local=None):
        """Element end forces in local coordinates: k*u - f_eq."""
        T = self.T
        u_local = [sum(T[i][k] * u_global[k] for k in range(12))
                   for i in range(12)]
        f = [sum(self.kl[i][j] * u_local[j] for j in range(12))
             for i in range(12)]
        if f_eq_local:
            for i in range(12):
                f[i] -= f_eq_local[i]
        return f

    def stress_resultants(self, f_local):
        """Axial force, bending moments at both ends and torsion."""
        n = 0.5 * (f_local[6] - f_local[0])          # tension positive
        mi = math.hypot(f_local[4], f_local[5])
        mj = math.hypot(f_local[10], f_local[11])
        mt = max(abs(f_local[3]), abs(f_local[9]))
        return n, mi, mj, mt
