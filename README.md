# FIMsens

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
<!-- Add once a Zenodo release exists:
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.XXXXXXX.svg)](https://doi.org/10.5281/zenodo.XXXXXXX)
-->

**FIMsens** is a modular Python toolset that turns satellite images into maps of
flood extent and flood depth. It covers the whole path, from finding a suitable
image to a depth map, and works with radar (Sentinel-1) and optical
(Sentinel-2, Landsat 8/9) data.

## Overview

A satellite rarely sees the whole flood. Some dry surfaces look like water, and
real floodwater hides under tree canopy, between buildings or beneath clouds. So
the useful question is not only *which pixels are water*, but **which detections
can we trust, and how do we use them to recover what the satellite missed**.

FIMsens answers it step by step:

**discover → detect → assess → reconstruct → estimate depth**

- **Discover** suitable images for an area and a period, and download them with
  the terrain and permanent-water data that the later steps need.
- **Detect** the water that is directly visible in the image.
- **Assess** each detected water body and remove those that make no physical
  sense.
- **Reconstruct** the flooded ground the satellite could not see, from the
  terrain and the water level of the trusted detections.
- **Estimate depth** as the difference between water surface and ground.

**What you need:** an area of interest, a date range and a free Google Earth
Engine account. If you already have a flood map (0/1) and a DEM, you can start at
the assessment or the reconstruction step.

**What you get:** GeoTIFFs of flood extent and flood depth. Water seen by the
satellite and water inferred from terrain are kept as **separate classes**, and
every intermediate result is saved, so a final map can be traced back to what
produced it.

## Modules

FIMsens has four modules, one for each stage of the workflow.

| Stage | Purpose | Method | Code |
|---|---|---|---|
| 1 | Discovery | — | `fimsens.download` |
| 2 | Detection | **SLAT** — Seeded Local Adaptive Thresholding | `fimsens.raw` |
| 3 | Assessment | **FOR-Filter** — Flood Object Reliability Filter | `fimsens.filter` |
| 4 | Reconstruction + depth | **RS-FloodXDepth** | `fimsens.grow` |

**1 · Discovery** (`fimsens.download`) — Not merely a download step. For one
event there may be several Sentinel-1, Sentinel-2 or Landsat scenes; some cover
only part of the area, some optical scenes are cloud-wrecked, some radar passes
sit closer to the flood peak. Starting from an area of interest and an event
period, FIMsens searches for candidates, lets you preview and compare them, and
downloads and preprocesses what you select. The workflow does not assume the
right image has already been chosen.

**2 · Detection** (`fimsens.raw`) — **SLAT** starts from reliable water seeds and
grows into connected water-like pixels. Rather than one threshold for the whole
image, it estimates thresholds at multiple local scales, because water does not
look the same everywhere: a wide smooth water body gives a very different signal
from shallow water, narrow channels, flooded vegetation or wind-roughened
surfaces. The output is the directly observable portion of the flood — starting
evidence, not an answer. A simpler alternative, `valleyThreshold`, takes one
automatic threshold for the whole image from its histogram.

**3 · Assessment** (`fimsens.filter`) — The **FOR-Filter** asks of each detected
water body: *can the river flood explain it?* It judges whole objects rather than
isolated pixels, on four principles. *Level*: along a river the flood surface is
smooth and falls gently downstream. *Connectivity*: the water must be able to get
there, over the lowest pass on the way and within the same river system. *Storage*:
an isolated water body is still plausible where a closed depression can hold it.
*Scale*: large objects are the most reliable, and small ones need stronger support.
Every object gets a class that names the rule that decided it, so nothing disappears
without a reason.

**4 · Reconstruction and depth** (`fimsens.grow`) — **RS-FloodXDepth** combines
the surviving flood objects with a DEM. For each object it estimates a local
water-surface elevation, then asks whether nearby low-lying terrain should be
underwater at that level; where the terrain is hydrologically consistent, the
area is added as reconstructed inundation. Water levels are interpolated only
within **hydraulically connected units**: a pond on high ground keeps its own
level, limited to the spill elevation of its depression, and neither raises the
valley water surface nor is lowered by it. Depth is the difference between the
estimated water surface and ground elevation.

## Installation

FIMsens depends on **GDAL**, which cannot be installed with pip alone — PyPI
ships no standalone binary wheel, so `pip install gdal` tries to compile against
a system libgdal that must already be present. Use conda for the environment and
pip only for FIMsens itself.

```bash
git clone https://github.com/tian-dandan/fimsens.git
cd fimsens

conda env create -f environment.yml     # GDAL + the whole geospatial stack
conda activate fimsens

pip install -e . --no-deps              # FIMsens itself
```

`--no-deps` matters: `environment.yml` already installed every dependency from
conda-forge. Without it, pip would resolve them again from PyPI and could shadow
the conda builds — the usual way to end up with two GDAL copies and a segfault.

Verify:

```python
import fimsens, fimsens.raw, fimsens.filter, fimsens.grow
print(fimsens.__version__)
```

If an import fails, the error message names the missing dependency and the
command that installs it.

### Installing without cloning

For testing a specific version without a working copy:

```bash
pip install git+https://github.com/tian-dandan/fimsens@v1.2.0
```

The conda environment is still required first — this replaces only the last step
above. Pin a tag rather than tracking `main` so you get a reproducible version.

### Optional extras

Already included in `environment.yml`. Only needed when installing FIMsens
outside that environment:

```bash
pip install fimsens[gee]    # Google Earth Engine download tools
pip install fimsens[viz]    # matplotlib visualisation
pip install fimsens[all]    # All of the above
```

> The desktop GUI is **not** part of the installed package. It lives in
> `gui/fimsens_gui.py` in this repository — see `gui/README.md`.

## Quick Start

### Download SAR imagery

You search, compare the candidate scenes, choose one and download it. The full
flow, with the output of every step, is in **[`examples/01_single_event_interactive.ipynb`](examples/01_single_event_interactive.ipynb)**, the
reference for this stage.

The entry points:

```python
from fimsens.download import GEESearcher, GEEDownloader

GEESearcher.search_all(...)          # or search_sentinel1 / search_sentinel2 / search_landsat
GEESearcher.get_jrc(), get_dem(...)  # permanent-water mask and DEM
GEEDownloader.download_images(...)   # plus download_jrc / download_dem
```

Sentinel-1 arrives from `COPERNICUS/S1_GRD`, whose VV/VH bands are in **dB** —
which is why `leeFilt` below defaults to `db_input=True`.

### Raw flood mapping

```python
from fimsens.raw import (
    leeFilt, imagePrep, regionGrow, region_split,
    bimodalFit, filterOutliers, interpFlood, postProcess,
)

workspace = "output/"

# 1. Speckle filter
leeFilt("data/S1.tif", "output/S1_lee.tif", window_size=7, enl=4.9)

# 2. Put the image and the JRC permanent-water seed on one grid
#    -> rs_band.tif, jrc_seed.tif
imagePrep(["output/S1_lee.tif"], "data/jrc_occurrence.tif", workspace, threshold=20)

# 3. Initial water map: grow from the seed  -> water_connect.tif
#    `threshold` has NO default on purpose - the right value depends on the
#    sensor and polarisation, and a wrong one fails silently:
#      S1 VV open water   -15 to -18 dB      S1 VH open water   -20 to -23 dB
#      S1 VV wind-roughened   -12 to -15 dB  optical NIR [0-1]  0.08 to 0.12
regionGrow(workspace, "output/jrc_seed.tif", "output/rs_band.tif", threshold=-15)

# 4. Find tiles that mix water and land. Needs the 0/1 water map, not the image
#    -> regions.shp
region_split(workspace, "output/water_connect.tif", threshold=0.3, tile_size=5000, levels=4)

# 5. Fit a water/land threshold in each tile  -> threshold.shp
bimodalFit(workspace, "output/rs_band.tif", "output/regions.shp")

# 6. Drop unreliable thresholds  -> threshold_filtered.shp
filterOutliers(workspace, "output/threshold.shp", BC=0.555)

# 7. Interpolate the thresholds and classify  -> flood.tif
interpFlood(workspace, "output/threshold_filtered.shp", "threshold", "output/rs_band.tif", power=2.0)

# 8. Morphological post-processing
postProcess("output/flood.tif", "output/flood_clean.tif", minObject=100, minHoleSize=10000)
```

### Commission error filtering

```python
from fimsens.filter import align_rasters, filter_flood_map

# Stage 4 needs the DEM on the grid of the flood map. Use the returned path: it is
# the original file if the grids already match.
dem = align_rasters("data/dem.tif", "output/flood_clean.tif", "output/dem_aligned.tif")

table, info = filter_flood_map(
    "output/flood_clean.tif", dem, "output/",
    rivers_path=None,      # river lines, e.g. NHDPlus HR; without them rule 5 is skipped
    directed=True,         # False if the lines are not drawn downstream (SWORD)
)
# -> flood_filtered.tif  the flood, input for Stage 4
#    water_filtered.tif  the flood and the water held in depressions
#    flood_classes.tif   the class of every water body
#    flood_objects.csv   attributes and class of every water body
```

### Flood grow and depth estimation

```python
from fimsens.grow import generate_lwse_layers, idw2Flood1

generate_lwse_layers(
    input_image="output/flood_filtered.tif",   # same map as floodSeedRaster below
    dem_path=dem,                           # from align_rasters above
    n_points=200,
    min_pixels=20,
    k_neighbors=5,
    output_boundary_path="output/boundary_elev.shp",
    output_centroid_path="output/centroid_elev.shp",
)

idw2Flood1(
    fcName="output/centroid_elev.shp",
    fieldName="LWSE_new",
    demName=dem,
    floodSeedRaster="output/flood_filtered.tif",
    idw_temp="output/idw_temp.tif",
    outRaster="output/FloodDepth.tif",
    outClassRaster="output/FloodClass.tif",
    output_shapefile="output/reprojected.shp",
    alignedSeedRaster="output/aligned_seed.tif",
    max_points=5,                           # nearest points per pixel; None = all
    power=2.0,
    tolerance=0.5,                          # m; how readily water bodies count as connected
    outUnitRaster="output/units.tif",       # optional, to inspect the units
)
```

Stage 4 starts from the flood only. To show the depression water in the final extent
as well, add it back:

```python
import rasterio

with rasterio.open("output/FloodClass.tif") as flood, rasterio.open("output/water_filtered.tif") as water:
    extent = (flood.read(1) > 0) | (water.read(1) == 1)
```

## Documentation

- [`examples/01_single_event_interactive.ipynb`](examples/01_single_event_interactive.ipynb) — the whole workflow for one flood event
- [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) — every function and its parameters
- [`docs/PARAMETER_GUIDE.md`](docs/PARAMETER_GUIDE.md) — which parameters to change, and when

## Versions

| Version | In short |
|---|---|
| **1.2.0** | New filter rules: a detected water body is kept if the river flood can explain it |
| **1.1.0** | A second, simpler way to map water: one automatic threshold for the whole image |
| **1.0.2** | Current US elevation data (USGS 3DEP 10 m) |
| **1.0.1** | More robust water-level estimation |
| **1.0.0** | More realistic reconstruction: water bodies that are not connected no longer affect each other. Leaner downloads |
| **0.2.0** | First public release of the complete workflow |

Maps made with different versions can differ, so state the version you used.
Details are in [`CHANGELOG.md`](CHANGELOG.md).

## License

MIT License — see [LICENSE](LICENSE) for details.

## Citation

If you use FIMsens in your research, please cite it. GitHub renders a
"Cite this repository" button from `CITATION.cff`, which also produces BibTeX.

> Tian, D. (2026). *FIMsens: a modular multi-sensor toolset for flood extent and
> depth mapping* (Version 1.2.0) [Computer software].
> https://github.com/tian-dandan/fimsens

<!-- Replace with the archived release once a Zenodo DOI exists, and with the
     journal article once it is published. -->
