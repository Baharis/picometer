import unittest

import numpy as np
import pandas as pd
import uncertainties as uc

from picometer.utility import set_values


class TestSetValues(unittest.TestCase):
    """`set_values` must write UFloats and floats into the same columns,
    which plain `df.loc[...] = ...` refuses to do (see its docstring)."""

    def setUp(self) -> None:
        self.df = pd.DataFrame({'a': [1.0, 2.0]}, index=['p', 'q'])
        self.u = uc.ufloat(3.0, 0.1)

    def test_scalar_ufloat_into_float_column(self):
        set_values(self.df, 'q', 'a', self.u)
        self.assertIs(self.df.at['q', 'a'], self.u)
        self.assertEqual(self.df.at['p', 'a'], 1.0)

    def test_scalar_ufloat_into_new_column(self):
        set_values(self.df, 'p', 'b', self.u)
        self.assertIs(self.df.at['p', 'b'], self.u)
        self.assertTrue(np.isnan(self.df.at['q', 'b']))

    def test_ufloat_into_new_row(self):
        set_values(self.df, 'r', 'a', self.u)
        self.assertIs(self.df.at['r', 'a'], self.u)

    def test_ufloats_into_float_columns_with_mask(self):
        set_values(self.df, [False, True], ['a'], [self.u])
        self.assertIs(self.df.at['q', 'a'], self.u)

    def test_object_array_of_floats_keeps_float_dtype(self):
        set_values(self.df, [True, False], 'a', np.array([5.0], dtype=object))
        self.assertEqual(self.df['a'].dtype, np.float64)
        self.assertEqual(self.df.at['p', 'a'], 5.0)

    def test_float_after_ufloat_in_empty_frame(self):
        df = pd.DataFrame()
        set_values(df, 'x', ['c', 'd'], [1.0, 2.0])
        set_values(df, 'y', ['c', 'd'], [self.u, 4.0])
        self.assertEqual(df.at['x', 'c'], 1.0)
        self.assertIs(df.at['y', 'c'], self.u)
        self.assertEqual(df.at['y', 'd'], 4.0)


if __name__ == '__main__':
    unittest.main()
