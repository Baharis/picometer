import os
from typing import Any, Iterable, List, Union

import numpy as np
import pandas as pd
import uncertainties as uc
import uncertainties.umath  # noqa: F401, makes `uc.umath` available


AnyPath = Union[str, bytes, os.PathLike]


def contains_ufloat(values: Any) -> bool:
    """True if `values` is a UFloat or any container holding at least one."""
    if isinstance(values, uc.UFloat):
        return True
    if isinstance(values, (str, bytes)) or np.isscalar(values) or values is None:
        return False
    flat = np.ravel(np.asarray(values, dtype=object))
    return any(isinstance(v, uc.UFloat) for v in flat)


def expand_derivatives(values: Any) -> None:
    """Expand the linear parts of all UFloats in `values` node by node.

    `uncertainties` stores a derived UFloat as a tree of linear combinations
    and expands it lazily by walking every path from the root to the
    independent variables. With correlated atoms, each leaf holds hundreds
    of variables and the same sub-expressions are shared by many paths,
    so this walk may take minutes. Expanding every node once, children
    before parents, gives the same derivatives in linear time."""
    stack = [v._linear_part for v in np.ravel(np.asarray(values, dtype=object))
             if isinstance(v, uc.UFloat)]
    visited = set()
    while stack:
        node = stack[-1]
        if node.expanded() or id(node) in visited:
            stack.pop()
            if not node.expanded():
                node.expand()
            continue
        visited.add(id(node))
        stack.extend(expr for _, expr in node.linear_combo if not expr.expanded())


def set_values(df: pd.DataFrame, index: Any, columns: Any, values: Any) -> None:
    """Do `df.loc[index, columns] = values` safely for mixed floats/UFloats.

    pandas will not put a UFloat into a float64 column: pandas 3 raises
    `TypeError` (pandas 2 only warned and upcast), and a *scalar* UFloat
    crashes both with `AttributeError`, because UFloat defines a nested
    class called `dtype` that pandas mistakes for a numpy dtype. Since
    CIF values without su now load as plain floats, columns can legally
    hold both. So: if `values` holds UFloats, make every target column
    `object` first (creating it if missing); otherwise, turn object
    arrays of plain numbers (e.g. results of `k @ uij` on an object
    array) back into floats, which pandas 3 also refuses to put
    into float64 columns as long as they are object-typed."""
    cols = [columns] if isinstance(columns, str) else list(columns)
    if contains_ufloat(values):
        expand_derivatives(values)
        for col in cols:
            if col not in df.columns:
                df[col] = pd.Series(np.nan, index=df.index, dtype=object)
            elif df[col].dtype != object:
                df[col] = df[col].astype(object)
    elif getattr(values, 'dtype', None) == object:
        try:
            values = values.astype(float)
        except (TypeError, ValueError):  # e.g. holds pd.NA; let pandas decide
            pass
    df.loc[index, columns] = values


def nominal(value: Any) -> float:
    """Nominal value of a UFloat, or the value itself if it is a plain float.
    Use it for comparisons: comparing UFloats is deprecated in uncertainties."""
    return getattr(value, 'nominal_value', value)


def uabs(value: Any) -> Any:
    """`abs` for floats and UFloats (whose `__abs__` is deprecated)."""
    return -value if nominal(value) < 0 else value


def norm(values: np.ndarray) -> uc.UFloat:
    """`uc.umath.sqrt` returns a UFloat for UFloat input, float otherwise."""
    return uc.umath.sqrt(sum(values * values))


def uatan2(y, x):
    """`arctan2` that accepts both plain floats and UFloats. For two plain
    floats return a Python float rather than `unumpy`'s 0-d array."""
    # `unp` functions return 0-d object arrays for scalar input: unwrap them
    y = y.item() if isinstance(y, np.ndarray) and y.ndim == 0 else y
    x = x.item() if isinstance(x, np.ndarray) and x.ndim == 0 else x
    if isinstance(y, uc.UFloat) or isinstance(x, uc.UFloat):
        return uc.umath.atan2(y, x)
    return float(np.arctan2(y, x))


def ustr2float(s: str) -> float:
    """Convert a string "1.23(4)" to float `1.23`, stripping uncertainty."""
    return uc.ufloat_fromstr(s).nominal_value


def ustr2floats(s: Iterable[str]) -> List[float]:
    """Convenience function to convert an iterable of u-strings to floats."""
    return [ustr2float(s) for s in s]

def ustr2ufloats(s: Iterable[str]) -> List[uc.UFloat]:
    """Convenience function to convert an iterable of u-strings to floats."""
    return [ustr2ufloat(_) for _ in s]


def ustr2ufloat(s: str) -> Union[float, uc.UFloat]:
    """Convert "1.23(4)" to UFloat `1.23+/-0.04`, but "1.23" to float `1.23`.
    In CIF, a value given without su is exact (fixed by symmetry or by
    a constraint), not known to +/-1 in the last digit as `ufloat_fromstr`
    would assume. A plain float is used rather than `ufloat(1.23, 0)`,
    because `uncertainties` warns about UFloats with std_dev == 0."""
    return uc.ufloat_fromstr(s) if '(' in s else float(s)


def ucross(v: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Cross product of two 3-vectors that may hold UFloats (object dtype).
    Replaces ``np.cross``, which in numpy < 2.3 fails on mixed float/object
    input with ``_UFuncOutputCastingError``."""
    v, w = np.asarray(v), np.asarray(w)
    return np.array([v[1] * w[2] - v[2] * w[1],
                     v[2] * w[0] - v[0] * w[2],
                     v[0] * w[1] - v[1] * w[0]])
