import math
import unittest

import uncertainties as uc

from picometer.formula import Formula, FormulaError


class TestFormulaEvaluation(unittest.TestCase):
    def test_arithmetic(self) -> None:
        formula = Formula('-a + b * 2 - c / 4 + a ** 2')
        result = formula.evaluate({'a': 3.0, 'b': 5.0, 'c': 8.0})
        self.assertAlmostEqual(result, -3.0 + 10.0 - 2.0 + 9.0)

    def test_functions_and_constants(self) -> None:
        formula = Formula('degrees(acos(x)) + sqrt(y) + abs(z) + pi')
        result = formula.evaluate({'x': 0.0, 'y': 16.0, 'z': -1.0})
        self.assertAlmostEqual(result, 90.0 + 4.0 + 1.0 + math.pi)

    def test_quoted_column_names(self) -> None:
        formula = Formula('`C(11)_x` - `001_plane_angle`')
        result = formula.evaluate({'C(11)_x': 1.5, '001_plane_angle': 0.5})
        self.assertAlmostEqual(result, 1.0)

    def test_column_shadows_constant(self) -> None:
        self.assertEqual(Formula('pi').evaluate({'pi': 3.0}), 3.0)

    def test_missing_value_gives_nan(self) -> None:
        self.assertTrue(math.isnan(Formula('sqrt(a)').evaluate({'a': float('nan')})))

    def test_ufloat_su_is_propagated(self) -> None:
        result = Formula('hypot(a, b)').evaluate({'a': uc.ufloat(3, 0.5), 'b': 4.0})
        self.assertAlmostEqual(result.nominal_value, 5.0)
        self.assertAlmostEqual(result.std_dev, 0.3)  # d(hypot)/da = a / 5

    def test_ufloat_correlation_is_kept(self) -> None:
        """A lateral offset computed from an overall and a vertical distance
        that share their variables has the su of the true lateral offset;
        ignoring the correlation would inflate it about sixfold."""
        lateral, vertical = uc.ufloat(1, 0.05), uc.ufloat(4, 0.05)
        overall = (lateral ** 2 + vertical ** 2) ** 0.5
        formula = Formula('sqrt(distO**2 - distV**2)')
        result = formula.evaluate({'distO': overall, 'distV': vertical})
        self.assertAlmostEqual(result.nominal_value, 1.0)
        self.assertAlmostEqual(result.std_dev, 0.05)
        independent = {'distO': uc.ufloat(overall.n, overall.s),
                       'distV': uc.ufloat(vertical.n, vertical.s)}
        self.assertGreater(formula.evaluate(independent).std_dev, 0.25)


class TestFormulaValidation(unittest.TestCase):
    def test_forbidden_syntax_raises(self) -> None:
        for text in ["__import__('os')", 'a.real', 'a[0]', "'text'",
                     'lambda: 1', 'a if b else c', 'a < b', 'a % 2',
                     'sqrt(x=a)', 'print(a)', '(a, b)', 'True']:
            with self.subTest(text=text), self.assertRaises(FormulaError):
                Formula(text)

    def test_invalid_syntax_raises(self) -> None:
        with self.assertRaises(FormulaError):
            Formula('sqrt(a')

    def test_text_value_raises(self) -> None:
        with self.assertRaises(FormulaError):
            Formula('a + 1').evaluate({'a': '1.23+/-0.04'})

    def test_unknown_name_raises(self) -> None:
        with self.assertRaises(FormulaError):
            Formula('a + b').evaluate({'a': 1.0})

