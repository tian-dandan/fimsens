"""
flood_rules.py
--------------
Which mapped water bodies can the river flood explain?

Every water object is judged as a whole, by rules that run in a fixed order. An
object leaves at the first rule that applies.

    1. Size            Too few boundary pixels to estimate a water level: "small".
                       Small objects skip rules 2 and 3.
    2. Storage         The water fits in the depression it lies in -> STORAGE.
    3. Seeds           The few largest remaining objects -> SEED.
    4. Required rise   The flood would have to rise too far to reach it -> TOO_HIGH.
    5. River system    It drains to a river without confirmed flood -> OTHER_SYSTEM.
    6. What is left    Large objects -> FLOOD. Small objects -> LOW_CONFIDENCE if the
                       flood reaches them at its present level (required rise <= 0),
                       otherwise SMALL_UNCONFIRMED.

The flood map holds SEED, FLOOD and LOW_CONFIDENCE. The water map holds STORAGE as
well. The other classes are not water of this flood, but stay visible in the class map.

Use :func:`filter_flood_map` for files and :func:`classify_objects` for arrays.
"""

from __future__ import annotations

import os
from collections import defaultdict

import numpy as np
import pandas as pd
import rasterio
from rasterio.features import rasterize
from rasterio.warp import Resampling, reproject
from scipy import ndimage as ndi
from scipy.signal import find_peaks
from scipy.spatial import cKDTree
from scipy.stats import gaussian_kde
from skimage.morphology import reconstruction
from skimage.segmentation import watershed
from sklearn.cluster import KMeans

from .reference_builder import extract_boundary_segments

SEED, FLOOD, LOW_CONFIDENCE, STORAGE, OTHER_SYSTEM, TOO_HIGH, SMALL_UNCONFIRMED = range(1, 8)
CLASS_NAMES = {
    SEED: "seed (large flood)",
    FLOOD: "flood",
    LOW_CONFIDENCE: "small, low confidence",
    STORAGE: "depression water",
    OTHER_SYSTEM: "other river system, undetermined",
    TOO_HIGH: "removed: flood cannot reach it",
    SMALL_UNCONFIRMED: "small, unconfirmed",
}
FLOOD_CLASSES = (SEED, FLOOD, LOW_CONFIDENCE)
WATER_CLASSES = FLOOD_CLASSES + (STORAGE,)
ASIDE_CLASSES = (STORAGE, OTHER_SYSTEM, SMALL_UNCONFIRMED)     # not flood, not removed

FOUR = ndi.generate_binary_structure(2, 1)
EIGHT = np.ones((3, 3), bool)
WALL = 1e6      # elevation given to DEM gaps, so that no flow path crosses them


# ── Input ───────────────────────────────────────────────────────────────────
def label_objects(water, smooth=False):
    """Label a 0/1 water map: 4-connected, holes are not filled.

    ``smooth`` applies one opening and one closing first. It also removes narrow water.
    """
    water = np.asarray(water) == 1
    if smooth:
        water = ndi.binary_closing(ndi.binary_opening(water, EIGHT), EIGHT)
    return ndi.label(water, FOUR)[0].astype(np.int32)


def read_dem(path, like):
    """DEM on the grid of the open raster ``like``; gaps are NaN."""
    out = np.full((like.height, like.width), np.nan, np.float32)
    with rasterio.open(path) as src:
        coarser = src.res[0] > 1.5 * like.res[0]
        same = abs(src.res[0] - like.res[0]) < 1e-6 and src.bounds == like.bounds
        method = Resampling.nearest if same and not coarser else Resampling.bilinear
        reproject(src.read(1).astype(np.float32), out, src_transform=src.transform,
                  src_crs=src.crs, src_nodata=src.nodata, dst_transform=like.transform,
                  dst_crs=like.crs, dst_nodata=np.nan, resampling=method)
    out[(out < -500) | (out > 9000)] = np.nan
    return out


# ── Water level of one boundary ─────────────────────────────────────────────
def boundary_level(elevations, n_std=1.0, min_prominence=0.1, max_values=4000):
    """Highest significant peak of the boundary elevations (Gaussian KDE), plus
    ``n_std`` standard deviations.

    A peak is significant if its prominence is at least ``min_prominence`` of the
    highest density. The standard deviation is that of the elevations that belong to
    the peak, i.e. those above the density minimum below it. 0 gives the peak alone.
    """
    v = np.asarray(elevations, float)
    v = v[np.isfinite(v)]
    if len(v) == 0:
        return np.nan
    if len(v) < 5 or np.ptp(v) < 1e-3:
        return float(v.mean())
    if len(v) > max_values:
        v = v[::len(v) // max_values + 1]
    x = np.linspace(v.min(), v.max(), 300)
    density = gaussian_kde(v)(x)
    peaks, _ = find_peaks(np.r_[0, density, 0], prominence=min_prominence * density.max())
    top = peaks.max() - 1 if len(peaks) else density.argmax()
    if n_std == 0:
        return float(x[top])
    valleys, _ = find_peaks(-density[:top + 1])
    lower = x[valleys[-1]] if len(valleys) else -np.inf
    return float(x[top] + n_std * v[v > lower].std())


def idw(points, values, targets, k=5, power=2):
    """Inverse-distance interpolation from the nearest ``k`` points."""
    dist, idx = cKDTree(points).query(targets, k=list(range(1, min(k, len(points)) + 1)))
    w = 1 / np.maximum(dist, 1) ** power
    return (w * values[idx]).sum(1) / w.sum(1)


# ── Object attributes ───────────────────────────────────────────────────────
def object_attributes(objects, dem, pixel_area, dem_smoothing=1.5, min_depression_px=50,
                      n_std=1.0):
    """One row per object: size, centre, boundary, water level, depression storage."""
    area = np.bincount(objects.ravel())
    ids = np.flatnonzero(area[1:]) + 1
    table = pd.DataFrame(index=pd.Index(ids, name="ID"))
    table["area_px"] = area[ids]
    table["area_km2"] = area[ids] * pixel_area / 1e6
    centre = np.array(ndi.center_of_mass(objects > 0, objects, ids))
    table["row"], table["col"] = centre[:, 0], centre[:, 1]

    # boundary pixels: a neighbour above, below, left or right is not the same object
    edge = np.zeros(objects.shape, bool)
    down, right = objects[1:] != objects[:-1], objects[:, 1:] != objects[:, :-1]
    edge[1:] |= down; edge[:-1] |= down
    edge[:, 1:] |= right; edge[:, :-1] |= right
    where = np.flatnonzero(edge & (objects > 0))
    owner = objects.ravel()[where]
    order = np.argsort(owner, kind="stable")
    owner, elev = owner[order], dem.ravel()[where[order]]
    present, start = np.unique(owner, return_index=True)
    table["boundary_px"] = 0
    table.loc[present, "boundary_px"] = np.diff(np.r_[start, len(owner)])
    table["level"] = np.nan
    # The peak alone (n_std=0) gives too little water, and real flood would then pass for
    # depression water in rule 2.
    table.loc[present, "level"] = [boundary_level(v, n_std) for v in np.split(elev, start[1:])]

    # depressions of the smoothed DEM: filled surface minus surface
    gap = ~np.isfinite(dem)
    surface = np.where(gap, np.nanmedian(dem), dem).astype(np.float64)
    if dem_smoothing > 0:
        surface = ndi.gaussian_filter(surface, dem_smoothing)
    start_level = np.full_like(surface, surface.max())
    border = np.zeros_like(gap)
    border[[0, -1], :] = border[:, [0, -1]] = True
    start_level[border] = surface[border]
    depth = reconstruction(start_level, surface, method="erosion", footprint=EIGHT) - surface
    depth[gap | (depth < 1e-6)] = 0
    parts, _ = ndi.label(depth > 0, FOUR)
    big = np.bincount(parts.ravel()) >= min_depression_px
    big[0] = False
    bottom = big[parts] & (depth == ndi.maximum_filter(depth, footprint=EIGHT))

    n = area.size
    flat = objects.ravel()
    table["has_pit"] = np.bincount(flat, bottom.ravel(), n)[ids] > 0
    table["storage_m3"] = np.bincount(flat, depth.ravel(), n)[ids] * pixel_area
    level = np.full(n, np.nan)
    level[ids] = table["level"]
    water_depth = np.nan_to_num(np.maximum(level[flat] - dem.ravel(), 0))
    table["water_m3"] = np.bincount(flat, water_depth, n)[ids] * pixel_area
    return table


# ── Reference surface and required rise ─────────────────────────────────────
def follows_trend(points, levels, cut=2.0):
    """True for the levels that follow the fall of the flood surface along the valley.

    The trend is a plane through all levels, fitted by least absolute deviations, so
    that outliers have little pull. A boundary that runs inside the river channel gives
    the normal river level, far below the flood. Such points lie on one side only, so
    the spread is taken from the points above the trend: 1.4826 times their median
    distance. Levels more than ``cut`` spreads from the trend are False.
    """
    if len(levels) < 6:                       # too few to tell a trend
        return np.ones(len(levels), bool)
    x = (points - points.mean(0)) / 1000
    x = np.c_[np.ones(len(x)), x]
    w = np.ones(len(levels))
    for _ in range(100):                      # iteratively reweighted least squares
        root = np.sqrt(w)
        plane = np.linalg.lstsq(x * root[:, None], levels * root, rcond=None)[0]
        off = levels - x @ plane
        w = 1 / np.maximum(np.abs(off), 0.05)
    above = off[off > 0]
    if len(above) == 0:
        return np.ones(len(levels), bool)
    return np.abs(off) <= cut * max(1.4826 * np.median(above), 0.05)


def reference_levels(objects, seeds, dem, segment_px=200, min_segment_px=20, n_std=1.0,
                     level_cut=2.0):
    """Water levels along the boundaries of the seeds.

    Levels that do not follow the trend along the valley are dropped
    (``follows_trend``). Returns the points (col, row), their levels and sigma: the
    standard deviation of level minus the level predicted from the other points.
    """
    seg = extract_boundary_segments(np.where(np.isin(objects, seeds), objects, 0),
                                    n_points=segment_px, min_pixels=min_segment_px)
    seg["z"] = dem[seg["row"], seg["col"]]
    rows = [(g["col"].mean(), g["row"].mean(), boundary_level(g["z"], n_std))
            for _, g in seg.groupby(["object_id", "contour_id", "segment_id"])
            if len(g) >= min_segment_px]
    pts = np.array(rows, float).reshape(-1, 3)
    pts = pts[np.isfinite(pts[:, 2])]
    if len(pts) < 3:
        raise ValueError("Fewer than 3 water levels on the largest water bodies; the flood level "
                         "cannot be estimated.")
    pts = pts[follows_trend(pts[:, :2], pts[:, 2], level_cut)]
    xy, z = pts[:, :2], pts[:, 2]
    keep = np.arange(len(z))
    diff = np.array([z[i] - idw(xy[keep != i], z[keep != i], xy[i:i + 1])[0] for i in keep])
    return xy, z, float(diff.std())


def lowest_pass(dem, sources):
    """For every pixel, the highest ground on the easiest path from ``sources``."""
    ground = np.where(np.isfinite(dem), dem, WALL).astype(np.float64)
    start = np.full_like(ground, WALL)
    start[sources] = ground[sources]
    return reconstruction(start, ground, method="erosion", footprint=EIGHT)


# ── River systems ───────────────────────────────────────────────────────────
def load_rivers(path, crs, drop_canals=True):
    """River lines from any vector file, in ``crs``, as a list of coordinate arrays.

    With an NHD ``FType`` column, canals and pipelines are dropped: they can link
    rivers that are separate by nature.
    """
    import geopandas as gpd
    lines = gpd.read_file(path).to_crs(crs)
    ftype = next((c for c in lines.columns if c.lower() == "ftype"), None)
    if drop_canals and ftype is not None:
        lines = lines[lines[ftype].isin([460, 558, 334])]     # stream, path in water, connector
    parts = lines.geometry.explode(index_parts=False)
    return [np.array([p[:2] for p in g.coords]) for g in parts if g is not None]


def clip_rivers(lines, shape, transform, margin):
    """Lines that come within ``margin`` map units of the study area.

    Far downstream, separate rivers meet or are linked along the coast. Following the
    network that far would put everything in one system.
    """
    left, top = transform * (0, 0)
    right, bottom = transform * (shape[1], shape[0])

    def near(line):
        lo, hi = line.min(0), line.max(0)
        return (hi[0] > left - margin and lo[0] < right + margin
                and hi[1] > bottom - margin and lo[1] < top + margin)
    return [line for line in lines if near(line)]


def line_systems(lines, seed_mask, transform, directed=True, snap=300):
    """1 = same river system as the confirmed flood, 2 = another system, 0 = unknown.

    A line is in the flood's system if it touches a seed, lies downstream of one, or
    flows into such a line. It is in another system if it leaves the study area
    without doing so. Lines that end inside the study area are unknown and not used.

    ``directed``: lines are drawn downstream (NHD). If not (SWORD), all lines that
    connect within ``snap`` map units form one system.
    """
    height, width = seed_mask.shape
    inverse, step = ~transform, abs(transform.a)

    def on_seed(line):
        n = np.maximum(1, np.hypot(*np.diff(line, axis=0).T) // step).astype(int)
        pts = np.concatenate([a + (b - a) * np.linspace(0, 1, m + 1)[:, None]
                              for a, b, m in zip(line[:-1], line[1:], n)])
        col, row = (np.floor(v).astype(int) for v in inverse * (pts[:, 0], pts[:, 1]))
        ok = (col >= 0) & (row >= 0) & (col < width) & (row < height)
        return seed_mask[row[ok], col[ok]].any()

    touches = np.array([on_seed(line) for line in lines])

    if not directed:
        ends = np.array([p for line in lines for p in (line[0], line[-1])])
        group = np.arange(len(lines))

        def root(i):
            while group[i] != i:
                i = group[i]
            return i
        for a, b in cKDTree(ends).query_pairs(snap):
            group[root(a // 2)] = root(b // 2)
        roots = np.array([root(i) for i in range(len(lines))])
        return np.where(np.isin(roots, roots[touches]), 1, 2)

    def node(p):
        return round(p[0]), round(p[1])

    def spread(todo, neighbours, value):
        while todo:
            for j in neighbours[todo.pop()]:
                if system[j] == 0:
                    system[j] = value
                    todo.append(j)

    starts = defaultdict(list)
    for i, line in enumerate(lines):
        starts[node(line[0])].append(i)
    below = [starts.get(node(line[-1]), []) for line in lines]
    above = [[] for _ in lines]
    for i, following in enumerate(below):
        for j in following:
            above[j].append(i)

    system = np.where(touches, 1, 0)
    spread(list(np.flatnonzero(system == 1)), below, 1)     # downstream of the flood
    spread(list(np.flatnonzero(system == 1)), above, 1)     # everything that flows into it
    left, top = transform * (0, 0)
    right, bottom = transform * (width, height)
    exits = [i for i, line in enumerate(lines) if system[i] == 0 and not below[i]
             and not (left < line[-1][0] < right and bottom < line[-1][1] < top)]
    system[exits] = 2
    spread(exits, above, 2)
    return system


def pixel_systems(lines, system, dem, transform):
    """River system of every pixel: that of the river reached with the lowest rise."""
    markers = np.zeros(dem.shape, np.int32)
    for value in (2, 1):
        shapes = [({"type": "LineString", "coordinates": line.tolist()}, 1)
                  for line, s in zip(lines, system) if s == value]
        if shapes:
            markers[rasterize(shapes, dem.shape, transform=transform, all_touched=True) > 0] = value
    if not markers.any():
        return markers
    return watershed(np.where(np.isfinite(dem), dem, WALL), markers, connectivity=2)


# ── The rules ───────────────────────────────────────────────────────────────
def classify_objects(objects, dem, transform, rivers=None, directed=True, min_boundary=30,
                     k_sigma=3.0, river_margin=10_000, attributes=None, n_std=1.0,
                     level_cut=2.0):
    """
    Run all rules.

    Parameters
    ----------
    objects : int array       Labelled water objects, 0 = background (:func:`label_objects`).
    dem : float array         Elevation in metres on the same grid (:func:`read_dem`).
    transform : Affine        Of that grid. The projection must be in metres.
    rivers : list of arrays   River lines (:func:`load_rivers`), reaching at least
                              ``river_margin`` beyond the study area. None skips rule 5.
    directed : bool           True for NHD (drawn downstream), False for SWORD.
    min_boundary : int        Objects with fewer boundary pixels are "small".
    k_sigma : float           Rule 4 removes objects with required rise > k_sigma * sigma.
    river_margin : float      Rule 5 follows the rivers this far (m) beyond the study
                              area. Rivers that meet farther away count as separate.
    attributes : DataFrame    Result of ``object_attributes``, to save time on reruns.
                              Compute it with the same ``n_std``.
    n_std : float             All water levels are the highest elevation peak of the
                              boundary plus this many standard deviations. 0: peak alone.
    level_cut : float         Seed levels more than this many spreads off the trend along
                              the valley are not used for the reference surface.

    Returns
    -------
    table : DataFrame   One row per object, with ``rise_m``, ``system`` and ``cls``.
    info : dict         ``sigma_m``, ``max_rise_m``, ``n_seeds``, ``n_levels``.
    """
    objects = np.maximum(objects, 0)          # negative IDs mark invalid pixels
    if attributes is None:
        attributes = object_attributes(objects, dem, abs(transform.a * transform.e), n_std=n_std)
    t = attributes.copy()
    ids = t.index.values

    # 1. size
    t["small"] = t["boundary_px"] < min_boundary
    # 2. storage
    storage = ~t["small"] & t["has_pit"] & (t["water_m3"] <= t["storage_m3"])
    # 3. seeds: log(1 + area in km2), so that only the very large objects stand out
    rest = t.index[~t["small"] & ~storage]
    if len(rest) == 0:
        raise ValueError(f"No object with at least {min_boundary} boundary pixels is left to "
                         "start from. Check the flood map, or lower min_boundary.")
    size = np.log1p(t.loc[rest, "area_km2"].values).reshape(-1, 1)
    if len(np.unique(size)) < 2:
        seeds = rest
    else:
        km = KMeans(n_clusters=2, n_init=20, random_state=42).fit(size)
        seeds = rest[km.labels_ == km.cluster_centers_.argmax()]
    seed_mask = np.isin(objects, seeds)

    # 4. required rise: lowest pass on the way from the seeds, minus the local flood level
    xy, z, sigma = reference_levels(objects, seeds, dem, n_std=n_std, level_cut=level_cut)
    t["flood_level"] = idw(xy, z, t[["col", "row"]].values)
    t["rise_m"] = ndi.minimum(lowest_pass(dem, seed_mask), objects, ids) - t["flood_level"]

    # 5. river system of most pixels of the object
    t["system"] = 1
    if rivers:
        rivers = clip_rivers(rivers, dem.shape, transform, river_margin)
    if rivers:
        system = line_systems(rivers, seed_mask, transform, directed)
        pixels = pixel_systems(rivers, system, dem, transform)
        n = int(objects.max()) + 1
        count = [np.bincount(objects[pixels == s], minlength=n)[ids] for s in (1, 2)]
        t.loc[count[1] > count[0], "system"] = 2

    t["cls"] = np.select(
        [t.index.isin(seeds), storage, t["rise_m"] > k_sigma * sigma, t["system"] == 2,
         t["small"] & (t["rise_m"] <= 0), t["small"]],
        [SEED, STORAGE, TOO_HIGH, OTHER_SYSTEM, LOW_CONFIDENCE, SMALL_UNCONFIRMED], FLOOD)
    return t, dict(sigma_m=sigma, max_rise_m=k_sigma * sigma, n_seeds=len(seeds), n_levels=len(z))


def class_map(objects, table):
    """Raster of the classes; 0 = no water."""
    objects = np.maximum(objects, 0)
    lookup = np.zeros(int(objects.max()) + 1, np.uint8)
    lookup[table.index.values] = table["cls"].values
    return lookup[objects]


def flood_map(classes):
    """0/1 flood map: SEED, FLOOD and LOW_CONFIDENCE."""
    return np.isin(classes, FLOOD_CLASSES).astype(np.uint8)


def water_map(classes):
    """0/1 water map: the flood map plus depression water."""
    return np.isin(classes, WATER_CLASSES).astype(np.uint8)


# ── Files in, files out ─────────────────────────────────────────────────────
def filter_flood_map(flood_path, dem_path, output_dir, rivers_path=None, directed=True,
                     smooth=False, **settings):
    """
    Filter a flood map and write the result.

    Parameters
    ----------
    flood_path : str
        Flood map, 1 = water. The projection must be in metres.
    dem_path : str
        Elevation in metres. It is put on the grid of the flood map.
    output_dir : str
        Folder for the results; created if absent.
    rivers_path : str, optional
        River lines (any vector file) that reach at least 10 km beyond the study area.
        None skips rule 5.
    directed : bool
        True if the lines are drawn downstream (NHD), False if not (SWORD).
    smooth : bool
        One opening and one closing before labelling. It also removes narrow water.
    **settings
        ``min_boundary``, ``k_sigma``, ``n_std``, ``level_cut`` and ``river_margin`` of
        :func:`classify_objects`.

    Returns
    -------
    table : DataFrame
        One row per object, as in ``flood_objects.csv``.
    info : dict
        ``sigma_m``, ``max_rise_m``, ``n_seeds``, ``n_levels``.

    Notes
    -----
    Files written: ``flood_classes.tif`` (classes 1-7, 0 = no water),
    ``flood_filtered.tif`` (0/1, input for Stage 4), ``water_filtered.tif`` (0/1, with
    depression water) and ``flood_objects.csv``. No-data is 255 in all three rasters.
    """
    with rasterio.open(flood_path) as src:
        if src.crs is None or not src.crs.is_projected:
            raise ValueError("The flood map needs a projection in metres, such as UTM.")
        water, profile, transform = src.read(1), src.profile, src.transform
        valid = src.read_masks(1) > 0
        dem = read_dem(dem_path, src)
        rivers = load_rivers(rivers_path, src.crs) if rivers_path else None
    if not np.isfinite(dem).any():
        raise ValueError("The DEM does not cover the flood map.")

    objects = label_objects((water == 1) & valid, smooth)
    table, info = classify_objects(objects, dem, transform, rivers, directed, **settings)
    table["class_name"] = table["cls"].map(CLASS_NAMES)
    table["x"], table["y"] = transform * (table["col"].values + 0.5, table["row"].values + 0.5)

    os.makedirs(output_dir, exist_ok=True)
    classes = class_map(objects, table)
    profile.update(driver="GTiff", dtype="uint8", count=1, nodata=255, compress="lzw")
    for name, data in (("flood_classes.tif", classes), ("flood_filtered.tif", flood_map(classes)),
                       ("water_filtered.tif", water_map(classes))):
        data = np.where(valid, data, 255).astype(np.uint8)
        with rasterio.open(os.path.join(output_dir, name), "w", **profile) as dst:
            dst.write(data, 1)
    table.round(6).to_csv(os.path.join(output_dir, "flood_objects.csv"))

    print(f"[filter_flood_map] {info['n_seeds']} seeds, {info['n_levels']} water levels, "
          f"largest accepted rise {info['max_rise_m']:.2f} m"
          + ("" if rivers else "; no rivers given, rule 5 skipped"))
    for value, part in table.groupby("cls"):
        print(f"  {value} {CLASS_NAMES[value]:<34}{len(part):>7} objects {part['area_km2'].sum():>9.2f} km2")
    return table, info
