"""Stage 3 water levels: highest peak plus n_std standard deviations."""
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("rasterio")
pytest.importorskip("cv2")

from fimsens.filter import compute_segment_attributes
from fimsens.filter.utils import water_level


def _two_peaks():
    rng = np.random.default_rng(0)
    # most pixels are low (inside the water), the shoreline is the higher peak
    return np.r_[rng.normal(10, 0.2, 700), rng.normal(14, 0.3, 300)]


def test_level_is_the_highest_peak_not_the_most_frequent():
    assert water_level(_two_peaks(), n_std=0) == pytest.approx(14, abs=0.15)


def test_n_std_adds_standard_deviations_of_that_peak():
    z = _two_peaks()
    peak = water_level(z, 0)
    assert water_level(z) - peak == pytest.approx(0.3, abs=0.04)
    assert water_level(z, 2) - peak == pytest.approx(2 * (water_level(z) - peak))


def test_segments_use_n_std():
    z = _two_peaks()
    seg = pd.DataFrame(dict(object_id=1, segment_id=0, Elev=z, col=0.0, row=0.0, x=0.0, y=0.0))
    level = compute_segment_attributes(seg)["LWSE"][0]
    assert level == pytest.approx(water_level(z))
    assert compute_segment_attributes(seg, n_std=0)["LWSE"][0] < level
