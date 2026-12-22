"""
Automatic valley threshold: one threshold for the whole scene, read from the
image histogram.

Follows the initial threshold (T_init) of

    Kordelas, G.A., Manakos, I., Aragonés, D., Díaz-Delgado, R., Bustamante, J.
    (2018). Fast and Automatic Data-Driven Thresholding for Inundation Mapping
    with Sentinel-2 Data. Remote Sensing 10(6), 910.
    https://doi.org/10.3390/rs10060910

which is "the first deep valley" of the histogram. Two things differ:

* The article uses the SWIR band; here the band is VV (dB) or NIR.
* The article does not say how a valley is found or what makes it deep. The rule
  in :func:`find_valley` is ours.

Only this first step is implemented, not the local refinement that follows it
in the article.
"""

import csv
import os

import numpy as np
from osgeo import gdal
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks

#: Share of the pixels that must lie below the valley; less is noise.
MIN_SHARE = 0.001


def find_valley(values, bins=256, smooth=3.0, min_depth=0.1):
    """
    First deep valley of a histogram.

    The histogram spans the 0.1 to 99.9 percentiles and is smoothed with a
    Gaussian. A peak counts if the curve falls by at least ``min_depth`` of the
    peak's own height before it rises to a higher one. The valley is the lowest
    point between the first two peaks that count, starting from the dark end.

    Parameters
    ----------
    values : 1-D array
        Valid pixel values.
    bins, smooth, min_depth
        See :func:`valleyThreshold`.

    Returns
    -------
    (threshold, centres, counts, curve)
        ``threshold`` is None if there is no such valley.
    """
    # Values cut off at a limit (reflectance clipped at 0) pile up at the end of the
    # range and would look like a peak, so the two extreme values are left out.
    inner = values[(values > values.min()) & (values < values.max())]
    if inner.size == 0:
        raise ValueError("The valid pixels have at most two different values.")
    low, high = np.percentile(inner, [0.1, 99.9])
    if not high > low:
        raise ValueError("Almost all valid pixels have the same value.")
    counts, edges = np.histogram(inner, bins=bins, range=(low, high))
    centres = (edges[1:] + edges[:-1]) / 2
    curve = gaussian_filter1d(counts.astype(float), smooth, mode="constant")

    # zeros at both ends, so that a peak at the edge is still a peak
    peaks, info = find_peaks(np.r_[0, curve, 0], prominence=0)
    peaks = peaks - 1
    peaks = peaks[info["prominences"] >= min_depth * curve[peaks]]
    for left, right in zip(peaks, peaks[1:]):
        valley = left + int(np.argmin(curve[left:right + 1]))
        if np.mean(values < centres[valley]) >= MIN_SHARE:
            return float(centres[valley]), centres, counts, curve
    return None, centres, counts, curve


def valleyThreshold(workspace, image, bins=256, smooth=3.0, min_depth=0.1):
    """
    Map water with one automatic threshold: the first deep valley of the image
    histogram. An alternative to regionGrow → region_split → bimodalFit →
    filterOutliers → interpFlood; continue with postProcess.

    Writes ``flood.tif`` (1 = water, 0 = not water, 255 = no data), the same file
    as interpFlood, and ``valley_histogram.csv``.

    Parameters
    ----------
    workspace : str   Output directory.
    image     : str   Path to rs_band.tif from imagePrep: SAR backscatter in dB
                      (VV) or optical NIR. Water must be the dark end.
    bins      : int   Histogram bins. Default 256.
    smooth    : float Standard deviation of the Gaussian smoothing, in bins.
                      Default 3. Raise it if a ripple is taken for a valley.
    min_depth : float How deep the valley must be, as a share of the height of
                      the lower peak beside it (0-1). Default 0.1. Lower it to
                      accept a shallower valley.

    Returns
    -------
    float
        The threshold, in the unit of the image. Pixels below it are water.

    Raises
    ------
    ValueError
        If the histogram has no such valley. This happens when water covers
        little of the scene or its values overlap with those of land. Use the
        local thresholds (bimodalFit) then.
    """
    if not 0 < min_depth < 1:
        raise ValueError(f"min_depth must lie between 0 and 1, got {min_depth!r}.")
    gdal.UseExceptions()
    source = gdal.Open(image)
    band = source.GetRasterBand(1)
    data, nodata = band.ReadAsArray(), band.GetNoDataValue()
    # same valid pixels as interpFlood
    valid = np.isfinite(data)
    if nodata is not None:
        valid &= data != nodata
    elif np.issubdtype(data.dtype, np.floating):
        valid &= data != 0
    if not valid.any():
        raise ValueError(f"No valid pixels in {image}.")

    threshold, centres, counts, curve = find_valley(data[valid], bins, smooth, min_depth)
    with open(os.path.join(workspace, "valley_histogram.csv"), "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["value", "pixels", "smoothed"])
        writer.writerows(zip(centres.round(6), counts, curve.round(2)))
    if threshold is None:
        raise ValueError(
            "The histogram has no deep valley between water and land, so there is no "
            "automatic threshold for this scene (see valley_histogram.csv). Use the local "
            "thresholds instead (regionGrow, region_split, bimodalFit, filterOutliers, "
            "interpFlood), or a smaller area with more water.")

    flood = np.full(data.shape, 255, dtype=np.uint8)
    flood[valid] = data[valid] < threshold
    path = os.path.join(workspace, "flood.tif")
    out = gdal.GetDriverByName("GTiff").Create(
        path, source.RasterXSize, source.RasterYSize, 1, gdal.GDT_Byte)
    out.SetGeoTransform(source.GetGeoTransform())
    out.SetProjection(source.GetProjection())
    out.GetRasterBand(1).SetNoDataValue(255)
    out.GetRasterBand(1).WriteArray(flood)
    out = None
    print(f"Valley threshold: {threshold:.4g}")
    print(f"  Water: {np.mean(flood[valid]):.2%} of the valid pixels")
    print(f"  Saved: {path}")
    return threshold
