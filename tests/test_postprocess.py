"""postProcess must not turn no-data (outside the image) into water."""
import numpy as np
import pytest

rasterio = pytest.importorskip("rasterio")
pytest.importorskip("osgeo")

from fimsens.raw import postProcess


def _run(tmp_path, image, nodata, **options):
    source, target = str(tmp_path / "flood.tif"), str(tmp_path / "clean.tif")
    with rasterio.open(source, "w", driver="GTiff", height=image.shape[0], width=image.shape[1],
                       count=1, dtype="uint8", nodata=nodata) as dst:
        dst.write(image, 1)
    postProcess(source, target, **options)
    with rasterio.open(target) as src:
        return src.read(1)


def _scene():
    image = np.zeros((80, 100), np.uint8)
    image[20:60, 30:70] = 1                      # a lake
    return image


def test_nodata_is_not_water(tmp_path):
    image = _scene()
    image[:, 65:] = 255                          # swath edge through the lake
    image[38:42, 40:44] = 255                    # small gap inside the lake
    clean = _run(tmp_path, image, 255, minObject=10, minHoleSize=100)
    assert not clean[image == 255].any()
    assert clean[30, 50] == 1
    assert set(np.unique(clean)) == {0, 1}


def test_result_without_nodata_pixels_is_unchanged(tmp_path):
    image = _scene()
    image[38:42, 40:44] = 0                      # a hole small enough to fill
    image[5:7, 5:7] = 1                          # an object small enough to remove
    clean = _run(tmp_path, image, 255, minObject=10, minHoleSize=100)
    assert np.array_equal(clean, _scene())
    assert np.array_equal(clean, _run(tmp_path, image, None, minObject=10, minHoleSize=100))
