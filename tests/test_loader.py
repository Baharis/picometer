import importlib.resources
from pathlib import Path
import tempfile
import unittest

from hikari.dataframes import BaseFrame
import numpy as np
import uncertainties as uc

from picometer.atom import AtomSet
from picometer.instructions import Routine
from picometer.loader import (CovarianceFormatError, StructuralDataLoader,
                              matrix_triu2symm, read_olex2_covariance,
                              read_shelxl_covariance)
from picometer.process import process
from picometer.settings import Settings
from picometer.utility import norm


def write_olex2_vcov(path: Path, labels: list[str], matrix: np.ndarray) -> None:
    """Write `matrix` with `labels` in the Olex2 "VCOV" .npy format."""
    with open(path, 'wb') as vcov_file:
        vcov_file.write(b'VCOV\n' + ' '.join(labels).encode('UTF-8') + b'\n')
        np.save(vcov_file, matrix[np.triu_indices(len(labels))])


def get_test_path(file_name: str) -> str:
    """Absolute path to a file in the `tests` directory."""
    with importlib.resources.path('tests', file_name) as path:
        return str(path)


def bond_su_mismatches(cif_path: str, cov_path: str) -> tuple[int, list[str]]:
    """Compare su of all bonds listed with su and without symmetry in the CIF
    with these computed by picometer from CIF and covariance. Return the
    number of bonds compared and descriptions of these whose su differs
    by more than half a unit in the last digit given in the CIF."""
    atoms = AtomSet.from_paths(cif_path, cov_path)
    loader = StructuralDataLoader()
    loader.load_cif(cif_path)
    cif = loader.cif
    bonds = zip(cif['_geom_bond_atom_site_label_1'], cif['_geom_bond_atom_site_label_2'],
                cif['_geom_bond_distance'], cif['_geom_bond_site_symmetry_2'])
    checked, mismatches = 0, []
    for label1, label2, distance, symmetry in bonds:
        if '(' not in distance or symmetry != '.':
            continue
        xyz1, xyz2 = atoms[label1].cart_xyz[:, 0], atoms[label2].cart_xyz[:, 0]
        su = norm(xyz2 - xyz1).std_dev
        last_digit = 10 ** -len(distance.split('(')[0].split('.')[1])
        if abs(su - uc.ufloat_fromstr(distance).std_dev) > last_digit / 2:
            mismatches.append(f'{label1}-{label2} {distance}: su {su:.5f}')
        checked += 1
    return checked, mismatches


class TestMatrixTriu2Symm(unittest.TestCase):
    def test_vector_to_symmetric_matrix(self) -> None:
        expected = np.array([[1., 2., 3.], [2., 4., 5.], [3., 5., 6.]])
        np.testing.assert_array_equal(matrix_triu2symm(np.arange(1., 7.)), expected)
        np.testing.assert_array_equal(matrix_triu2symm(np.arange(1., 7.), n=3), expected)

    def test_inconsistent_length_raises(self) -> None:
        with self.assertRaises(ValueError):
            matrix_triu2symm(np.arange(5.))
        with self.assertRaises(ValueError):
            matrix_triu2symm(np.arange(6.), n=4)


class TestReadOlex2Covariance(unittest.TestCase):
    """NoSpherA2 (olex2.refine) sucrose refinement: x, y, z and either Uij or
    Uiso of 23 non-H and 22 H atoms, 240 parameters in total. The reference
    `sucrose_olex2.covariance.csv` is the same matrix as plain text, in U*."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cif_path = get_test_path('sucrose_olex2.cif')
        cls.npy_path = get_test_path('sucrose_olex2.npy')
        csv_path = get_test_path('sucrose_olex2.covariance.csv')
        cls.expected = np.loadtxt(csv_path, delimiter=',')
        with open(csv_path, 'r') as csv_file:
            cls.expected_labels = csv_file.readline().lstrip('# ').strip().split(',')

    def test_matrix_matches_csv(self) -> None:
        """A unit cubic cell has a* = b* = c* = 1, so it leaves U* as is."""
        unit_cell = BaseFrame()
        unit_cell.edit_cell(a=1., b=1., c=1., al=90., be=90., ga=90.)
        cov = read_olex2_covariance(Path(self.npy_path), unit_cell)
        self.assertEqual(cov.shape, (240, 240))
        np.testing.assert_array_equal(cov.to_numpy(), self.expected)

    def test_labels_are_mapped(self) -> None:
        cov = read_olex2_covariance(Path(self.npy_path), BaseFrame())
        self.assertEqual(cov.index[0], ('O001', 'x'))
        self.assertEqual(cov.index[3], ('O001', 'U11'))
        self.assertEqual(cov.index[12], ('O002', 'Uiso'))
        expected = [tuple(label.split('.')) for label in self.expected_labels]
        self.assertEqual([(a, p.lower()) for a, p in cov.index], expected)
        self.assertTrue(cov.index.equals(cov.columns))

    def test_su_consistent_with_cif(self) -> None:
        """Converted from U*, every su agrees with the CIF (no warning),
        and every bond su written to the CIF is reproduced, which fails if
        correlations are ignored. Unconverted Uij su would be ~60x off."""
        with self.assertNoLogs('picometer.loader', 'WARNING'):
            checked, mismatches = bond_su_mismatches(self.cif_path, self.npy_path)
        self.assertEqual(checked, 24)
        self.assertEqual(mismatches, [])

    def test_hydrogen_atoms_are_correlated(self) -> None:
        atoms = AtomSet.from_paths(self.cif_path, self.npy_path).table
        h_x, o_x = atoms.at['H004', 'x'], atoms.at['O004', 'x']
        self.assertIsInstance(h_x, uc.UFloat)
        self.assertNotAlmostEqual(uc.correlation_matrix([h_x, o_x])[0, 1], 0.)

    def test_u_star_converted_to_cif(self) -> None:
        base = BaseFrame()
        base.edit_cell(a=5., b=7., c=9., al=80., be=95., ga=110.)
        labels = ['C1.x', 'C1.u11', 'C1.u23', 'C1.occ']
        rng = np.random.default_rng(42)
        a = rng.normal(size=(4, 4))
        matrix = a @ a.T
        with tempfile.TemporaryDirectory() as temp_dir:
            write_olex2_vcov(path := Path(temp_dir) / 'c.npy', labels, matrix)
            cov = read_olex2_covariance(path, base)
        self.assertEqual(list(cov.index), [('C1', 'x'), ('C1', 'U11'), ('C1', 'U23')])
        su = np.sqrt(np.diag(cov.to_numpy()))
        su_olex2 = np.sqrt(np.diag(matrix))
        self.assertAlmostEqual(su[0], su_olex2[0])
        self.assertAlmostEqual(su[1], su_olex2[1] / base.a_r ** 2)
        self.assertAlmostEqual(su[2], su_olex2[2] / (base.b_r * base.c_r))
        corr = cov.to_numpy() / np.outer(su, su)
        corr_olex2 = matrix[:3, :3] / np.outer(su_olex2[:3], su_olex2[:3])
        np.testing.assert_allclose(corr, corr_olex2)

    def test_other_format_raises(self) -> None:
        with self.assertRaises(CovarianceFormatError):
            read_olex2_covariance(Path(get_test_path('sucrose_olex2.covariance.csv')), BaseFrame())

    def test_wrong_number_of_labels_raises(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / 'c.npy'
            write_olex2_vcov(path, ['C1.x', 'C1.y', 'C1.z'], np.eye(3))
            text = path.read_bytes().replace(b'C1.z', b'C1.z C2.x')
            path.write_bytes(text)
            with self.assertRaises(CovarianceFormatError):
                read_olex2_covariance(path, BaseFrame())


class TestReadShelxlCovariance(unittest.TestCase):
    """SHELXL sucrose refinement (`MORE -1`): 161 refined parameters, i.e. the
    overall scale, 8 hydroxyl torsions, and x, y, z of 23 non-H atoms, plus
    Uij of 12 anisotropic and Uiso (labelled U11) of 11 isotropic atoms."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mat_path = get_test_path('sucrose_shelxl.mat')
        cls.cif_path = get_test_path('sucrose_shelxl.cif')
        cls.cov = read_shelxl_covariance(Path(cls.mat_path), BaseFrame())

    def test_parameters_are_mapped(self) -> None:
        self.assertEqual(self.cov.shape, (152, 152))
        self.assertEqual(self.cov.index[0], ('O001', 'x'))
        self.assertEqual(self.cov.index[3], ('O001', 'U11'))
        self.assertEqual(self.cov.index[-1], ('C00N', 'Uiso'))
        self.assertTrue(self.cov.index.equals(self.cov.columns))
        params = self.cov.index.get_level_values('param')
        self.assertEqual(set(params), {'x', 'y', 'z', 'Uiso', 'U11', 'U22',
                                       'U33', 'U12', 'U13', 'U23'})
        self.assertEqual(sum(params == 'Uiso'), 11)
        self.assertEqual(sum(params == 'U11'), 12)

    def test_covariance_from_esds_and_correlations(self) -> None:
        su = np.sqrt(np.diag(self.cov.to_numpy()))
        self.assertAlmostEqual(su[0], 0.00026)  # O001 x
        self.assertAlmostEqual(su[-1], 0.00071)  # C00N Uiso
        corr_x_y = self.cov.iat[0, 1] / (su[0] * su[1])
        self.assertAlmostEqual(corr_x_y, -0.02402)  # element 163 of the file
        self.assertGreater(np.linalg.eigvalsh(self.cov.to_numpy())[0], 0)

    def test_other_format_raises(self) -> None:
        for path in (get_test_path('sucrose_olex2.npy'), self.cif_path):
            with self.assertRaises(CovarianceFormatError):
                read_shelxl_covariance(Path(path), BaseFrame())

    def test_load_cov_picks_reader(self) -> None:
        loader = StructuralDataLoader()
        loader.load_cif(self.cif_path)
        loader.load_cov(self.mat_path)
        self.assertEqual(loader.cov.shape, (152, 152))

    def test_uiso_is_correlated(self) -> None:
        atoms = AtomSet.from_paths(self.cif_path, self.mat_path).table
        u_iso, x = atoms.at['O002', 'Uiso'], atoms.at['O002', 'x']
        self.assertAlmostEqual(u_iso.nominal_value, 0.0232)  # 0.0232(5) in CIF
        self.assertAlmostEqual(u_iso.std_dev, 0.00045)
        self.assertAlmostEqual(uc.correlation_matrix([u_iso, x])[0, 1], -0.00368)

    def test_bond_su_match_shelxl(self) -> None:
        """Every bond su written by SHELXL to the CIF is reproduced
        to its last digit, which fails if correlations are ignored."""
        with self.assertNoLogs('picometer.loader', 'WARNING'):
            checked, mismatches = bond_su_mismatches(self.cif_path, self.mat_path)
        self.assertEqual(checked, 24)
        self.assertEqual(mismatches, [])


class TestCorrelatedAtoms(unittest.TestCase):
    """Ferrocene with a synthetic Olex2 covariance consistent with CIF su:
    C(11).x 0.0227(4), C(11).y 0.2623(4), C(11).z -0.0218(10), C(12).x 0.0395(3)."""

    labels = ['C(11).x', 'C(11).y', 'C(11).z', 'C(12).x', 'C(11).occ']
    sus = np.array([0.0004, 0.0004, 0.0010, 0.0003, 0.01])

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cif_path = get_test_path('ferrocene1.cif')
        self.cov_path = Path(self.temp_dir.name) / 'ferrocene1.npy'
        corr = np.eye(5)
        corr[0, 3] = corr[3, 0] = 0.5
        self.matrix = corr * np.outer(self.sus, self.sus)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def load(self, **kwargs) -> AtomSet:
        write_olex2_vcov(self.cov_path, self.labels, self.matrix)
        return AtomSet.from_paths(self.cif_path, str(self.cov_path), **kwargs)

    def test_correlated_by_default(self) -> None:
        with self.assertNoLogs('picometer.loader', 'WARNING'):
            t = self.load().table
        c11x, c12x = t.at['C(11)', 'x'], t.at['C(12)', 'x']
        self.assertAlmostEqual(c11x.nominal_value, 0.0227)
        self.assertAlmostEqual(c11x.std_dev, 0.0004)
        self.assertAlmostEqual(t.at['C(11)', 'z'].std_dev, 0.0010)
        self.assertAlmostEqual(uc.correlation_matrix([c11x, c12x])[0, 1], 0.5)

    def test_parameters_absent_from_covariance_keep_cif(self) -> None:
        t = self.load().table
        c11x, c13x = t.at['C(11)', 'x'], t.at['C(13)', 'x']
        self.assertAlmostEqual(c13x.std_dev, 0.0004)
        self.assertAlmostEqual(uc.correlation_matrix([c11x, c13x])[0, 1], 0.)
        self.assertNotIsInstance(t.at['Fe', 'x'], uc.UFloat)
        self.assertNotIsInstance(t.at['H(11)', 'x'], uc.UFloat)

    def test_unknown_atom_raises(self) -> None:
        self.labels = ['C(11).x', 'C(99).x', 'C(11).z', 'C(12).x', 'C(11).occ']
        with self.assertRaises(ValueError):
            self.load()

    def test_su_mismatch_warns(self) -> None:
        self.matrix[0, 0] *= 4  # su of C(11).x 0.0008 instead of 0.0004
        with self.assertLogs('picometer.loader', 'WARNING') as logs:
            self.load()
        self.assertIn('C(11).x', logs.output[0])
        self.assertNotIn('C(11).y', logs.output[0])

    def test_correlated_without_covariance_raises(self) -> None:
        loader = StructuralDataLoader()
        loader.load_cif(self.cif_path)
        with self.assertRaises(ValueError):
            loader.get_atoms_correlated()

    def test_unreadable_covariance_raises(self) -> None:
        loader = StructuralDataLoader()
        loader.load_cif(self.cif_path)
        with self.assertRaises(CovarianceFormatError):
            loader.load_cov(self.cif_path)


class TestUncertaintySettings(unittest.TestCase):
    """Which su the atoms get, depending on the presence of a covariance file
    and on settings `uncertainties_force` and `uncertainties_allow`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cif_path = get_test_path('ferrocene1.cif')
        # never opened: a disallowed covariance file should not even be read
        cls.missing_cov_path = cls.cif_path + '.nonexistent.npy'

    def assertHasSu(self, atoms: AtomSet, expected: bool) -> None:
        x = atoms.table.at['C(11)', 'x']  # "0.0227(4)" in ferrocene1.cif
        self.assertEqual(isinstance(x, uc.UFloat), expected)
        self.assertAlmostEqual(getattr(x, 'nominal_value', x), 0.0227)

    def test_default_settings(self) -> None:
        settings = Settings()
        self.assertFalse(settings['uncertainties_force'])
        self.assertTrue(settings['uncertainties_allow'])

    def test_cif_only_ignores_su_by_default(self) -> None:
        self.assertHasSu(AtomSet.from_paths(self.cif_path, None), False)

    def test_cif_only_with_uncertainties_force(self) -> None:
        atoms = AtomSet.from_paths(self.cif_path, None, uncertainties_force=True)
        self.assertHasSu(atoms, True)
        self.assertAlmostEqual(atoms.table.at['C(11)', 'x'].std_dev, 0.0004)

    def test_disallowed_ignores_cif_and_cov_su(self) -> None:
        for cov_path in (None, self.missing_cov_path):
            atoms = AtomSet.from_paths(self.cif_path, cov_path,
                                       uncertainties_allow=False)
            self.assertHasSu(atoms, False)

    def test_forced_but_disallowed_raises(self) -> None:
        with self.assertRaises(ValueError):
            AtomSet.from_paths(self.cif_path, None, uncertainties_allow=False,
                               uncertainties_force=True)

    def test_setting_reaches_load_instruction(self) -> None:
        routine_text = ('settings:\n  uncertainties_force: True\n'
                        f'instructions:\n  - load: {self.cif_path}\n')
        p = process(Routine.from_string(routine_text))
        atoms = next(iter(p.model_states.values())).atoms
        self.assertHasSu(atoms, True)


if __name__ == '__main__':
    unittest.main()
