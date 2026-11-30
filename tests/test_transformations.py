import importlib.resources
import unittest

import numpy as np

from hikari.symmetry import Operation
from picometer.atom import AtomSet
from uncertainties import unumpy as unp


class TestTransformations(unittest.TestCase):
    rot3_at_cobalt = Operation.from_code('1-y,1+x-y,z')
    rot6_at_origin = Operation.from_code('x-y,x,z')
    rot3_at_cobalt_code = '1-y,1+x-y,z'
    rot6_at_origin_code = 'x-y,x,z'

    @classmethod
    def setUpClass(cls) -> None:
        with importlib.resources.path('tests', 'cobalt.cif') as cif_path:
            cls.atoms = AtomSet.from_paths(str(cif_path), cov_path=None)

    def test_transform_coordinates(self) -> None:
        # AtomSet.transform expects a symmetry code string, not an Operation;
        # unp.nominal_values works for both float and UFloat coordinates
        t = self.atoms.table
        t3 = self.atoms.transform(self.rot3_at_cobalt_code).table
        t6 = self.atoms.transform(self.rot6_at_origin_code).table
        self.assertAlmostEqual(unp.nominal_values(t.at['Co1', 'x']), unp.nominal_values(t3.at['Co1', 'x']), places=3)
        self.assertAlmostEqual(unp.nominal_values(t.at['Co1', 'y']), unp.nominal_values(t3.at['Co1', 'y']), places=3)
        self.assertAlmostEqual(unp.nominal_values(t.at['Co1', 'z']), unp.nominal_values(t3.at['Co1', 'z']), places=3)
        self.assertNotAlmostEqual(unp.nominal_values(t.at['Co1', 'x']), unp.nominal_values(t6.at['Co1', 'x']), places=3)
        self.assertNotAlmostEqual(unp.nominal_values(t.at['Co1', 'y']), unp.nominal_values(t6.at['Co1', 'y']), places=3)
        self.assertAlmostEqual(unp.nominal_values(t.at['Co1', 'z']), unp.nominal_values(t6.at['Co1', 'z']), places=3)

    def test_transform_u_matrix(self) -> None:
        t = self.atoms.table
        t3 = self.atoms.transform(self.rot3_at_cobalt_code).table
        t6 = self.atoms.transform(self.rot6_at_origin_code).table
        us = ['U11', 'U22', 'U33', 'U12', 'U13', 'U23']
        np.testing.assert_allclose(
            unp.nominal_values(t.loc['Co1', us]),
            unp.nominal_values(t3.loc['Co1', us]),
            rtol=0.01)
        np.testing.assert_allclose(
            unp.nominal_values(t.loc['Co1', us]),
            unp.nominal_values(t6.loc['Co1', us]),
            rtol=0.01)
        with np.testing.assert_raises(AssertionError):
            np.testing.assert_allclose(
                unp.nominal_values(t.loc['O1', us]),
                unp.nominal_values(t3.loc['O1', us]),
                rtol=0.1)
        np.testing.assert_equal(
            unp.nominal_values(t.loc['O1', us]),
            np.array([.067,.066,.018,.031,-.007,-.008]))


if __name__ == '__main__':
    unittest.main()
