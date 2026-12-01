"""
Test first-order uncertainties of least-squares lines and planes against
Monte Carlo propagation (JCGM 101:2008) of correlated atom coordinates.

The model is the cyclopentadienyl ring of `ferrocene1.cif`. Since no real
covariance matrix is available for it, a synthetic one is built for testing:
the standard uncertainties (variances) of fractional coordinates come from
the CIF, but the correlations between them are random (with a fixed seed,
so the tests are reproducible). Atom coordinates are then turned into
correlated UFloats with `uncertainties.correlated_values`. The values of
these correlations are physically meaningless; they are there to check
that correlations are propagated correctly, which plain CIF su can't do.

The linearised su of fitted directions, normals, and some derived quantities
is compared against the spread of N_SAMPLES Monte Carlo draws from the same
multivariate normal distribution, each refitted with plain numpy SVD.
"""
import importlib.resources
import unittest

import numpy as np
import uncertainties as uc
import uncertainties.unumpy as unp

from picometer.atom import AtomSet
from picometer.instructions import Routine
from picometer.loader import StructuralDataLoader
from picometer.process import process
from picometer.shapes import degrees_between, Line, Plane
from picometer.utility import set_values


N_SAMPLES = 5000
RTOL = 0.05  # Monte Carlo su of N_SAMPLES samples is good to ~1-2 %
RING = ['C(11)', 'C(12)', 'C(13)', 'C(14)', 'C(15)']


def load_correlated_ring(seed: int = 42) -> tuple[AtomSet, np.ndarray, np.ndarray]:
    """Return ferrocene1 with the cp ring's fractional coordinates made
    correlated UFloats, plus their nominal values and covariance matrix.
    Variances come from the CIF; correlations are random but fixed."""
    with importlib.resources.path('tests', 'ferrocene1.cif') as cif_path:
        loader = StructuralDataLoader()
        loader.load_cif(cif_path)
    base = loader.get_base()
    table = loader.get_atoms_uncorrelated()
    ring = table.loc[RING, ['x', 'y', 'z']].to_numpy()
    nominal = unp.nominal_values(ring).ravel()
    su = unp.std_devs(ring).ravel()
    rng = np.random.default_rng(seed)
    a = rng.normal(size=(len(su), len(su)))
    corr = a @ a.T
    corr = corr / np.sqrt(np.outer(np.diag(corr), np.diag(corr)))
    corr = 0.5 * corr + 0.5 * np.eye(len(su))  # keep it positive definite
    cov = corr * np.outer(su, su)
    correlated = np.array(uc.correlated_values(nominal, cov)).reshape(-1, 3)
    set_values(table, RING, ['x', 'y', 'z'], correlated)
    return AtomSet(base=base, table=table), nominal, cov


def sample_ring_cartesian(atoms: AtomSet, nominal: np.ndarray, cov: np.ndarray,
                          seed: int = 7) -> np.ndarray:
    """N_SAMPLES x n_atoms x 3 Monte Carlo draws of Cartesian ring coords"""
    rng = np.random.default_rng(seed)
    fract = rng.multivariate_normal(nominal, cov, size=N_SAMPLES)
    fract = fract.reshape(N_SAMPLES, -1, 3)
    return fract @ atoms.base.A_d  # row vectors: (A_d.T @ f.T).T == f @ A_d


def aligned(versor: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """Flip `versor` to the hemisphere of `reference`, as MC samples
    of a direction are only defined up to its sign"""
    return versor if np.dot(versor, reference) >= 0 else -versor


class TestPlaneUncertaintyMonteCarlo(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.atoms, nominal, cov = load_correlated_ring()
        cls.ring = cls.atoms['C.+']
        cls.plane = cls.ring.plane
        cls.n0 = unp.nominal_values(cls.plane.direction)
        normals, distances = [], []
        for xyz in sample_ring_cartesian(cls.atoms, nominal, cov):
            deltas = xyz - xyz.mean(axis=0)
            normal = aligned(np.linalg.svd(deltas.T)[0][:, -1], cls.n0)
            normals.append(normal)
            distances.append(np.dot(deltas[0], normal))  # C(11) to own plane
        cls.mc_normals = np.array(normals)
        cls.mc_distances = np.array(distances)

    def test_normal_is_uncertain(self) -> None:
        self.assertTrue(all(isinstance(c, uc.UFloat) for c in self.plane.direction))

    def test_normal_covariance(self) -> None:
        linear = np.array(uc.covariance_matrix(list(self.plane.direction)))
        mc = np.cov(self.mc_normals.T)
        np.testing.assert_allclose(linear, mc, rtol=0,
                                   atol=RTOL * np.max(np.diag(mc)))
        np.testing.assert_allclose(np.sqrt(np.diag(linear)), np.sqrt(np.diag(mc)),
                                   rtol=RTOL, atol=1e-6)

    def test_distance_of_member_atom_to_own_plane(self) -> None:
        # signed distance: abs() would fold the distribution around 0
        c11 = self.ring['C(11)'].cart_xyz.T[0]
        distance = np.dot(c11 - self.plane.origin, self.plane.direction)
        self.assertAlmostEqual(distance.nominal_value, np.mean(self.mc_distances),
                               delta=0.1 * distance.std_dev)
        self.assertAlmostEqual(distance.std_dev, np.std(self.mc_distances),
                               delta=RTOL * distance.std_dev)


class TestLineUncertaintyMonteCarlo(unittest.TestCase):
    """Ferrocene axis through cp_A centroid, Fe at the inversion centre,
    and cp_B centroid, which is fully anti-correlated with cp_A one"""
    @classmethod
    def setUpClass(cls) -> None:
        cls.atoms, nominal, cov = load_correlated_ring()
        ring = cls.atoms['C.+']
        fe = cls.atoms['Fe'].cart_xyz.T[0]
        cls.centroid = ring.centroid
        cls.line = Line.from_points(np.vstack([cls.centroid, fe, -cls.centroid]))
        cls.plane = ring.plane
        cls.u0 = unp.nominal_values(cls.line.direction)
        n0 = unp.nominal_values(cls.plane.direction)
        directions, angles = [], []
        for xyz in sample_ring_cartesian(cls.atoms, nominal, cov):
            c = xyz.mean(axis=0)
            points = np.vstack([c, np.zeros(3), -c])
            u = aligned(np.linalg.svd(points - points.mean(axis=0))[2][0], cls.u0)
            n = aligned(np.linalg.svd((xyz - c).T)[0][:, -1], n0)
            directions.append(u)
            angles.append(degrees_between(u, n))
        cls.mc_directions = np.array(directions)
        cls.mc_angles = np.array(angles)

    def test_direction_is_uncertain(self) -> None:
        self.assertTrue(all(isinstance(c, uc.UFloat) for c in self.line.direction))

    def test_direction_covariance(self) -> None:
        linear = np.array(uc.covariance_matrix(list(self.line.direction)))
        mc = np.cov(self.mc_directions.T)
        np.testing.assert_allclose(linear, mc, rtol=0,
                                   atol=RTOL * np.max(np.diag(mc)))
        np.testing.assert_allclose(np.sqrt(np.diag(linear)), np.sqrt(np.diag(mc)),
                                   rtol=RTOL, atol=1e-6)

    def test_angle_between_axis_and_correlated_plane(self) -> None:
        # both the axis and the plane are defined by the same ring atoms
        angle = degrees_between(self.line.direction, self.plane.direction)
        self.assertAlmostEqual(angle.nominal_value, np.mean(self.mc_angles),
                               delta=0.1 * angle.std_dev)
        self.assertAlmostEqual(angle.std_dev, np.std(self.mc_angles),
                               delta=RTOL * angle.std_dev)


class TestFitsWithoutUncertainty(unittest.TestCase):
    """Plain-float input must give plain floats and the same geometry"""
    points = np.array([[0.1, 0.2, 0.0], [1.3, 0.1, 0.05],
                       [1.1, 1.2, -0.04], [-0.2, 0.9, 0.02]])

    def test_plane_matches_plain_svd(self) -> None:
        plane = Plane.from_points(self.points)
        deltas = self.points - self.points.mean(axis=0)
        expected = Plane(direction=np.linalg.svd(deltas.T)[0][:, -1])
        self.assertEqual(plane.direction.dtype, float)
        np.testing.assert_array_equal(plane.direction, expected.direction)

    def test_line_matches_plain_svd(self) -> None:
        line = Line.from_points(self.points)
        deltas = self.points - self.points.mean(axis=0)
        expected = Line(direction=np.linalg.svd(deltas)[2][0])
        self.assertEqual(line.direction.dtype, float)
        np.testing.assert_array_equal(line.direction, expected.direction)


class TestAngleBetweenParallelShapes(unittest.TestCase):
    def test_parallel_uncertain_versors_have_finite_su(self) -> None:
        n1 = np.array([uc.ufloat(0, .002), uc.ufloat(0, .002), 1.0])
        n2 = np.array([uc.ufloat(0, .002), uc.ufloat(0, .002), 1.0])
        for normalize in (False, True):
            angle = degrees_between(n1, n2, normalize=normalize)
            self.assertEqual(angle.nominal_value, 0.0)
            self.assertAlmostEqual(angle.std_dev, np.rad2deg(.002 * np.sqrt(2)))
        angle = degrees_between(n1, -n2)
        self.assertEqual(angle.nominal_value, 180.0)
        self.assertEqual(degrees_between(n1, -n2, normalize=True).nominal_value, 0.0)

    def test_plane_is_parallel_to_itself_with_zero_su(self) -> None:
        n = np.array([uc.ufloat(0, .002), uc.ufloat(0, .002), 1.0])
        self.assertEqual(degrees_between(n, n), 0.0)


if __name__ == '__main__':
    unittest.main()
