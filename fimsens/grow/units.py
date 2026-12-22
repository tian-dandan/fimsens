"""
units.py
--------
Water-surface interpolation within hydraulically connected units.

A single IDW surface weights LWSE points by plan distance only. A pond on high
ground then raises the surface between itself and the valley, and the flood
grows over terrain that no water could reach. Here a point influences only the
water body it is connected to.

Steps
-----
1. Domains. Water rises from every flood object at the same time. A pixel
   belongs to the object that reaches it over the lowest pass.
2. Units. Two neighbouring objects are connected if somewhere the pass between
   them is not higher than BOTH local water levels plus ``tolerance``. The local
   level is the median of the unit's five LWSE points nearest to the pass, so a
   single poor point cannot cut a unit off. Connected objects are merged and the
   test is repeated until nothing changes.
3. Cap. Outside the main unit (the one with the largest seed area), the level of
   an object lying in a closed depression is limited to its spill elevation.
4. Surface. Outlier replacement and IDW use the points of one unit only, by
   default the 12 nearest to the pixel. A pixel takes the surface of the unit whose domain it lies in, so ground without seeds
   gets the level of the water that reaches it.

``tolerance`` bridges roads and levees that are continuous in a DEM but have
bridges or culverts in reality.
"""

from __future__ import annotations

import heapq
from typing import Optional

import numpy as np
import pandas as pd
from numba import njit, prange
from scipy import ndimage
from scipy.spatial import cKDTree

#: A depression must be at least this deep (m) at the object's lowest pixel
#: before its spill elevation is used as a cap.
MIN_DEPRESSION_M = 0.1


@njit(cache=True)
def _rise(dem, key, label):
    """
    Priority flood from all labelled pixels, in place.

    key becomes the highest ground met on the best path from an object,
    label the object that path starts from.
    """
    rows, cols = dem.shape
    heap = [(np.float32(0), 0, 0)]
    heap.pop()
    for r in range(rows):
        for c in range(cols):
            if label[r, c] == 0:
                continue
            edge = False
            for i in range(max(r - 1, 0), min(r + 2, rows)):
                for j in range(max(c - 1, 0), min(c + 2, cols)):
                    if label[i, j] == 0:
                        edge = True
            if edge:
                heap.append((key[r, c], r, c))
    heapq.heapify(heap)
    while len(heap) > 0:
        k, r, c = heapq.heappop(heap)
        for i in range(max(r - 1, 0), min(r + 2, rows)):
            for j in range(max(c - 1, 0), min(c + 2, cols)):
                if label[i, j] == 0 and not np.isnan(dem[i, j]):
                    label[i, j] = label[r, c]
                    key[i, j] = max(k, dem[i, j])
                    heapq.heappush(heap, (key[i, j], i, j))


@njit(cache=True)
def _spill_elevation(dem):
    """Depression-filled DEM. Raster edges and no-data are outlets."""
    rows, cols = dem.shape
    spill = np.full((rows, cols), np.float32(np.inf), np.float32)
    heap = [(np.float32(0), 0, 0)]
    heap.pop()
    for r in range(rows):
        for c in range(cols):
            if np.isnan(dem[r, c]):
                continue
            outlet = r == 0 or c == 0 or r == rows - 1 or c == cols - 1
            if not outlet:
                for i in range(r - 1, r + 2):
                    for j in range(c - 1, c + 2):
                        if np.isnan(dem[i, j]):
                            outlet = True
            if outlet:
                spill[r, c] = dem[r, c]
                heap.append((dem[r, c], r, c))
    heapq.heapify(heap)
    while len(heap) > 0:
        k, r, c = heapq.heappop(heap)
        for i in range(max(r - 1, 0), min(r + 2, rows)):
            for j in range(max(c - 1, 0), min(c + 2, cols)):
                if spill[i, j] == np.inf and not np.isnan(dem[i, j]):
                    spill[i, j] = max(k, dem[i, j])
                    heapq.heappush(heap, (spill[i, j], i, j))
    return spill


@njit(parallel=True, fastmath=True, cache=True)
def _idw_all_points(unit, start, count, y, x, z, dy, dx, power, largest):
    """
    IDW at every pixel, using all points of the unit that owns the pixel.
    Units with more than ``largest`` points are left NaN.
    """
    rows, cols = unit.shape
    out = np.empty((rows, cols), np.float32)
    cubic = power == 3.0
    for r in prange(rows):
        for c in range(cols):
            u = unit[r, c]
            if u < 0 or count[u] > largest:
                out[r, c] = np.nan
                continue
            num = 0.0
            den = 0.0
            if cubic:
                for i in range(start[u], start[u] + count[u]):
                    d2 = (y[i] - r * dy) ** 2 + (x[i] - c * dx) ** 2 + 1e-6
                    w = 1.0 / (d2 * np.sqrt(d2))
                    num += w * z[i]
                    den += w
            else:
                for i in range(start[u], start[u] + count[u]):
                    d2 = (y[i] - r * dy) ** 2 + (x[i] - c * dx) ** 2 + 1e-6
                    w = d2 ** (-0.5 * power)
                    num += w * z[i]
                    den += w
            out[r, c] = num / den
    return out


def check_max_points(max_points):
    """None or 0 -> None (all points); otherwise a positive int."""
    if max_points is None or max_points == 0:
        return None
    if max_points < 1 or int(max_points) != max_points:
        raise ValueError(f"max_points must be a positive integer, or None for all "
                         f"points; got {max_points!r}.")
    return int(max_points)


def idw_by_unit(unit, start, count, yx, z, pixel_size, power, max_points, block=500_000):
    """
    IDW surface where every pixel uses only points of the unit that owns it.

    Parameters
    ----------
    unit : 2-D int32 array
        Unit number of every pixel; negative = no value.
    start, count : 1-D int arrays
        Position and number of each unit's points in *yx* and *z*.
    yx : (n, 2) float array
        Point positions in metres, on the axes row * height, column * width.
    z : (n,) float array
        Levels.
    pixel_size : (float, float)
        Pixel height and width in metres.
    power : float
        Distance-decay exponent.
    max_points : int or None
        Nearest points used per pixel; None uses all points of the unit.
    """
    largest = np.iinfo(np.int64).max if max_points is None else max_points
    out = _idw_all_points(unit, start, count, yx[:, 0], yx[:, 1], z,
                          pixel_size[0], pixel_size[1], float(power), largest)
    if max_points is None:
        return out
    flat_unit, flat_out, cols = unit.ravel(), out.ravel(), unit.shape[1]
    trees = {int(u): cKDTree(yx[start[u]:start[u] + count[u]])
             for u in np.flatnonzero(count > max_points)}
    if not trees:
        return out
    for first in range(0, flat_unit.size, block):
        part = flat_unit[first:first + block]
        for u in np.unique(part):
            if int(u) not in trees:
                continue
            at = np.flatnonzero(part == u) + first
            where = np.column_stack([at // cols * pixel_size[0], at % cols * pixel_size[1]])
            d, i = trees[int(u)].query(where, k=max_points, workers=-1)
            d, i = d.reshape(len(at), -1), i.reshape(len(at), -1)
            w = (d * d + 1e-6) ** (-0.5 * power)
            flat_out[at] = (w * z[start[u] + i]).sum(axis=1) / w.sum(axis=1)
    return out


def _contacts(label, key, cell=64):
    """
    Places where two domains meet: objects a < b, pass height, row, column.

    Per object pair only the lowest pass in every cell x cell pixel block is
    kept, so a long shared border stays represented along its whole length.
    """
    rows, cols = label.shape
    parts = []
    for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
        r0, r1 = slice(0, rows - dr), slice(dr, rows)
        c0 = slice(max(-dc, 0), cols - max(dc, 0))
        c1 = slice(max(dc, 0), cols - max(-dc, 0))
        p, q = label[r0, c0], label[r1, c1]
        r, c = np.nonzero((p != q) & (p > 0) & (q > 0))
        p, q = p[r, c], q[r, c]
        height = np.maximum(key[r0, c0][r, c], key[r1, c1][r, c])
        parts.append(pd.DataFrame({
            "a": np.minimum(p, q), "b": np.maximum(p, q), "height": height,
            "r": r, "c": c + c0.start,
        }))
    table = pd.concat(parts, ignore_index=True)
    if table.empty:
        return table
    lowest = table.groupby(
        ["a", "b", table["r"] // cell, table["c"] // cell])["height"].idxmin()
    return table.loc[lowest].reset_index(drop=True)


def _local_level(root_of_point, yx, z, units, where, k=5):
    """Median level of the unit's k points nearest to each position."""
    out = np.empty(len(units))
    for u in np.unique(units):
        mine, at = root_of_point == u, units == u
        n = min(k, int(mine.sum()))
        _, i = cKDTree(yx[mine]).query(where[at], k=n)
        out[at] = np.median(z[mine][i.reshape(-1, n)], axis=1)
    return out


def _merge_objects(contacts, n_objects, object_id, yx, z, pixel_size, tolerance):
    """Union of connected objects. Returns the representative of every object."""
    parent = np.arange(n_objects + 1)

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    if len(contacts):
        a, b = contacts["a"].to_numpy(), contacts["b"].to_numpy()
        height = contacts["height"].to_numpy()
        where = contacts[["r", "c"]].to_numpy() * pixel_size
        while True:
            root = np.array([find(i) for i in range(n_objects + 1)])
            apart = root[a] != root[b]
            if not apart.any():
                break
            of_point = root[object_id]
            lower = np.minimum(
                _local_level(of_point, yx, z, root[a[apart]], where[apart]),
                _local_level(of_point, yx, z, root[b[apart]], where[apart]))
            joined = height[apart] <= lower + tolerance
            if not joined.any():
                break
            for i, j in zip(a[apart][joined], b[apart][joined]):
                parent[find(i)] = find(j)
    return np.array([find(i) for i in range(n_objects + 1)])


def _replace_outliers(yx, z, k):
    """
    Same criterion as :func:`fimsens.grow.flood_lwse.filter_lwse_outliers`:
    a level outside [mean - 2 sd, mean + 3 sd] of its k nearest neighbours is
    replaced with their IDW estimate.
    """
    k = min(k, len(z) - 1)
    if k < 1:
        return z.copy()
    d, i = cKDTree(yx).query(yx, k=k + 1)
    d, near = np.where(d[:, 1:] == 0, 1e-10, d[:, 1:]), z[i[:, 1:]]
    mean, sd = near.mean(axis=1), near.std(axis=1)
    bad = (z < mean - 2 * sd) | (z > mean + 3 * sd)
    return np.where(bad, (near / d).sum(axis=1) / (1 / d).sum(axis=1), z)


def connected_units(
    dem: np.ndarray,
    objects: np.ndarray,
    points: pd.DataFrame,
    pixel_size=(1.0, 1.0),
    tolerance: float = 0.5,
    power: float = 3.0,
    k_neighbors: int = 5,
    replace_outliers: bool = True,
    max_points: Optional[int] = 12,
):
    """
    Partition flood objects into hydraulically connected units and interpolate
    the water surface separately in each.

    Parameters
    ----------
    dem : 2-D float32 array
        Ground elevation in metres, NaN where there is no data.
    objects : 2-D int array
        Labelled flood objects, 0 = background.
    points : DataFrame
        LWSE points with columns ``object_id`` (label in *objects*), ``row``,
        ``col`` (pixel indices, may be fractional) and ``level`` (metres).
    pixel_size : (float, float)
        Pixel height and width in metres.
    tolerance : float
        Height in metres by which a pass may exceed the lower of the two water
        levels and still count as connected. Default 0.5.
    power : float
        IDW distance-decay exponent. Default 3.0.
    k_neighbors : int
        Neighbours for outlier replacement within a unit. Default 5.
    replace_outliers : bool
        False interpolates the levels as given (after the cap).
    max_points : int or None
        Nearest points of the unit used at each pixel. Default 12. None (or 0)
        uses all points of the unit.

    Returns
    -------
    surface : 2-D float32 array
        Water-surface elevation; NaN where *dem* has no data.
    unit : 2-D int32 array
        Unit number of every pixel, -1 where *dem* has no data. Unit 0 is the
        main unit.
    points : DataFrame
        Copy of the input with ``unit``, ``spill`` (spill elevation of the
        object's depression, NaN if it lies in none), ``capped`` (0/1) and
        ``level_used``.
    """
    max_points = check_max_points(max_points)
    points = points.reset_index(drop=True).copy()
    object_id = points["object_id"].to_numpy().astype(np.int64)
    n_objects = int(objects.max())
    if len(points) == 0 or object_id.min() < 1 or object_id.max() > n_objects:
        raise ValueError("connected_units(): points must be non-empty and every "
                         "object_id must be a label present in `objects`.")
    dem = np.asarray(dem, dtype=np.float32)
    pixel_size = np.asarray(pixel_size, dtype=float)
    yx = points[["row", "col"]].to_numpy(dtype=float) * pixel_size
    z = points["level"].to_numpy(dtype=float)

    # 1. domains. Observed water is passable, so the key of a seed pixel never
    #    exceeds its object's level.
    top = np.full(n_objects + 1, np.nan)
    highest = points.groupby("object_id")["level"].max()
    top[highest.index] = highest.to_numpy()
    label = np.where(np.isfinite(top)[objects], objects, 0).astype(np.int32)
    with np.errstate(invalid="ignore"):
        key = np.where(label > 0, np.fmin(dem, top[objects]), np.inf).astype(np.float32)
    _rise(dem, key, label)

    # 2. units, numbered by decreasing seed area
    root = _merge_objects(_contacts(label, key), n_objects, object_id, yx, z,
                          pixel_size, tolerance)
    del key
    area = np.bincount(objects.ravel(), minlength=n_objects + 1)
    used = np.unique(object_id)
    roots, inverse = np.unique(root[used], return_inverse=True)
    unit_area = np.bincount(inverse, weights=area[used])
    rank = np.empty(len(roots), dtype=np.int32)
    rank[np.argsort(-unit_area, kind="stable")] = np.arange(len(roots))
    unit_of_object = np.full(n_objects + 1, -1, dtype=np.int32)
    unit_of_object[used] = rank[inverse]
    unit_of_point = unit_of_object[object_id]
    points["unit"] = unit_of_point

    # 3. cap at the spill elevation of closed depressions
    spill = _spill_elevation(dem)
    ground = np.where(np.isnan(dem), np.inf, dem)
    low = tuple(np.array(ndimage.minimum_position(ground, objects, used)).T)
    spill_of = np.full(n_objects + 1, np.nan)
    closed = spill[low] - ground[low] > MIN_DEPRESSION_M
    spill_of[used[closed]] = spill[low][closed]
    del spill, ground
    points["spill"] = spill_of[object_id]
    capped = (unit_of_point != 0) & (z > points["spill"].to_numpy())
    points["capped"] = capped.astype(int)
    level = np.where(capped, points["spill"], z)

    # 4. surface
    order = np.argsort(unit_of_point, kind="stable")
    count = np.bincount(unit_of_point)
    start = np.r_[0, np.cumsum(count)[:-1]]
    level = level[order]
    if replace_outliers:
        for s, n in zip(start, count):
            part = order[s:s + n]
            level[s:s + n] = _replace_outliers(yx[part], level[s:s + n], k_neighbors)
    points.loc[order, "level_used"] = level
    unit = unit_of_object[label]
    unit[np.isnan(dem)] = -1
    surface = idw_by_unit(unit, start, count, yx[order], level, pixel_size, power, max_points)
    return surface, unit, points
