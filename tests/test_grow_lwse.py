"""Local water levels: boundary, KDE peak, outliers, connectivity."""
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("osgeo")

from fimsens.grow import connected_units
from fimsens.grow.flood_lwse import (
    _compute_lwse, extract_boundary_segments, filter_lwse_outliers, find_outliers, flood_mask)
from fimsens.grow.idw2flood import _region_grow


def test_closing_fills_gaps_but_not_nodata():
    flood = np.zeros((30, 30), bool)
    flood[5:25, 5:25] = True
    flood[10, 10] = flood[15, 15] = False
    valid = np.ones_like(flood)
    valid[15, 15] = False
    closed = flood_mask(flood, valid)
    assert closed[10, 10] and not closed[15, 15]
    assert closed.sum() == 20 * 20 - 1


def test_hole_edges_belong_to_the_boundary():
    label = np.zeros((120, 120), np.int32)
    label[5:115, 5:115] = 1
    label[20:80, 20:80] = 0                          # large hole: segments of its own
    label[100:104, 100:104] = 0                      # small hole: joins a neighbour
    df = extract_boundary_segments(label, n_points=100)
    at = set(zip(df["row"], df["col"]))
    assert {(5, 50), (19, 50), (99, 101)} <= at      # outer edge, large hole, small hole
    assert (label[df["row"], df["col"]] == 1).all()
    assert df["contour_id"].nunique() == 2
    small = df[df["row"].between(99, 104) & df["col"].between(99, 104)]
    assert len(small[["contour_id", "segment_id"]].drop_duplicates()) == 1
    assert df.groupby(["contour_id", "segment_id"]).size().max() < 130


def test_level_is_the_highest_significant_peak():
    rng = np.random.default_rng(0)
    low, high = rng.normal(10, 0.2, 300), rng.normal(14, 0.3, 200)
    few = rng.normal(20, 0.2, 3)                     # below 10 % of the maximum
    z = np.r_[low, high, few, np.nan]
    peak = _compute_lwse(z, add_std=False)
    assert peak == pytest.approx(14, abs=0.15)
    # only the elevations above the valley between the peaks count for the sd
    part = z[z > 12]
    assert _compute_lwse(z, add_std=True) == pytest.approx(peak + part.std(), abs=0.02)
    assert _compute_lwse(np.full(50, 7.0), add_std=True) == 7
    assert np.isnan(_compute_lwse(np.array([np.nan]), add_std=True))


def test_outliers_are_excluded():
    xy = np.column_stack([np.arange(12.0), np.zeros(12)])
    z = 20 + 0.1 * (np.arange(12) % 3)
    z[6] = 25
    assert np.flatnonzero(find_outliers(xy, z, 5)).tolist() == [6]
    assert not find_outliers(xy[4:9], z[4:9], 5).any()          # too few to judge
    df = filter_lwse_outliers(pd.DataFrame(dict(x=xy[:, 0], y=xy[:, 1], LWSE=z)), 5)
    assert np.isnan(df["LWSE_new"][6]) and df["LWSE_new"].notna().sum() == 11

    dem, objects = np.zeros((20, 40), np.float32), np.zeros((20, 40), np.int32)
    objects[5:15, 2:38] = 1
    points = pd.DataFrame(dict(object_id=1, row=10.0, col=3.0 * np.arange(12) + 2, level=z))
    surface, _, used = connected_units(dem, objects, points)
    assert used["outlier"].tolist() == [0] * 6 + [1] + [0] * 5 and np.isnan(used["level_used"][6])
    assert surface.max() < 20.3


def test_outliers_are_judged_against_all_differences():
    rng = np.random.default_rng(1)
    xy = np.column_stack([np.arange(60.0), np.zeros(60)])
    group = np.repeat([0, 1], [50, 10])
    z = np.where(group == 0, 20.0, 40.0) + rng.normal(0, 0.3, 60)
    z[20], z[55] = 23, 43
    delta = np.array([z[i] - z[sorted((j for j in range(60) if j != i and group[j] == group[i]),
                                      key=lambda j: abs(j - i))[:5]].mean() for i in range(60)])
    # the order of equally distant neighbours is arbitrary: compare clear cases only
    score = np.abs(delta - delta.mean()) / delta.std()
    found = find_outliers(xy, z, 5, group=group)
    assert found[score > 2.5].all() and not found[score < 1.5].any()
    assert found[20] and found[55]


def test_water_does_not_pass_diagonally():
    dem = np.full((9, 9), 30.0, np.float32)
    dem[:4, :4], dem[4:, 4:] = 10, 10                # touch at one corner only
    seed = np.zeros(dem.shape, bool)
    seed[1, 1] = True
    wet = _region_grow(seed, dem, np.full(dem.shape, 20.0))
    assert wet[:4, :4].all() and not wet[4:, 4:].any()
