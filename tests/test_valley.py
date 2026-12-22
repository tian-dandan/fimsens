"""valleyThreshold: one threshold from the first deep valley of the histogram."""
import numpy as np
import pytest

rasterio = pytest.importorskip("rasterio")
pytest.importorskip("osgeo")

from fimsens.raw import valleyThreshold
from fimsens.raw.valley import find_valley


def _write(path, image, nodata):
    with rasterio.open(path, "w", driver="GTiff", height=image.shape[0], width=image.shape[1],
                       count=1, dtype="float32", nodata=nodata) as dst:
        dst.write(image.astype("float32"), 1)
    return str(path)


def _scene(water, land, sd, share=0.08):
    rng = np.random.default_rng(0)
    is_water = np.zeros((400, 500), bool)
    is_water[:, :int(500 * share)] = True
    return np.where(is_water, water, land) + rng.normal(0, sd, is_water.shape), is_water


@pytest.mark.parametrize("nodata", [-9999.0, -np.inf])
def test_separates_dark_water_and_keeps_nodata(tmp_path, nodata):
    image, is_water = _scene(-21, -9, 1.5)                    # VV in dB
    image[:, 450:] = nodata
    threshold = valleyThreshold(str(tmp_path), _write(tmp_path / "vv.tif", image, nodata))
    assert -18 < threshold < -13
    with rasterio.open(tmp_path / "flood.tif") as src:
        flood = src.read(1)
        assert src.nodata == 255
    assert (flood[:, 450:] == 255).all()
    assert (flood[:, :450] == is_water[:, :450]).mean() > 0.999
    assert (tmp_path / "valley_histogram.csv").exists()


def test_works_on_nir_reflectance(tmp_path):
    image, is_water = _scene(0.04, 0.30, 0.03)
    image = image.clip(0, 1)                                  # many exact zeros over water
    threshold = valleyThreshold(str(tmp_path), _write(tmp_path / "nir.tif", image, -np.inf))
    assert 0.08 < threshold < 0.25


def test_no_valley_is_an_error_not_a_guess(tmp_path):
    rng = np.random.default_rng(0)
    path = _write(tmp_path / "land.tif", rng.normal(-9, 2, (400, 500)), None)
    with pytest.raises(ValueError, match="no deep valley"):
        valleyThreshold(str(tmp_path), path)
    assert not (tmp_path / "flood.tif").exists()


def test_first_valley_is_used_and_ripples_are_not():
    rng = np.random.default_rng(0)
    z = np.r_[rng.normal(-22, 1, 20000), rng.normal(-14, 1, 60000), rng.normal(-6, 1, 90000)]
    assert -20 < find_valley(z)[0] < -16
    # a handful of very dark pixels is not a water class
    z = np.r_[rng.normal(-30, 0.3, 40), rng.normal(-9, 2, 200000)]
    assert find_valley(z)[0] is None
