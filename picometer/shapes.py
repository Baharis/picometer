import abc
import copy
import enum
import logging
from typing import Annotated, Literal, Protocol, Union, Sequence

import numpy as np
import numpy.typing as npt
import uncertainties as uc
import uncertainties.unumpy as unp

from picometer.utility import contains_ufloat, nominal, norm, uabs, uatan2, ucross

logger = logging.getLogger(__name__)


Vector3 = Annotated[npt.NDArray[float], Literal[3]]
Versor3 = Annotated[npt.NDArray[float], Literal[3]]
zero3: Vector3 = np.array([0., 0., 0.], dtype=float)


class AtomSet(Protocol):
    cart_xyz: np.ndarray


def are_parallel(v: Vector3, w: Vector3) -> bool:
    """Check if input vectors point along the same line in any direction"""
    v, w = unp.nominal_values(v), unp.nominal_values(w)
    return 1 - abs(np.dot(v / norm(v), w / norm(w))) < 1E-8


def are_synparallel(v: Vector3, w: Vector3) -> bool:
    """Check if input vectors point along the same line in the same direction"""
    v, w = unp.nominal_values(v), unp.nominal_values(w)
    return 1 - np.dot(v / norm(v), w / norm(w)) < 1E-8


def are_antiparallel(v: Vector3, w: Vector3) -> bool:
    """Check if input vectors point along the same line in opposite directions"""
    v, w = unp.nominal_values(v), unp.nominal_values(w)
    return 1 + np.dot(v / norm(v), w / norm(w)) < 1E-8


def are_perpendicular(v: Vector3, w: Vector3) -> bool:
    """Check in input vectors are perpendicular"""
    v, w = unp.nominal_values(v), unp.nominal_values(w)
    return abs(norm(v) * norm(w) - norm(ucross(v, w))) < 1E-8


def versorize(v: Vector3) -> Versor3:
    """Normalize and choose lexicographically-larger of antiparallel v and -v.
    Both the sign and the length are decided from nominal values, so for
    a UFloat vector the result stays linear in its uncertain components.
    For a versor that comes from `fit_line` or `fit_plane`, the nominal
    norm is 1 and its first-order variation is 0, so nothing is lost."""
    assert isinstance(v, np.ndarray) and np.shape(v) == (3, )
    n = unp.nominal_values(v)
    assert (v_norm := np.linalg.norm(n)) > 0
    neg = n[0] < 0 or (n[0] == 0 and (n[1] < 0 or (n[1] == 0 and n[2] < 0)))
    return (-v if neg else v) / v_norm


def degrees_between(v: Vector3, w: Vector3, normalize: bool = False) -> float:
    """Calculate angle between two vectors in degrees.
    Uses ``atan2(|v x w|, v.w)`` instead of ``arccos(v.w / (|v| |w|))``: the latter
    may receive arguments marginally outside [-1, 1] due to rounding
    (yielding NaN) and loses precision close to 0 and 180 degrees."""
    assert v.shape == w.shape
    cross = ucross(v, w)
    if contains_ufloat(cross) and are_parallel(v, w):
        deg = _degrees_between_parallel(v, w, cross)
    else:
        rad = uatan2(norm(cross), sum(v * w))
        deg = rad * (180 / np.pi)
    return 180. - deg if nominal(deg) > 90. and normalize else deg


def _degrees_between_parallel(v: Vector3, w: Vector3, cross: Vector3):
    """Angle between (anti)parallel UFloat vectors, 0 or 180 degrees.

    ``|v x w|`` has no first derivative at 0, so linear propagation gives
    `0+/-nan` there (cf. Waser, Marsh & Cordes, 1973, Acta Cryst. B29,
    2703; XTAL LSQPL docs). At 0, v x w is, to first order, a zero-mean
    vector perpendicular to v, and the angle is its length / ``(|v| |w|)``.
    Its su is taken as the larger of the two principal standard
    deviations of v x w in that perpendicular plane (a conservative
    choice: the angle is not normally distributed there). It is
    returned as a new, independent UFloat, since a non-differentiable
    quantity cannot be linearly correlated with anything else."""
    cov = np.array(uc.covariance_matrix(list(cross)))
    sigma = np.sqrt(max(np.linalg.eigvalsh(cov)[-1], 0.0))
    v, w = unp.nominal_values(v), unp.nominal_values(w)
    su = float(np.rad2deg(sigma / (np.linalg.norm(v) * np.linalg.norm(w))))
    deg = 0.0 if np.dot(v, w) > 0 else 180.0
    return uc.ufloat(deg, su) if su > 1E-12 else deg  # skip rounding noise


class Shape:
    class Kind(enum.Enum):
        axial = 1  # spans in 1D along direction
        planar = 2  # spans in 2D perpendicular to direction
        spatial = 3  # spans in 0D or 3D, irrelevant direction

    kind: Kind
    direction: Versor3
    origin: Vector3

    def __repr__(self):
        """Nominal values only: evaluating su of correlated UFloats is slow."""
        name = self.__class__.__name__
        direction = None if self.direction is None else unp.nominal_values(self.direction)
        origin = None if self.origin is None else unp.nominal_values(self.origin)
        return f'{name}(direction={direction}, origin={origin})'

    def at(self, origin: Vector3) -> 'Shape':
        """Return a copy of self with centroid at new origin"""
        new = copy.deepcopy(self)
        new.origin = np.asarray(origin)
        return new

    @abc.abstractmethod
    def _distance(self, other: 'Shape') -> float:
        pass

    def distance(self, other: 'Shape') -> float:
        """
        Delegated to a concrete implementation.
        Since self.kind >= other.kind, concrete implementations need only
        to handle shapes of equal of lower kind.
        """
        assert isinstance(self, Shape) and isinstance(other, Shape)
        if not self.kind.value >= other.kind.value:  # let self.kind >= other
            return other.distance(self)
        logger.debug(f'Calculating distance between {self} and {other}')
        return self._distance(other)  # delegate to concrete implementation

    @abc.abstractmethod
    def _angle(self, other: 'Shape') -> float:
        pass

    def angle(self, *others: 'Shape') -> float:
        """
        Delegated to a concrete implementation.
        For Explicit shape, accept two parameters; for AtomSets, any size.
        """
        assert all(isinstance(o, Shape) for o in [self, *others])
        logger.debug(f'Calculating angle between {self} and {others}')
        return self._angle(*others)  # delegate to concrete implementation


class ExplicitShape(Shape, abc.ABC):
    def __init__(self, direction: Vector3, origin: Vector3 = zero3):
        self.direction = direction
        self.origin = origin

    @property
    def direction(self) -> Versor3:
        return self._direction

    @direction.setter
    def direction(self, vector: Vector3) -> None:
        self._direction = versorize(vector)

    def _angle(self, *others: 'Shape') -> float:
        assert len(others) == 1, 'Handle only angles between 2 ExplicitShapes'
        other = others[0]
        deg = degrees_between(self.direction, other.direction, normalize=True)
        return deg if self.kind is others[0].kind else 90.0 - deg


class Line(ExplicitShape):
    kind = Shape.Kind.axial

    def _distance(self, other: 'Line'):
        delta = other.origin - self.origin
        if are_parallel(self.direction, other.direction):
            d = self.direction
            return norm(delta - (np.dot(d, delta) * d))
        else:
            shortest_direction = ucross(self.direction, other.direction)
            shortest_direction = shortest_direction / norm(shortest_direction)
            return uabs(np.dot(delta, shortest_direction))

    @classmethod
    def from_points(cls, points: np.ndarray) -> 'Line':
        """Least-squares line through Nx3 Cartesian `points`, which may be
        floats or (correlated) UFloats. The direction is the eigenvector
        of the scatter matrix with the largest eigenvalue (Schomaker et
        al., 1959, Acta Cryst. 12, 600), computed via SVD as before."""
        centroid = points.mean(axis=0)
        deltas = unp.nominal_values(points - centroid)
        _, s, vh = np.linalg.svd(deltas)
        eigenvalues = np.pad(s ** 2, (0, 3 - len(s)))  # descending
        versors = list(vh)
        direction = linearise_versor(points, deltas, versors, eigenvalues, k=0)
        return cls(direction=direction, origin=centroid)


class Plane(ExplicitShape):
    kind = Shape.Kind.planar

    def _distance(self, other: Union[Line, 'Plane']) -> float:
        delta = other.origin - self.origin
        dont_intersect_cond = are_parallel \
            if other.kind is self.Kind.planar else are_perpendicular
        dont_intersect = dont_intersect_cond(self.direction, other.direction)
        return uabs(np.dot(delta, self.direction)) if dont_intersect else 0.0

    @classmethod
    def from_points(cls, points: np.ndarray) -> 'Plane':
        """Least-squares plane through Nx3 Cartesian `points`, which may be
        floats or (correlated) UFloats. The normal is the eigenvector of
        the scatter matrix with the smallest eigenvalue (Schomaker et
        al., 1959, Acta Cryst. 12, 600), computed via SVD as before."""
        centroid = points.mean(axis=0)
        deltas = unp.nominal_values(points - centroid)
        u, s, _ = np.linalg.svd(deltas.T)
        eigenvalues = np.pad(s ** 2, (0, 3 - len(s)))  # descending
        versors = list(u.T)
        normal = linearise_versor(points, deltas, versors, eigenvalues, k=2)
        return cls(direction=normal, origin=centroid)


def linearise_versor(points: np.ndarray,
                     deltas: np.ndarray,
                     versors: Sequence[Versor3],
                     eigenvalues: np.ndarray,
                     k: int) -> Versor3:
    """
    Attach uncertainty to the k-th eigenvector of the scatter matrix
    M = sum_i d_i d_i^T, where d_i are `deltas`: `points` minus their
    centroid. The eigenvectors are calculated from nominal values only,
    because numpy cannot handle UFloats; their uncertainty is restored
    to first order, as `uncertainties` would do if it could
    differentiate SVD itself.

    If M changes by dM, first-order perturbation theory gives
    dv_k = sum_{j != k} v_j (v_j . dM v_k) / (lambda_k - lambda_j)
    (e.g. Magnus, 1985, Econometric Theory 1, 179). Moving point i by
    dx_i changes M by dx_i d_i^T + d_i dx_i^T; shift of the centroid
    does not contribute, since sum_i d_i = 0. Therefore,
    dM v_k = sum_i [(d_i . v_k) dx_i + d_i (v_k . dx_i)].

    Taking dx_i = points_i - nominal(points_i), i.e. UFloats with zero
    nominal value that carry all derivatives (and so correlations) of
    the points, the returned v_k + dv_k has the original nominal value
    and is correlated with the input exactly as it should, which makes
    e.g. the su of a distance of an atom from its own plane correct
    (Waser, 1973, Acta Cryst. A29, 621). Since dv_k is orthogonal to
    v_k, the result stays a unit vector to first order.

    For plain-float `points` the k-th eigenvector is returned unchanged.
    """
    v = versors[k]
    if not contains_ufloat(points):
        return v
    shifts = points - unp.nominal_values(points)  # zero-nominal UFloats
    heights = deltas @ v
    dm_v = (heights[:, np.newaxis] * shifts).sum(axis=0) + deltas.T @ (shifts @ v)
    tiny = np.finfo(float).eps * max(eigenvalues[0], np.finfo(float).tiny)
    result = np.array(v, dtype=object)
    for j, w in enumerate(versors):
        if j == k:
            continue
        gap = eigenvalues[k] - eigenvalues[j]
        if abs(gap) < 1E-8 * eigenvalues[0]:
            logger.warning('Fitted shape is (nearly) degenerate: its orientation '
                           'and, consequently, uncertainty are poorly defined')
        if abs(gap) < tiny:
            gap = np.copysign(tiny, gap)
        result = result + w * (np.dot(w, dm_v) / gap)
    return result
