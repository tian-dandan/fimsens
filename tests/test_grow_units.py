"""
Growth within hydraulically connected units, on a small synthetic scene.

A valley with water at 20 m is crossed by a road 0.3 m above the water. East of
it the ground rises, with a pond in a closed hollow at about 40 m.
"""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("osgeo")
rasterio = pytest.importorskip("rasterio")

from fimsens.grow import connected_units, generate_lwse_layers, idw2Flood1  # noqa: E402

NODATA = -9999.0


@pytest.fixture
def scene():
    rows, cols = np.mgrid[:120, :200]
    dem = np.where(cols < 80, 18.0, 18 + (cols - 80) * 0.23)
    far = np.hypot(rows - 60, cols - 185)
    dem = np.where(far < 10, 39 + far * 0.3, dem)
    dem[:, 40] = 20.3
    objects = np.zeros(dem.shape, np.int32)
    objects[20:40, 5:20], objects[20:40, 55:70], objects[58:63, 183:188] = 1, 2, 3
    points = pd.DataFrame(dict(object_id=[1, 2, 3], row=[30.0, 30, 60],
                               col=[12.0, 62, 185], level=[20.0, 20.0, 43.5]))
    return dem.astype(np.float32), objects, points, far < 10


def test_pond_keeps_its_own_level_and_is_capped_at_its_spill(scene):
    dem, objects, points, hollow = scene
    surface, unit, used = connected_units(dem, objects, points)
    spill = used["level_used"][2]
    assert used["capped"].tolist() == [0, 0, 1] and spill == pytest.approx(used["spill"][2])
    assert spill < 43.5 and np.allclose(surface[hollow & (dem < spill)], spill)
    assert np.allclose(surface[:, :80], 20)          # valley not raised by the pond
    assert unit[30, 10] == 0 and unit[60, 185] == 1


def test_tolerance_bridges_a_low_road(scene):
    dem, objects, points, _ = scene
    assert connected_units(dem, objects, points, tolerance=0.0)[1].max() + 1 == 3
    assert connected_units(dem, objects, points, tolerance=0.5)[1].max() + 1 == 2


def test_one_poor_point_does_not_split_a_water_body():
    dem = np.full((60, 120), 19.0, np.float32)
    dem[:, 60] = 19.8                                # crest between two objects
    objects = np.zeros(dem.shape, np.int32)
    objects[10:50, 5:55], objects[10:50, 66:115] = 1, 2
    level = [20.0] * 6 + [17.0] + [20.0] * 5         # the poor point is nearest to the crest
    points = pd.DataFrame(dict(object_id=[1] * 6 + [2] * 6, level=level,
                               row=[12.0, 20, 28, 36, 44, 30] * 2,
                               col=[10.0, 20, 30, 40, 50, 45, 67, 75, 85, 95, 105, 72]))
    assert connected_units(dem, objects, points, tolerance=0.0)[1].max() == 0


def test_max_points_uses_the_nearest_points_of_the_unit():
    rng = np.random.default_rng(0)
    dem, objects = np.zeros((50, 70), np.float32), np.zeros((50, 70), np.int32)
    objects[5:45, 5:65] = 1
    points = pd.DataFrame(dict(object_id=1, row=rng.uniform(5, 45, 40), col=rng.uniform(5, 65, 40),
                               level=rng.uniform(1, 3, 40)))
    options = dict(pixel_size=(10, 5), replace_outliers=False, power=2.0)
    r, c = np.mgrid[:50, :70]
    d2 = ((r[..., None] - points.row.values) * 10) ** 2 + ((c[..., None] - points.col.values) * 5) ** 2
    for n in (1, 12, None):
        near = np.argsort(d2, axis=-1)[..., :n]
        w = 1 / (np.take_along_axis(d2, near, -1) + 1e-6)
        want = (w * points.level.values[near]).sum(-1) / w.sum(-1)
        got = connected_units(dem, objects, points, max_points=n, **options)[0]
        assert np.allclose(got, want, atol=1e-4)
    default = connected_units(dem, objects, points, **options)[0]
    assert np.array_equal(default, connected_units(dem, objects, points, max_points=12, **options)[0])
    assert np.array_equal(connected_units(dem, objects, points, max_points=0, **options)[0], got)
    with pytest.raises(ValueError, match="max_points"):
        connected_units(dem, objects, points, max_points=-3)


def _write(path, array, nodata, res=10.0):
    with rasterio.open(path, "w", driver="GTiff", height=array.shape[0], width=array.shape[1],
                       count=1, dtype=array.dtype, nodata=nodata, crs="EPSG:32617",
                       transform=rasterio.transform.from_origin(500000, 4000000, res, res)) as dst:
        dst.write(array, 1)
    return str(path)


def _read(path):
    with rasterio.open(path) as src:
        return src.read(1)


@pytest.fixture
def files(tmp_path, scene):
    dem, objects, _, hollow = scene
    dem = dem.copy()
    # objects end where the ground reaches their water level
    seed = np.zeros(dem.shape, np.uint8)
    seed[20:100, 45:88] = dem[20:100, 45:88] < 19.85
    seed[20:60, 45:55] = 0                           # canopy: flooded but not seen
    seed[hollow & (dem < 40.5)] = 1
    dem[110:] = NODATA
    flood, ground = _write(tmp_path / "flood.tif", seed, 255), _write(tmp_path / "dem.tif", dem, NODATA)
    boundary, centroid = str(tmp_path / "boundary.shp"), str(tmp_path / "centroid.shp")
    generate_lwse_layers(input_image=flood, dem_path=ground,
                         output_boundary_path=boundary, output_centroid_path=centroid)

    def run(name, seeds=flood, points=centroid, **options):
        out = tmp_path / name
        out.mkdir()
        idw2Flood1(fcName=points, demName=ground, floodSeedRaster=seeds,
                   idw_temp=str(out / "surface.tif"), outRaster=str(out / "depth.tif"),
                   outClassRaster=str(out / "class.tif"), output_shapefile=str(out / "points.shp"),
                   alignedSeedRaster=str(out / "seed.tif"), **options)
        return out

    return run, seed, dem, centroid, tmp_path


def test_idw2flood1_by_unit(files):
    run, seed, dem, _, _ = files
    out = run("unit", outUnitRaster=str(files[4] / "units.tif"))
    cls, depth, surface = _read(out / "class.tif"), _read(out / "depth.tif"), _read(out / "surface.tif")
    assert np.array_equal(cls == 1, seed == 1)
    assert (cls[30:50, 47:53] == 2).all()            # canopy gap is recovered
    assert not cls[:, 95:170].any()                  # slope between valley and pond stays dry
    assert not (cls[110:] == 2).any()                # DEM no-data never floods
    wet = cls > 0
    assert np.allclose(depth[wet], np.maximum(surface - dem, 0)[wet], atol=1e-3)
    assert _read(files[4] / "units.tif").max() == 1
    points = gpd.read_file(out / "points.shp")
    assert {"unit", "spill", "capped", "level_used"} <= set(points.columns)


def test_single_surface_is_still_available(files):
    run, _, _, _, _ = files
    old = _read(run("old", by_unit=False, fieldName="LWSE") / "class.tif")
    new = _read(run("new") / "class.tif")
    assert (old[:, 95:170] == 2).any()               # the problem by_unit solves
    assert (old == 2).sum() > (new == 2).sum()


def test_max_points_also_works_without_units(files):
    run, _, _, centroid, _ = files                   # three LWSE points
    n = len(gpd.read_file(centroid))
    options = dict(fieldName="LWSE", by_unit=False)
    gdal_all = _read(run("all", max_points=None, **options) / "surface.tif")
    ours_all = _read(run("n", max_points=n, **options) / "surface.tif")
    nearest = _read(run("one", max_points=1, **options) / "surface.tif")
    assert np.allclose(gdal_all, ours_all, atol=1e-2)
    assert len(np.unique(nearest)) <= n and not np.allclose(nearest, gdal_all, atol=0.1)


def test_seed_raster_on_another_grid(files):
    run, seed, _, _, tmp_path = files
    fine = _write(tmp_path / "fine.tif", np.kron(seed, np.ones((2, 2), np.uint8)), 255, res=5.0)
    assert np.array_equal(_read(run("a") / "class.tif"), _read(run("b", seeds=fine) / "class.tif"))


def test_shapefile_from_an_older_version_is_rejected(files):
    run, _, _, centroid, tmp_path = files
    old = str(tmp_path / "old.shp")
    gpd.read_file(centroid).drop(columns=["seed_x", "seed_y"]).to_file(old)
    with pytest.raises(ValueError, match="by_unit=False"):
        run("c", points=old)
    run("d", points=old, by_unit=False)
