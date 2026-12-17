"""
Load crystal structures from CIF files, optionally with a covariance matrix
of refined parameters written by refinement software.

Every covariance reader is a `CovarianceReader`: a function that takes a path
and the `BaseFrame` of the structure, and returns a symmetric `pd.DataFrame`
indexed (both ways) by a `pd.MultiIndex` of `(atom label, parameter)`, with
parameters named as `StructuralDataLoader` table columns (`x`, `y`, `z`,
`Uiso`, `U11`, ..., `U23`) and Uij in the CIF convention. A reader raises
`CovarianceFormatError` if the file is not in its format. To support another
program, write such a function and register it in `COVARIANCE_READERS`.
"""

import logging
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Optional

from hikari.dataframes import BaseFrame, CifBlock, CifFrame
import numpy as np
import pandas as pd
import uncertainties as uc

from picometer.utility import AnyPath, nominal, set_values, ustr2float, ustr2floats, ustr2ufloats


logger = logging.getLogger(__name__)

Ustr2xsFunc = Callable[[Iterable[str]], list[Any]]
CovarianceReader = Callable[[Path, BaseFrame], pd.DataFrame]

COVARIANCE_INDEX_NAMES = ('atom', 'param')
U_PARAMS = ('U11', 'U22', 'U33', 'U12', 'U13', 'U23')
COVARIANCE_PARAMS = ('x', 'y', 'z', 'Uiso') + U_PARAMS
SU_RELATIVE_TOLERANCE = 0.3
"""Largest relative difference between su in the CIF and from covariance
which is not reported. CIF su are rounded to 2-19 units in the last digit,
so rounding alone changes them by up to 25%."""


class CovarianceFormatError(ValueError):
    """Raised by a `CovarianceReader` if a file is not in its format."""


def matrix_triu2symm(vector: np.ndarray, n: Optional[int] = None) -> np.ndarray:
    """Convert a vector of upper-triangular elements, listed row by row
    as in `np.triu_indices(n)`, into a symmetric n x n matrix. If `n` is
    not given, it is deduced from the length of the vector, n(n+1)/2."""
    vector = np.asarray(vector, dtype=float).ravel()
    if n is None:
        n = int((np.sqrt(8 * len(vector) + 1) - 1) / 2)
    if n * (n + 1) // 2 != len(vector):
        raise ValueError(f'Vector of length {len(vector)} does not hold the '
                         f'upper triangle of a {n}x{n} matrix')
    symmetric_matrix = np.zeros((n, n))
    symmetric_matrix[np.triu_indices(n)] = vector
    symmetric_matrix += np.triu(symmetric_matrix, 1).T
    return symmetric_matrix


def select_covariance(matrix: np.ndarray, labels: list[tuple[str, str]],
                      program: str) -> pd.DataFrame:
    """Wrap a covariance `matrix` of parameters `labels`, given as
    `(atom label, parameter)`, into the symmetric `pd.DataFrame` returned
    by every `CovarianceReader`. Parameters not in `COVARIANCE_PARAMS`
    (e.g. scale or occupancy) are dropped, which leaves the valid
    covariance matrix of the remaining ones."""
    kept = [i for i, (atom, param) in enumerate(labels)
            if atom and param in COVARIANCE_PARAMS]
    if dropped := len(labels) - len(kept):
        logger.debug(f'Ignoring {program} covariance of {dropped} other parameters')
    index = pd.MultiIndex.from_tuples([labels[i] for i in kept], names=COVARIANCE_INDEX_NAMES)
    return pd.DataFrame(matrix[np.ix_(kept, kept)], index=index, columns=index.copy())


def u_star_to_cif_scales(params: Iterable[str], base: BaseFrame) -> np.ndarray:
    """Factors that convert each parameter from U* to Ucif convention.

    U*_ij = Ucif_ij a*_i a*_j (10.1107/S0021889802008580, eq. 4a),
    so Ucif_ij = U*_ij / (a*_i a*_j). Parameters other than Uij get 1.
    The covariance of Ucif is the covariance of U* times the outer
    product of these factors."""
    reciprocal_lengths = (base.a_r, base.b_r, base.c_r)
    scales = []
    for param in params:
        if param in U_PARAMS:
            i, j = int(param[1]) - 1, int(param[2]) - 1
            scales.append(1. / (reciprocal_lengths[i] * reciprocal_lengths[j]))
        else:
            scales.append(1.)
    return np.array(scales)


OLEX2_MAGIC_LINE = b'VCOV\n'
OLEX2_PARAM_NAMES = {'uiso': 'Uiso', **{u.lower(): u for u in U_PARAMS}}


def read_olex2_covariance(path: Path, base: BaseFrame) -> pd.DataFrame:
    """Read a covariance matrix written by Olex2 into a "VCOV" .npy file.

    The file holds three parts: a line `VCOV`, a line of space-separated
    labels such as `C1.x` or `C1.u11`, and a `np.save`-d vector of the
    upper triangle of the covariance matrix, as in `matrix_triu2symm`.
    Uij are stored in U* convention and converted here to Ucif."""
    with open(path, 'rb') as npy_file:
        if (first_line := npy_file.readline()) != OLEX2_MAGIC_LINE:
            raise CovarianceFormatError(f'First line is {first_line[:20]!r}, '
                                        f'not {OLEX2_MAGIC_LINE!r}')
        raw_labels = npy_file.readline().decode('UTF-8').split()
        try:
            matrix = matrix_triu2symm(np.load(npy_file), n=len(raw_labels))
        except (ValueError, OSError) as e:
            raise CovarianceFormatError(f'Cannot read matrix of {len(raw_labels)} '
                                        f'parameters: {e}') from e
    labels = []
    for raw_label in raw_labels:
        atom, _, param = raw_label.rpartition('.')
        labels.append((atom, OLEX2_PARAM_NAMES.get(param, param)))
    scales = u_star_to_cif_scales([param for _, param in labels], base)
    return select_covariance(matrix * np.outer(scales, scales), labels, 'Olex2')


SHELXL_CORRELATION_HEADER = 'Correlation matrix elements follow'
SHELXL_PARAMETER_LINE = re.compile(r'^\s*\d+\s+-?\d+\.\d+\s+(?P<esd>\d+\.\d+)\s+-?\d+\.\d+'
                                   r'\s+(?P<param>\S+)(?:\s+(?P<atom>\S+))?\s*$')
SHELXL_FIELD_WIDTH = 8
SHELXL_PART_SUFFIX = re.compile(r'\^[A-Za-z]$')


def read_shelxl_covariance(path: Path, base: BaseFrame) -> pd.DataFrame:
    """Read a correlation matrix written by SHELXL into a .mat file.

    SHELXL writes `name.mat` when given the `MORE -1` instruction.
    The file lists all refined parameters as `N value esd shift/esd
    parameter [atom]`, then a line `<count> Correlation matrix elements
    follow as upper triangular matrix`, then the upper triangle of the
    correlation matrix row by row, as in `matrix_triu2symm`, in fixed-width
    fields of `SHELXL_FIELD_WIDTH` characters (neighbours may touch).
    Covariance is restored as correlation times both esds. Uij are already
    in Ucif convention. SHELXL labels Uiso of an isotropic atom as `U11`,
    so a `U11` of an atom without `U22` is read as `Uiso`. `base` is unused."""
    with open(path, 'r', encoding='latin-1') as mat_file:
        lines = mat_file.read().splitlines()
    try:
        header = next(i for i, line in enumerate(lines) if SHELXL_CORRELATION_HEADER in line)
    except StopIteration:
        raise CovarianceFormatError(f'No line with "{SHELXL_CORRELATION_HEADER}"') from None
    matches = [m for line in lines[:header] if (m := SHELXL_PARAMETER_LINE.match(line))]
    esds = np.array([float(m['esd']) for m in matches])
    try:
        correlations = [float(line[i:i + SHELXL_FIELD_WIDTH]) for line in lines[header + 1:]
                        for i in range(0, len(line.rstrip()), SHELXL_FIELD_WIDTH)]
        matrix = matrix_triu2symm(np.array(correlations), n=len(matches))
    except ValueError as e:
        raise CovarianceFormatError(f'Cannot read matrix of {len(matches)} '
                                    f'parameters: {e}') from e
    anisotropic_atoms = {m['atom'] for m in matches if m['param'] == 'U22'}
    labels = []
    for m in matches:
        atom, param = re.sub(SHELXL_PART_SUFFIX, '', m['atom'] or ''), m['param']
        if param == 'U11' and atom not in anisotropic_atoms:
            param = 'Uiso'
        labels.append((atom, param))
    return select_covariance(matrix * np.outer(esds, esds), labels, 'SHELXL')


COVARIANCE_READERS: dict[str, CovarianceReader] = {
    'olex2': read_olex2_covariance,
    'shelxl': read_shelxl_covariance,
}
"""All known covariance readers, tried in order by `load_cov`."""


class StructuralDataLoader:
    """Handle loading the crystal structure from .cif and covariance files."""

    def __init__(self, cif: Optional[CifBlock] = None, cov: Optional[pd.DataFrame] = None) -> None:
        """Reads & handles cif and covariance matrix (as a symmetric df)."""
        self.cif: Optional[CifBlock] = cif
        self.cov: Optional[pd.DataFrame] = cov

    def get_base(self) -> BaseFrame:
        base_frame = BaseFrame()
        a = ustr2float(self.cif['_cell_length_a'])
        b = ustr2float(self.cif['_cell_length_b'])
        c = ustr2float(self.cif['_cell_length_c'])
        al = ustr2float(self.cif['_cell_angle_alpha'])
        be = ustr2float(self.cif['_cell_angle_beta'])
        ga = ustr2float(self.cif['_cell_angle_gamma'])
        base_frame.edit_cell(a=a, b=b, c=c, al=al, be=be, ga=ga)
        return base_frame

    def _get_atoms(self, ustr2xs_func: Ustr2xsFunc) -> pd.DataFrame:
        c = self.cif
        atoms = pd.DataFrame()
        atom_labels = c.get('_atom_site_label', [])
        atom_xs = ustr2xs_func(c.get('_atom_site_fract_x', []))
        atom_ys = ustr2xs_func(c.get('_atom_site_fract_y', []))
        atom_zs = ustr2xs_func(c.get('_atom_site_fract_z', []))
        atom_u_isos = ustr2xs_func(c.get('_atom_site_U_iso_or_equiv', []))
        # `set_values` rather than `.loc`: an atom with exact (su-less) values
        # makes a float64 column, which a later UFloat cannot be written into
        for label, x, y, z in zip(atom_labels, atom_xs, atom_ys, atom_zs):
            set_values(atoms, label, ['x', 'y', 'z'], [x, y, z])
        for label, u_iso in zip(atom_labels, atom_u_isos):
            set_values(atoms, label, 'Uiso', u_iso)
        atom_labels = c.get('_atom_site_aniso_label', [])
        atom_u11s = ustr2xs_func(c.get('_atom_site_aniso_U_11', []))
        atom_u22s = ustr2xs_func(c.get('_atom_site_aniso_U_22', []))
        atom_u33s = ustr2xs_func(c.get('_atom_site_aniso_U_33', []))
        atom_u12s = ustr2xs_func(c.get('_atom_site_aniso_U_12', []))
        atom_u13s = ustr2xs_func(c.get('_atom_site_aniso_U_13', []))
        atom_u23s = ustr2xs_func(c.get('_atom_site_aniso_U_23', []))
        atom_us = zip(atom_u11s, atom_u22s, atom_u33s, atom_u12s, atom_u13s, atom_u23s)
        for label, us in zip(atom_labels, atom_us):
            set_values(atoms, label, ['U11', 'U22', 'U33', 'U12', 'U13', 'U23'], list(us))
        return atoms

    def get_atoms_certain(self) -> pd.DataFrame:
        """Produce a dataframe with atom parameters as certain Python floats"""
        return self._get_atoms(ustr2xs_func=ustr2floats)

    def get_atoms_uncorrelated(self) -> pd.DataFrame:
        """Produce a dataframe with atom parameters as uncorrelated UFloats"""
        return self._get_atoms(ustr2xs_func=ustr2ufloats)

    def get_atoms_correlated(self) -> pd.DataFrame:
        """Produce a dataframe with atom parameters as correlated UFloats.

        Nominal values come from the CIF, uncertainties and correlations
        of parameters present in `self.cov` from the covariance matrix.
        Parameters absent from it keep what the CIF gives: uncorrelated
        su or, if none (e.g. riding hydrogens), exact floats. Parameters
        in the covariance matrix but not in the CIF raise `ValueError`."""
        if self.cov is None:
            raise ValueError('No covariance matrix loaded, use `load_cov` first')
        atoms = self.get_atoms_uncorrelated()
        labels: list[tuple[str, str]] = list(self.cov.index)
        missing = [f'{atom}.{param}' for atom, param in labels if atom not in atoms.index
                   or param not in atoms.columns or pd.isna(atoms.at[atom, param])]
        if missing:
            raise ValueError(f'{len(missing)} parameters in covariance matrix '
                             f'not found in CIF: {", ".join(missing[:10])}')
        cif_values = [atoms.at[atom, param] for atom, param in labels]
        self._check_su_consistency(labels, cif_values)
        nominal_values = [nominal(value) for value in cif_values]
        correlated = uc.correlated_values(nominal_values, self.cov.to_numpy())
        for (atom, param), value in zip(labels, correlated):
            set_values(atoms, atom, param, value)
        return atoms

    def _check_su_consistency(self, labels: list[tuple[str, str]], cif_values: list[Any]) -> None:
        """Warn if su in the CIF and from the covariance matrix disagree by
        more than `SU_RELATIVE_TOLERANCE`, which suggests a wrong file pair
        or unit convention. A CIF value without su is taken as su = 0."""
        cov_sus = np.sqrt(np.clip(np.diag(self.cov.to_numpy()), 0, None))
        mismatches = []
        for (atom, param), cif_value, cov_su in zip(labels, cif_values, cov_sus):
            cif_su = getattr(cif_value, 'std_dev', 0.)
            if abs(cif_su - cov_su) > SU_RELATIVE_TOLERANCE * max(cif_su, cov_su):
                mismatches.append(f'{atom}.{param} ({cif_su:.2g} vs {cov_su:.2g})')
        if mismatches:
            logger.warning(f'Su of {len(mismatches)} parameters in CIF differ '
                           f'from covariance matrix: {", ".join(mismatches[:10])}'
                           + (', ...' if len(mismatches) > 10 else ''))

    def load_cif(self, path: AnyPath, block: Optional[str] = None) -> None:
        cif_frame = CifFrame()
        cif_frame.read(str(path))
        block_name = block if block else list(cif_frame.keys())[0]
        self.cif: CifBlock = cif_frame[block_name]

    def load_cov(self, path: AnyPath) -> None:
        """Read covariance matrix using the first fitting `COVARIANCE_READERS`.
        Requires the CIF to be loaded first to convert Uij conventions."""
        if self.cif is None:
            raise ValueError('Load CIF with `load_cif` before covariance matrix')
        base = self.get_base()
        reasons = []
        for name, reader in COVARIANCE_READERS.items():
            try:
                self.cov = reader(Path(path), base)
            except CovarianceFormatError as e:
                reasons.append(f'{name}: {e}')
            else:
                logger.info(f'Read {name} covariance of {len(self.cov)} parameters from {path}')
                return
        raise CovarianceFormatError(f'Could not read covariance matrix from {path}, '
                                    f'tried readers: {"; ".join(reasons)}')
