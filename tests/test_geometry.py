"""Geometry tests in non-orthogonal cells and at numerical edge cases"""
import unittest

from hikari.dataframes import BaseFrame
import numpy as np
import pandas as pd

from picometer.atom import AtomSet
from picometer.shapes import degrees_between, Line, Plane


def make_atoms(cell: dict, fract: dict) -> AtomSet:
    """Build an `AtomSet` with plain-float coordinates in a given cell"""
    base = BaseFrame()
    base.edit_cell(**cell)
    table = pd.DataFrame.from_dict(fract, orient='index', columns=['x', 'y', 'z'])
    return AtomSet(base=base, table=table)


def metric_distance(cell: dict, f1, f2) -> float:
    """Reference distance from the metric tensor G, d^2 = df^T G df"""
    a, b, c = cell['a'], cell['b'], cell['c']
    al, be, ga = np.deg2rad([cell['al'], cell['be'], cell['ga']])
    g = np.array([[a * a, a * b * np.cos(ga), a * c * np.cos(be)],
                  [a * b * np.cos(ga), b * b, b * c * np.cos(al)],
                  [a * c * np.cos(be), b * c * np.cos(al), c * c]])
    df = np.array(f2) - np.array(f1)
    return float(np.sqrt(df @ g @ df))


TRICLINIC = dict(a=5.1, b=6.2, c=7.3, al=81.0, be=97.0, ga=112.0)
HEXAGONAL = dict(a=4.5, b=4.5, c=9.0, al=90.0, be=90.0, ga=120.0)


class TestNonOrthogonalCells(unittest.TestCase):
    f1, f2 = (0.11, 0.23, 0.37), (0.42, -0.15, 0.61)

    def check_distance(self, cell: dict) -> None:
        atoms = make_atoms(cell, {'A': self.f1, 'B': self.f2})
        result = atoms['A'].distance(atoms['B'])
        expected = metric_distance(cell, self.f1, self.f2)
        self.assertAlmostEqual(float(result), expected, places=10)

    def test_triclinic_distance(self) -> None:
        self.check_distance(TRICLINIC)

    def test_hexagonal_distance(self) -> None:
        self.check_distance(HEXAGONAL)

    def test_hexagonal_angle_is_120(self) -> None:
        # in hexagonal cell, vectors a and b form a 120 degree angle
        atoms = make_atoms(HEXAGONAL, {'A': (1, 0, 0), 'O': (0, 0, 0), 'B': (0, 1, 0)})
        angle = atoms['A'].angle(atoms['O'], atoms['B'])
        self.assertAlmostEqual(float(angle), 120.0, places=10)

    def check_u_equivalent(self, cell: dict) -> None:
        """Ueq must equal 1/3 trace of the Cartesian U, see Fischer &
        Tillmanns (1988), unlike the naive mean(U11, U22, U33) of U_cif"""
        atoms = make_atoms(cell, {'A': (0.1, 0.2, 0.3)})
        u_cart = np.array([[0.030, 0.004, -0.006],
                           [0.004, 0.020, 0.003],
                           [-0.006, 0.003, 0.025]])
        # invert eqs. 3a & 4b of 10.1107/S0021889802008580 to get U_cif
        a_inv = np.linalg.inv(atoms.base.A_d.T)
        n_inv = np.linalg.inv(np.diag([atoms.base.a_r, atoms.base.b_r, atoms.base.c_r]))
        u_cif = n_inv @ a_inv @ u_cart @ a_inv.T @ n_inv
        for (i, j), key in zip([(0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2)],
                               ['U11', 'U22', 'U33', 'U12', 'U13', 'U23']):
            atoms.table[key] = u_cif[i, j]
        expected = np.trace(u_cart) / 3
        self.assertAlmostEqual(float(atoms.u_equivalent[0]), expected, places=12)
        # sanity check: in a non-orthogonal cell the naive mean differs
        self.assertGreater(abs(np.mean(np.diag(u_cif)) - expected), 1e-5)

    def test_triclinic_u_equivalent(self) -> None:
        self.check_u_equivalent(TRICLINIC)

    def test_hexagonal_u_equivalent(self) -> None:
        self.check_u_equivalent(HEXAGONAL)


class TestDistancesToShapes(unittest.TestCase):
    def test_skew_lines(self) -> None:
        # d1 x d2 = (0, -1, 1) has length sqrt(2), so an unnormalised
        # common normal would give distance 2 instead of sqrt(2)
        line1 = Line(direction=np.array([1., 0., 0.]), origin=np.zeros(3))
        line2 = Line(direction=np.array([0., 1., 1.]), origin=np.array([0., 0., 2.]))
        self.assertAlmostEqual(line1.distance(line2), np.sqrt(2), places=12)

    def test_atom_to_line_is_not_squared(self) -> None:
        atoms = make_atoms(dict(a=10, b=10, c=10, al=90, be=90, ga=90),
                           {'A': (0.3, 0.0, 0.0)})
        line = Line(direction=np.array([0., 0., 1.]), origin=np.zeros(3))
        self.assertAlmostEqual(float(atoms.distance(line)), 3.0, places=12)

    def test_atom_on_line_is_zero(self) -> None:
        atoms = make_atoms(dict(a=10, b=10, c=10, al=90, be=90, ga=90),
                           {'A': (0.0, 0.0, 0.7)})
        line = Line(direction=np.array([0., 0., 1.]), origin=np.zeros(3))
        self.assertAlmostEqual(float(atoms.distance(line)), 0.0, places=12)

    def test_atom_to_plane(self) -> None:
        atoms = make_atoms(TRICLINIC, {'A': (0.0, 0.0, 0.5)})
        plane = Plane(direction=np.array([0., 0., 1.]), origin=np.zeros(3))
        z_cart = float(atoms.cart_xyz[2, 0])
        self.assertAlmostEqual(float(atoms.distance(plane)), abs(z_cart), places=12)


class TestAngleLimits(unittest.TestCase):
    def test_parallel_vectors_give_exact_zero(self) -> None:
        # here v.w / |v||w| rounds to 0.9999999999999998 or 1.0000000000000002
        v = np.array([0.1, 0.2, 0.3])
        for w in [3 * v, 7 * v, v / 3]:
            angle = degrees_between(v, w)
            self.assertFalse(np.isnan(angle))
            self.assertAlmostEqual(angle, 0.0, places=10)
            self.assertAlmostEqual(degrees_between(v, -w), 180.0, places=10)

    def test_small_angle_precision(self) -> None:
        # arccos loses ~half of the significant digits near 0 degrees
        eps = 1e-9
        v, w = np.array([1., 0., 0.]), np.array([1., eps, 0.])
        self.assertAlmostEqual(np.deg2rad(degrees_between(v, w)) / eps, 1.0, places=6)


class TestDihedrals(unittest.TestCase):
    cell = dict(a=10, b=10, c=10, al=90, be=90, ga=90)

    def dihedral(self, x3: float, y3: float) -> float:
        # A-B-C-D with B-C along y, A in the xy plane, D placed by (x3, y3)
        atoms = make_atoms(self.cell, {'A': (0.1, 0.0, 0.0), 'B': (0.0, 0.0, 0.0),
                                       'C': (0.0, 0.1, 0.0), 'D': (x3, 0.1, y3)})
        return float(atoms['A'].dihedral(atoms['B'], atoms['C'], atoms['D']))

    def test_cis_and_trans(self) -> None:
        self.assertAlmostEqual(self.dihedral(0.1, 0.0), 0.0, places=10)
        self.assertAlmostEqual(abs(self.dihedral(-0.1, 0.0)), 180.0, places=10)

    def test_sign_is_defined_near_0_and_180(self) -> None:
        tiny = 1e-9
        self.assertLess(self.dihedral(0.1, +tiny) * self.dihedral(0.1, -tiny), 0)
        near_180_a = self.dihedral(-0.1, +tiny)
        near_180_b = self.dihedral(-0.1, -tiny)
        self.assertAlmostEqual(abs(near_180_a), 180.0, places=5)
        self.assertAlmostEqual(abs(near_180_b), 180.0, places=5)
        self.assertLess(np.sign(near_180_a) * np.sign(near_180_b), 0)

    def test_plus_and_minus_90(self) -> None:
        d1, d2 = self.dihedral(0.0, 0.1), self.dihedral(0.0, -0.1)
        self.assertAlmostEqual(abs(d1), 90.0, places=10)
        self.assertAlmostEqual(d1, -d2, places=10)


if __name__ == '__main__':
    unittest.main()
