import os
from typing import Iterable, List, Union

import numpy as np
import uncertainties as uc
import uncertainties.umath  # noqa: F401, makes `uc.umath` available
import uncertainties.unumpy as unp


AnyPath = Union[str, bytes, os.PathLike]


def norm(values: np.ndarray) -> uc.UFloat:
    return unp.sqrt(sum(values * values))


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
    return [uc.ufloat_fromstr(_) for _ in s]
