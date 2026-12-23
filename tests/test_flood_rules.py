"""Stage 3: a synthetic scene for every rule of flood_rules."""
import numpy as np
import pytest

rasterio = pytest.importorskip("rasterio")
from rasterio.transform import from_origin

from fimsens.filter import filter_flood_map
from fimsens.filter import flood_rules as rules

T = from_origin(0, 4000, 10, 10)          # 400 rows x 600 columns, 10 m pixels


def scene():
    row, col = np.mgrid[:400, :600]
    # two parallel valleys (rivers in columns 100 and 480) with a ridge between them
    dem = np.minimum(abs(col - 100), abs(col - 480)) * 0.05
    dem = dem + np.random.default_rng(0).normal(0, 0.02, dem.shape)
    water = np.zeros(dem.shape, bool)
    water[20:380, 60:141] = True          # A: the river flood, level about 2 m
    water[150:190, 146:160] = True        # B: beside it, slightly higher ground
    water[195:210, 70:90] = False
    water[200:204, 78:82] = True          # C: small piece inside the flooded area
    pond = (row - 60) ** 2 + (col - 230) ** 2 < 15 ** 2
    dem[(row - 60) ** 2 + (col - 230) ** 2 < 20 ** 2] = 6.0
    dem[pond] = 2.0                       # D: fills a pit high on the slope
    water |= pond
    water[250:254, 158:162] = True        # G: small, needs a rise of about 1 m
    water[300:330, 240:270] = True        # E: slope 7 m above the river
    water[100:160, 465:496] = True        # F: low, but on the other river
    rivers = [np.array([[1005., 5000.], [1005., -500.]]), np.array([[4805., 5000.], [4805., -500.]])]
    return dem.astype(np.float32), water, rivers


def run(**kw):
    dem, water, rivers = scene()
    objects = rules.label_objects(water)
    table, info = rules.classify_objects(objects, dem, T, kw.pop("rivers", rivers), **kw)
    at = lambda r, c: table.loc[objects[r, c], "cls"]
    return dict(A=at(200, 100), B=at(170, 150), C=at(202, 80), D=at(60, 230), E=at(315, 255),
                F=at(130, 480), G=at(252, 160)), table, info


def test_each_rule_catches_its_object():
    # the ridge is 9.5 m high; a wide limit lets F reach rule 5
    got, _, info = run(k_sigma=3)
    assert got["A"] == rules.SEED and info["n_seeds"] == 1
    assert got["D"] == rules.STORAGE
    assert got["E"] == rules.TOO_HIGH
    assert got["F"] == rules.TOO_HIGH        # behind the ridge, although its own level is low


def test_other_river_system_is_kept_apart():
    _, _, info = run()
    k = 12 / info["sigma_m"]              # limit of 12 m: the ridge no longer stops F
    got, _, _ = run(k_sigma=k)
    assert got["F"] == rules.OTHER_SYSTEM
    assert got["B"] == rules.FLOOD and got["C"] == rules.LOW_CONFIDENCE
    assert run(k_sigma=k, rivers=None)[0]["F"] == rules.FLOOD     # rule 5 needs the rivers


def test_small_object_must_be_reached_at_the_present_level():
    _, _, info = run()
    got, table, _ = run(k_sigma=3 / info["sigma_m"])       # limit of 3 m
    assert got["C"] == rules.LOW_CONFIDENCE and got["G"] == rules.SMALL_UNCONFIRMED
    assert got["B"] == rules.FLOOD                            # a large object may need a rise


def test_levels_in_the_channel_do_not_follow_the_trend():
    rng = np.random.default_rng(1)
    xy = np.c_[rng.uniform(0, 5000, 300), rng.uniform(0, 2000, 300)]
    z = 25 - xy[:, 0] / 1000 + rng.normal(0, 0.5, 300)
    low = xy[:, 0] < 1000                     # a stretch where most levels are too low
    low &= rng.random(300) < 0.8
    z[low] -= 5
    keep = rules.follows_trend(xy, z)
    assert not keep[low].any() and keep[~low].mean() > 0.85


def test_objects_are_four_connected_and_keep_holes():
    water = np.zeros((10, 10), int)
    water[1:6, 1:6] = 1
    water[3, 3] = 0
    water[6, 6] = 1                       # touches only at a corner
    objects = rules.label_objects(water)
    assert objects.max() == 2 and objects[3, 3] == 0


def test_flood_map_holds_the_three_flood_classes():
    assert rules.flood_map(np.arange(8)).tolist() == [0, 1, 1, 1, 0, 0, 0, 0]
    assert rules.water_map(np.arange(8)).tolist() == [0, 1, 1, 1, 1, 0, 0, 0]


def test_one_large_water_body_is_enough():
    dem, water, _ = scene()
    water[:, 141:] = False
    table, info = rules.classify_objects(rules.label_objects(water), dem, T)
    assert info["n_seeds"] == 1 and (table["cls"] == rules.SEED).sum() == 1


def _save(path, data, nodata, transform=T, crs="EPSG:32617"):
    with rasterio.open(path, "w", driver="GTiff", height=data.shape[0], width=data.shape[1],
                       count=1, dtype=data.dtype, nodata=nodata, transform=transform, crs=crs) as dst:
        dst.write(data, 1)
    return str(path)


def test_files_match_the_arrays(tmp_path):
    dem, water, rivers = scene()
    flood = water.astype(np.uint8)
    flood[:, 590:] = 255                      # outside the image
    out = tmp_path / "out"
    table, _ = filter_flood_map(_save(tmp_path / "flood.tif", flood, 255),
                                _save(tmp_path / "dem.tif", dem, np.nan), str(out))
    read = lambda name: rasterio.open(out / name).read(1)
    classes, kept, wet = (read(f"{n}.tif") for n in ("flood_classes", "flood_filtered", "water_filtered"))
    assert (classes[:, 590:] == 255).all() and (kept[:, 590:] == 255).all()
    expected, _ = rules.classify_objects(rules.label_objects(water), dem, T)
    assert table["cls"].tolist() == expected["cls"].tolist()
    assert kept[60, 230] == 0 and wet[60, 230] == 1          # the pond
    assert (out / "flood_objects.csv").exists()


def test_degrees_are_refused(tmp_path):
    dem, water, _ = scene()
    degrees = from_origin(-78, 35, 1e-4, 1e-4)
    flood = _save(tmp_path / "f.tif", water.astype(np.uint8), 255, degrees, "EPSG:4326")
    with pytest.raises(ValueError, match="metres"):
        filter_flood_map(flood, _save(tmp_path / "d.tif", dem, np.nan, degrees, "EPSG:4326"), str(tmp_path))
