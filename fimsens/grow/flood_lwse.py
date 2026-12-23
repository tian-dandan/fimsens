"""
flood_lwse.py
-------------
Compute Local Water Surface Elevation (LWSE) from flood object boundaries.

Pipeline
--------
1. flood_mask                – binary map, morphologically closed
2. extract_boundary_segments – ordered contour pixels, split at every n_points
3. sample_dem_at_boundary    – look up DEM elevation at each boundary pixel
4. compute_segment_lwse      – LWSE (KDE peak, optionally + std) per segment
5. filter_lwse_outliers      – flag and exclude outliers
6. generate_lwse_layers      – convenience wrapper (main entry point)
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point

import cv2
import rasterio
from scipy import ndimage
from scipy.spatial import cKDTree
from scipy.stats import gaussian_kde
from scipy.signal import find_peaks
from skimage.measure import label as sk_label
from skimage.morphology import remove_small_objects


# ---------------------------------------------------------------------------
# Step 1 – Flood mask
# ---------------------------------------------------------------------------

def flood_mask(flood: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """
    Morphological closing (3 x 3, once) of a boolean flood map. Pixels that are
    not *valid* (no-data) stay out. generate_lwse_layers() and idw2Flood1() both
    use it, so the LWSE points and the growth start from the same objects.
    """
    closed = cv2.morphologyEx((flood & valid).astype(np.uint8), cv2.MORPH_CLOSE,
                              np.ones((3, 3), np.uint8))
    return (closed > 0) & valid


# ---------------------------------------------------------------------------
# Step 2 – Extract ordered boundary pixels and split into segments
# ---------------------------------------------------------------------------

def extract_boundary_segments(
    label_raster: np.ndarray,
    n_points: int = 200,
    min_pixels: int = 20,
) -> pd.DataFrame:
    """
    Extract ordered contour pixels for each labeled object, edges of interior
    holes included, and split them into sequential segments of ``n_points``
    pixels.

    The edge of a hole shorter than ``n_points`` is too short for an estimate of
    its own. Its pixels join the nearest segment of the same object.

    Parameters
    ----------
    label_raster : ndarray
        Integer-labeled raster (background = 0).
    n_points : int
        Pixels per segment (default 200).
    min_pixels : int
        Skip objects with fewer pixels, or a shorter outer contour, than this.

    Returns
    -------
    DataFrame with columns:
        object_id, contour_id, seq, col, row, segment_id
    """
    parts = []
    for obj_id, window in enumerate(ndimage.find_objects(label_raster), start=1):
        if window is None:
            continue
        in_object = label_raster[window] == obj_id
        if in_object.sum() < min_pixels:
            continue
        contours, hierarchy = cv2.findContours(
            np.pad(in_object, 1).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        contours = [c[:, 0, :] - 1 for c in contours]
        is_hole = hierarchy[0][:, 3] >= 0

        own, short = [], []
        for c_id, pts in enumerate(contours):
            if is_hole[c_id] and len(pts) < n_points:
                short.append(pts)
            elif len(pts) >= min_pixels:
                own.append((np.full(len(pts), c_id), np.arange(len(pts)) // n_points, pts))
        if not own:
            continue
        contour, segment, xy = (np.concatenate(x) for x in zip(*own))
        if short:
            tree = cKDTree(xy)
            for pts in short:
                distance, nearest = tree.query(pts)
                target = nearest[np.argmin(distance)]
                contour = np.r_[contour, np.full(len(pts), contour[target])]
                segment = np.r_[segment, np.full(len(pts), segment[target])]
            xy = np.concatenate([xy, *short])
        parts.append(pd.DataFrame({
            "object_id": obj_id, "contour_id": contour, "segment_id": segment,
            "col": xy[:, 0] + window[1].start, "row": xy[:, 1] + window[0].start,
        }))

    columns = ["object_id", "contour_id", "seq", "col", "row", "segment_id"]
    if not parts:
        return pd.DataFrame(columns=columns)
    df = pd.concat(parts, ignore_index=True)
    df = df.sort_values(["object_id", "contour_id", "segment_id"], kind="stable")
    df["seq"] = df.groupby(["object_id", "contour_id"]).cumcount()
    return df[columns].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Step 3 – Sample DEM elevation at boundary pixels
# ---------------------------------------------------------------------------

def sample_dem_at_boundary(
    segments_df: pd.DataFrame,
    dem_path: str,
    obj_transform: rasterio.transform.Affine,
) -> pd.DataFrame:
    """
    Add geographic coordinates and DEM-sampled elevation to each boundary pixel.

    Parameters
    ----------
    segments_df : DataFrame
        Output of :func:`extract_boundary_segments`.
    dem_path : str
        Path to DEM raster (must share CRS with the label raster).
    obj_transform : Affine
        Affine transform of the label raster (col/row → x/y).

    Returns
    -------
    DataFrame with added columns: x, y, Elev
    """
    df = segments_df.copy()

    t = obj_transform
    df["x"] = t.c + df["col"] * t.a + df["row"] * t.b
    df["y"] = t.f + df["col"] * t.d + df["row"] * t.e

    with rasterio.open(dem_path) as dem_src:
        dem_data = dem_src.read(1).astype(float)
        inv_t = ~dem_src.transform
        h, w = dem_data.shape
        nodata = dem_src.nodata

        def _sample(x: float, y: float) -> float:
            px, py = inv_t * (x, y)
            px, py = int(px), int(py)
            if 0 <= px < w and 0 <= py < h:
                v = dem_data[py, px]
                return float(np.nan if (nodata is not None and v == nodata) else v)
            return float(np.nan)

        df["Elev"] = [_sample(x, y) for x, y in zip(df["x"], df["y"])]

    return df


# ---------------------------------------------------------------------------
# Step 4 – Compute LWSE per segment using KDE
# ---------------------------------------------------------------------------

def _compute_lwse(values: np.ndarray, add_std: float) -> float:
    """
    Elevation of the highest significant KDE peak (Scott's rule). A peak is
    significant if its prominence is at least 10 % of the density maximum.

    ``add_std`` is the number of standard deviations to add (True = 1, False = 0).
    They are taken from the elevations belonging to that peak: those above the
    density minimum that separates it from the next lower significant peak, or
    all of them if there is only one peak.
    """
    z = values[~np.isnan(values)]
    if len(z) == 0:
        return float("nan")
    if len(z) < 5 or np.ptp(z) < 1e-6:
        return float(z.mean())

    kde = gaussian_kde(z)
    h = float(np.sqrt(kde.covariance[0, 0]))
    # extend past the data, so that a peak at either end is still a maximum
    lo, hi = z.min() - 4 * h, z.max() + 4 * h
    grid = np.linspace(lo, hi, int(np.clip((hi - lo) / h * 20, 400, 5000)))
    density = kde(grid)
    peaks, _ = find_peaks(density, prominence=0.10 * density.max())
    level = grid[peaks[-1]]
    if add_std:
        if len(peaks) > 1:
            valley = peaks[-2] + np.argmin(density[peaks[-2]:peaks[-1]])
            z = z[z > grid[valley]]
        level += add_std * z.std()
    return float(level)


def compute_segment_lwse(segments_df: pd.DataFrame, pixel_size=(0.0, 0.0),
                         add_std: bool = True) -> pd.DataFrame:
    """
    Aggregate boundary pixels into one centroid row per
    (object_id, contour_id, segment_id), computing LWSE for each.

    ``pixel_size`` is the signed (x, y) pixel size of the label raster; half of
    it moves ``seed_x`` / ``seed_y`` from the pixel corner to its centre.
    ``add_std`` adds the standard deviation of the peak's elevations to LWSE.

    Returns
    -------
    DataFrame with columns:
        object_id, contour_id, segment_id, x, y, col, row, seed_x, seed_y, LWSE

    ``seed_x`` / ``seed_y`` is the centre of the segment's middle boundary
    pixel. A centroid can fall outside its own flood object; this position
    never does, and :func:`fimsens.grow.idw2Flood1` uses it to find the object.
    """
    records = []
    for (obj_id, c_id, seg_id), grp in segments_df.groupby(
        ["object_id", "contour_id", "segment_id"]
    ):
        elevs = grp["Elev"].values
        lwse = _compute_lwse(elevs, add_std)
        if np.isnan(lwse):
            continue
        middle = grp.iloc[len(grp) // 2]
        records.append(
            {
                "object_id": int(obj_id),
                "contour_id": int(c_id),
                "segment_id": int(seg_id),
                "x": float(grp["x"].mean()),
                "y": float(grp["y"].mean()),
                "col": float(grp["col"].mean()),
                "row": float(grp["row"].mean()),
                "seed_x": float(middle["x"]) + pixel_size[0] / 2,
                "seed_y": float(middle["y"]) + pixel_size[1] / 2,
                "LWSE": lwse,
            }
        )
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# Step 5 – Exclude LWSE outliers
# ---------------------------------------------------------------------------

def find_outliers(xy: np.ndarray, z: np.ndarray, k: int, group=None) -> np.ndarray:
    """
    Outliers among water levels, judged as in fimsens.filter (Rule 3).

    delta is a point's level minus the mean level of its k nearest neighbours.
    A point is an outlier if its delta lies outside mean ± 2 sd of ALL deltas.

    With *group* (one integer per point), neighbours come from the point's own
    group only; the mean and sd are still those of all groups together. Groups
    of k points or fewer have too few neighbours: they are not judged.
    """
    group = np.zeros(len(z), dtype=int) if group is None else np.asarray(group)
    delta = np.full(len(z), np.nan)
    for g in np.unique(group):
        mine = np.flatnonzero(group == g)
        n = len(mine)
        if k < 1 or n <= k:
            continue
        _, i = cKDTree(xy[mine]).query(xy[mine], k=k + 1)
        # drop the point itself, which is not always first when points coincide
        itself = i == np.arange(n)[:, None]
        itself[~itself.any(axis=1), -1] = True
        delta[mine] = z[mine] - z[mine][i[~itself].reshape(n, k)].mean(axis=1)
    judged = np.isfinite(delta)
    if not judged.any():
        return judged
    centre, sd = delta[judged].mean(), delta[judged].std()
    outlier = judged & (np.abs(np.where(judged, delta, centre) - centre) > 2 * sd + 1e-6)
    for g in np.unique(group[outlier]):              # never empty a group
        mine = group == g
        if outlier[mine].all():
            outlier[mine] = False
    return outlier


def filter_lwse_outliers(cent_df: pd.DataFrame, k_neighbors: int) -> pd.DataFrame:
    """
    Add ``outlier`` (0/1, see :func:`find_outliers`) and ``LWSE_new``: LWSE, or
    no value where the point is an outlier.
    """
    df = cent_df.copy().reset_index(drop=True)
    outlier = find_outliers(df[["x", "y"]].to_numpy(), df["LWSE"].to_numpy(), k_neighbors)
    df["outlier"] = outlier.astype(int)
    df["LWSE_new"] = df["LWSE"].where(~outlier)
    return df


# ---------------------------------------------------------------------------
# Main pipeline – convenience wrapper
# ---------------------------------------------------------------------------

def generate_lwse_layers(
    input_image: str,
    dem_path: str,
    output_boundary_path: str,
    output_centroid_path: str,
    n_points: int = 200,
    min_pixels: int = 20,
    k_neighbors: int = 5,
    add_std: bool = True,
) -> None:
    """
    End-to-end pipeline: binary flood raster + DEM →
        boundary shapefile (pixels + elevation) and
        centroid shapefile (segment centroids + LWSE / LWSE_new).

    .. note::
       The parameter order changed on 2026-08-18: the two output paths moved
       ahead of n_points / min_pixels / k_neighbors so the latter three could
       take defaults (Python requires defaulted parameters to come last).
       Call this function with KEYWORD arguments. Positional callers written
       against the old order will pass an int where a path is expected.

    Parameters
    ----------
    input_image : str
        Binary flood raster (flood = 1, background = 0).
        Closing (3 x 3) and 4-connected labeling are applied internally.
    dem_path : str
        DEM raster in the same CRS as the label raster.
    output_boundary_path : str
        Output shapefile — boundary pixels with elevation.
    output_centroid_path : str
        Output shapefile — segment centroids with LWSE, outlier (0/1, judged
        among all points), LWSE_new (LWSE without the outliers) and
        seed_x / seed_y (a position on the flood object itself).
    n_points : int
        Boundary pixels per segment. Default 200. Lower to 100 for finer
        spatial resolution on large flood objects; raise to 500 for smoother
        estimates and fewer segments.
    min_pixels : int
        Skip objects with fewer pixels, or a shorter outer contour, than this.
        Default 20; raise to 50 if small objects give noisy LWSE estimates.
    k_neighbors : int
        Neighbours an LWSE point is compared with. It is an outlier if its
        difference from their mean lies outside mean ± 2 standard deviations of
        the differences of all points. Default 5.
    add_std : bool
        LWSE is the highest significant peak of the boundary elevations. True
        (default) adds the standard deviation of the elevations of that peak;
        False uses the peak alone.
    """
    for _name, _val in (("output_boundary_path", output_boundary_path),
                        ("output_centroid_path", output_centroid_path)):
        if not isinstance(_val, str):
            raise TypeError(
                f"generate_lwse_layers(): {_name} must be a path string, got "
                f"{type(_val).__name__} ({_val!r}). The parameter order changed "
                f"on 2026-08-18 — the output paths now come directly after "
                f"dem_path, before n_points/min_pixels/k_neighbors. Update this "
                f"call to use keyword arguments."
            )
    with rasterio.open(input_image) as src:
        binary_arr = src.read(1)
        transform = src.transform
        crs = src.crs
        nodata = src.nodata

    valid = np.ones(binary_arr.shape, bool) if nodata is None else binary_arr != nodata
    flood = flood_mask(binary_arr > 0, valid)

    if min_pixels > 0:
        flood = remove_small_objects(flood, min_size=min_pixels, connectivity=1)

    label_raster = sk_label(flood, connectivity=1).astype(np.int32)
    n_objects = int(label_raster.max())
    print(f"  Binary → {n_objects} labeled objects (min_pixels={min_pixels})")

    print("  Extracting boundary segments...")
    segs_df = extract_boundary_segments(
        label_raster, n_points=n_points, min_pixels=min_pixels
    )
    n_segs = segs_df.groupby(["object_id", "contour_id", "segment_id"]).ngroups
    print(f"  {len(segs_df):,} boundary pixels → {n_segs} segments")

    print("  Sampling DEM at boundary pixels...")
    segs_df = sample_dem_at_boundary(segs_df, dem_path, transform)

    bnd_geometry = [Point(x, y) for x, y in zip(segs_df["x"], segs_df["y"])]
    bnd_gdf = gpd.GeoDataFrame(segs_df, geometry=bnd_geometry, crs=crs)
    bnd_gdf.to_file(output_boundary_path)

    print("  Computing LWSE per segment...")
    cent_df = compute_segment_lwse(segs_df, pixel_size=(transform.a, transform.e),
                                   add_std=add_std)
    print(f"  {len(cent_df)} segments with valid LWSE")

    cent_df = filter_lwse_outliers(cent_df, k_neighbors)
    print(f"  {int(cent_df['outlier'].sum())} of them are outliers among all points")

    cent_geometry = [Point(x, y) for x, y in zip(cent_df["x"], cent_df["y"])]
    cent_gdf = gpd.GeoDataFrame(cent_df, geometry=cent_geometry, crs=crs)
    cent_gdf.to_file(output_centroid_path)

    print("  Boundary and Centroid layers with LWSE created.")
