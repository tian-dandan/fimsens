# FIMsens — User Guide

**FIMsens** is a Python package for SAR and optical flood inundation mapping (FIM). It provides a complete pipeline from satellite image download through raw flood detection, commission-error filtering, and water surface elevation estimation with depth mapping.

## Components

| Subpackage | What it does |
|---|---|
| `fimsens.download` | Search and download Sentinel-1/2/Landsat imagery and DEMs from Google Earth Engine |
| `fimsens.raw` | Speckle filtering, adaptive tile splitting, bimodal gamma threshold fitting, region growing, and IDW flood classification |
| `fimsens.filter` | Commission error filter: keeps the water bodies that the river flood can explain, by size, depression storage, water level and river system |
| `fimsens.grow` | Local Water Surface Elevation (LWSE) estimation from flood boundaries + IDW depth mapping and region-grow extension |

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
pip install git+https://github.com/tian-dandan/fimsens@v1.1.0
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

---

## Quick Start Example

The example below follows the full SAR flood mapping pipeline. Each section below the example documents every parameter and how to choose it.

### Step 1 — Download SAR imagery

```python
import ee
ee.Authenticate()                       # once per computer
ee.Initialize(project="ee-yourname")

from fimsens.download import GEESearcher, GEEDownloader, merge_blocks

results = GEESearcher().search_all("path/to/aoi.shp", "2023-09-01", "2023-09-30")
print(GEESearcher.to_dataframe(results))        # compare the scenes found
scenes = [results["s1"][0]]                     # pick the one(s) you want

dl = GEEDownloader("data/", results["extent_gcs"], target_scale=10)
dl.fit_extent_to_images(scenes)                 # limit JRC and DEM to the imaged area
s1_id  = dl.download_images(scenes)[0]
jrc_id = dl.download_jrc()
dem_id = dl.download_dem("Copernicus GLO-30", ee_geometry=results["ee_geometry"])

# A large download is split into blocks; merge_blocks returns one file either way
s1_path, jrc_path, dem_path = (merge_blocks("data/", i) for i in (s1_id, jrc_id, dem_id))
```

The steps below call these files `data/S1.tif`, `data/jrc_occurrence.tif` and
`data/dem.tif`. To choose scenes on a map instead, use
`examples/01_single_event_interactive.ipynb`.

### Step 2 — Raw flood mapping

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

**Alternative: one automatic threshold.** `valleyThreshold` replaces steps 3–7.
It also writes `flood.tif`, so use another folder if you want to keep both maps:

```python
import os
from fimsens.raw import valleyThreshold

os.makedirs("output_valley", exist_ok=True)
valleyThreshold("output_valley/", "output/rs_band.tif")
postProcess("output_valley/flood.tif", "output_valley/flood_clean.tif")
```

### Step 3 — Commission error filtering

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

### Step 4 — Flood grow and depth estimation

```python
from fimsens.grow import generate_lwse_layers, idw2Flood1

generate_lwse_layers(
    input_image="output/flood_filtered.tif",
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
    tolerance=0.5,                          # m; see "Connected units" below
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

---

## Parameter Reference

### Download — `GEESearcher` and `GEEDownloader`

#### `GEESearcher.search_all()`

```python
search_all(aoi_input, start, end, max_cloud=30)
```

Searches Sentinel-1, Sentinel-2 and Landsat 8/9 together. Returns a dict with the
scene lists `'s1'`, `'s2'` and `'landsat'`, plus `'ee_geometry'` and `'extent_gcs'`
for the downloader. `search_sentinel1`, `search_sentinel2` and `search_landsat`
search one sensor and take an `ee.Geometry`.

| Parameter | Type | Default | Options / Guidance |
|---|---|---|---|
| `aoi_input` | multiple | — | Study area. See supported formats below. |
| `start` | str | — | Start date in `'YYYY-MM-DD'` format. |
| `end` | str | — | End date in `'YYYY-MM-DD'` format (not included). |
| `max_cloud` | float | `30` | Maximum cloud cover percentage (0–100). Applies to S2 and Landsat only; ignored for S1. Lower values (≤10) are recommended for optical flood mapping. |

**Supported `aoi_input` formats:**

| Format | Example |
|---|---|
| List / tuple (WGS-84) | `[116.3, 39.7, 116.6, 40.0]` |
| Comma-separated string | `"116.3,39.7,116.6,40.0"` |
| Shapefile path | `"path/to/aoi.shp"` |
| GeoJSON / GeoPackage path | `"path/to/aoi.geojson"` or `"path/to/aoi.gpkg"` |
| GeoDataFrame | `gdf` (uses `total_bounds`) |
| Shapely geometry | `polygon` (uses `.bounds`) |

All formats are internally converted to a bounding-box (`ee.Geometry.BBox`), so the actual GEE filter always uses the envelope of the input geometry regardless of format.

**Collections searched:**

| Collection | Sensor | Use case |
|---|---|---|
| `COPERNICUS/S1_GRD` | Sentinel-1 SAR (IW, VV + VH) | All-weather flood mapping; works through cloud cover |
| `COPERNICUS/S2_SR_HARMONIZED` | Sentinel-2 optical | Cloud-free conditions; 10 m resolution |
| `LANDSAT/LC08/C02/T1_L2`, `LANDSAT/LC09/C02/T1_L2` | Landsat 8 and 9 | 30 m resolution |

#### `GEEDownloader`

```python
GEEDownloader(workspace, extent_gcs, target_scale=10, tile_size=1000,
              inner_threads=10, block_threshold=10000)
```

| Parameter | Type | Default | Guidance |
|---|---|---|---|
| `workspace` | str | — | Output folder. Created if absent. |
| `extent_gcs` | str | — | `"xmin,ymin,xmax,ymax"` in WGS-84, from `search_all()["extent_gcs"]` or `parse_aoi`. |
| `target_scale` | int | `10` | Output pixel size in metres. Use `10` for S1/S2, `30` for Landsat or when file size is a concern. |
| `tile_size` | int | `1000` | Download tile side in pixels. Reduce to `512` if GEE times out over large or complex areas. |
| `inner_threads` | int | `10` | Concurrent download threads. Reduce to `4–6` on slow connections. |
| `block_threshold` | int | `10000` | Images wider or taller than this many pixels are split into blocks. Join them with `merge_blocks`. |

| Method | What it does |
|---|---|
| `fit_extent_to_images(records)` | Shrinks the extent to what the selected scenes cover, so JRC and DEM downloads do not exceed it. Call it before downloading. |
| `download_images(records, scale_map=None)` | Downloads scenes from the search results, only where they cover the area of interest. `scale_map` sets the pixel size per sensor, e.g. `{"S1": 10, "Landsat": 30}`. Returns a list of ids. |
| `download_jrc(scale=30)` | JRC permanent-water occurrence, 0–100 %. |
| `download_dem(dem_name, ee_geometry=None)` | DEM; see below. |
| `merge_blocks(workspace, id)` | A function, not a method: returns the single GeoTIFF for an id, joining its blocks if needed. |

Files are named `Case<id>.tif`. For scenes the id contains the sensor, the date
and the full scene ID.

#### `GEEDownloader.download_dem()`

| `dem_name` | Resolution | Notes |
|---|---|---|
| `"SRTM 30m"` | 30 m | Default. Global coverage; good for most flood studies. |
| `"NASADEM 30m"` | 30 m | Reprocessed SRTM; slightly improved accuracy. |
| `"Copernicus GLO-30"` | 30 m | Best global accuracy; recommended where available. |
| `"ALOS AW3D30 30m"` | 30 m | Good in vegetated or mountainous terrain. |
| `"USGS 3DEP 10m"` | 10 m | 48 states, Hawaii and US territories; Alaska in part. Best choice for most US studies. |
| `"USGS 3DEP 1m"` | 1 m | USA only; highest resolution, incomplete coverage, large files. |

---

### Raw Mapping — `fimsens.raw`

#### `leeFilt` — SAR speckle filter

```python
leeFilt(input_path, output_path, window_size=7, enl=4.9, enhanced=False, db_input=True)
```

| Parameter | Default | Options / Guidance |
|---|---|---|
| `window_size` | `7` | Must be an odd integer. Larger windows (`9`, `11`) smooth more speckle but reduce edge sharpness. `7` is the standard choice for Sentinel-1 IW GRD. |
| `enl` | `4.9` | Equivalent Number of Looks. Use `4.9` for Sentinel-1 IW GRD (the GEE export default). Adjust if working with a multi-looked product: ENL = (mean/std)². |
| `enhanced` | `False` | `False` = Standard Lee filter. `True` = Enhanced Lee filter, which preserves edges and point targets better at the cost of slightly higher noise in uniform areas. |
| `db_input` | `True` | `True` = input in dB, as `fimsens.download` delivers Sentinel-1. `False` = linear power (e.g. `COPERNICUS/S1_GRD_FLOAT`). The output has the same unit as the input. A wrong setting gives incorrect results. |

#### `imagePrep` — Image and seed on one grid

```python
imagePrep(sarImages, jrcImg, workspace, threshold=20, image_type='SAR', nir_band_index=1)
```

Writes `rs_band.tif` (the band used for mapping, clipped to valid data) and
`jrc_seed.tif` (0/1 permanent water on the same grid). `regionGrow` needs both.

| Parameter | Default | Guidance |
|---|---|---|
| `sarImages` | — | List of image paths, SAR or optical. Several images are mosaicked. For SAR, band 1 is used (VV in downloaded Sentinel-1). |
| `jrcImg` | — | JRC occurrence raster, 0–100 %. |
| `threshold` | `20` | Pixels with occurrence above this percentage become seeds. Lower to `10` or `5` for narrow rivers. |
| `image_type` | `'SAR'` | `'SAR'` or `'optical'`. |
| `nir_band_index` | `1` | Band number of NIR, counted from 1; optical only. `4` in files from `fimsens.download`. |

#### `region_split` — Adaptive tile splitting

`water_image_path` must be a 0/1 water map, normally `water_connect.tif` from
`regionGrow`. With a SAR or optical image no useful tiles are found.

```python
region_split(workspace, water_image_path, threshold=0.3, tile_size=5000, levels=4)
```

| Parameter | Default | Guidance |
|---|---|---|
| `threshold` | `0.3` | Water fraction a tile needs for bimodal fitting: it is selected if `threshold < fraction < 1 - threshold`, i.e. it contains a mix of water and land. Other tiles are split further. Decrease to `0.2` if too few tiles are selected; increase to `0.4` to keep only evenly mixed tiles. |
| `tile_size` | `5000` | Initial tile side length in metres (projected CRS). Larger values reduce total tile count but may include too much spatial variation for accurate threshold fitting. `2000–5000 m` is typical. |
| `levels` | `4` | Number of tile sizes tried, each half the previous one. `4` with 5000 m tiles gives 5000, 2500, 1250 and 625 m. Increase to `5` for very heterogeneous scenes. |

#### `bimodalFit` — Bimodal gamma threshold fitting

```python
bimodalFit(workspace, sarImage, regions, gamma=None, image_type='SAR')
```

| Parameter | Default | Guidance |
|---|---|---|
| `gamma` | `None` | Initial bimodal gamma parameters: `'alpha1 alpha2 rate1 rate2'`. `None` takes the preset for `image_type`. The EM algorithm refines these from the data, so they are starting estimates rather than exact values. See recommended presets below. |
| `image_type` | `'SAR'` | `'SAR'` for SAR backscatter in dB. `'optical'` for optical NIR 0–1 reflectance. The optical mode internally scales values ×100 before fitting and divides the threshold back by 100. |

**Recommended `gamma` presets:**

| Scenario | `gamma` string | Notes |
|---|---|---|
| SAR dB (GEE default) | `'18 31 1 2'` | Water component (alpha1=18, rate1=1) and land component (alpha2=31, rate2=2). GEE exports Sentinel-1 in dB; this preset is calibrated for dB-scale value ranges (typically −30 to 0 dB). |
| Optical NIR 0–1 | `'12 10 1.8 0.33'` | Lower alpha, different rate ratio reflecting the inverted contrast (water is darker in NIR). |

The fitting converges from these starting values using EM over 100 iterations, so results are generally robust to moderate deviations from the presets.

#### `filterOutliers` — Threshold outlier removal

```python
filterOutliers(workspace, threshold_points, BC=0.555)
```

| Parameter | Default | Guidance |
|---|---|---|
| `BC` | `0.555` | Bimodality Coefficient threshold. Tiles with BC > this value have a clearly bimodal histogram and are kept if their threshold is within ±2σ of the mean; the others only within ±1.5σ. Raise to `0.6` to apply the stricter ±1.5σ to more tiles; lower to `0.5` if good tiles are being removed. |

#### `interpFlood` — IDW threshold interpolation and flood classification

```python
interpFlood(workspace, threshold_points, field, sarImage, power=2.0)
```

| Parameter | Default | Guidance |
|---|---|---|
| `field` | `'threshold'` | Field name in the threshold shapefile to interpolate. Always `'threshold'` unless you have renamed the field. |
| `power` | `2.0` | IDW distance-decay exponent. Higher values (`3–4`) make the interpolated surface adhere more closely to local threshold points and reduce influence from distant tiles. Lower values (`1–1.5`) produce a smoother, more global surface. `2.0` is the standard choice. |

#### `regionGrow` — Region growing from permanent-water seed

```python
regionGrow(workspace, seed_image_path, grow_image_path, threshold)
```

| Parameter | Default | Guidance |
|---|---|---|
| `seed_image_path` | — | Permanent-water raster on the same grid as the image: `jrc_seed.tif` from `imagePrep`. Pixels > 0 are used as seeds. |
| `threshold` | **none — required** | Growth threshold: a pixel is added to the flood region if its value is below this and it is 8-connected to a water pixel. Deliberately has no default, because the correct value depends on sensor and polarisation and a wrong one fails silently — `-15` on optical NIR data (range 0–1) is always true and would classify the whole scene as flood. See recommended values below. |

**Recommended `threshold` values:**

| Input type | Recommended value | Notes |
|---|---|---|
| SAR VV dB (GEE) | `-15` to `-18` | Open water VV backscatter is typically −25 to −15 dB. Use −15 dB as a starting point and tighten (lower) if non-water dark surfaces (roads, shadows) are over-included. |
| SAR VH dB (GEE) | `-20` to `-23` | VH has ~5–8 dB lower backscatter than VV for the same surface; threshold accordingly. |
| Optical NIR 0–1 | `0.10` | Water reflectance in NIR is typically below 0.1. Optical imagery is downloaded as reflectance [0–1], not dB. |

If the region grow produces too little water, increase the threshold (less negative for dB). If it over-grows into dark non-water areas, decrease it.

#### `valleyThreshold` — One automatic threshold (alternative)

```python
valleyThreshold(workspace, image, bins=256, smooth=3.0, min_depth=0.1)
```

Takes the first deep valley of the image histogram, counted from the dark end, as
the threshold for the whole scene; pixels below it are water. Writes `flood.tif` in
the same format as `interpFlood`, writes `valley_histogram.csv`, and returns the
threshold. It replaces `regionGrow` → … → `interpFlood`; continue with `postProcess`.

This is the initial threshold of [Kordelas et al. (2018)](https://doi.org/10.3390/rs10060910), which was developed on the SWIR band of
Sentinel-2. FIMsens applies it to VV (dB) or NIR. The article does not define "deep",
so the parameters below are FIMsens choices. The article's later local refinement is
not included.

| Parameter | Default | Guidance |
|---|---|---|
| `image` | — | `rs_band.tif` from `imagePrep`: VV in dB, or NIR reflectance. |
| `bins` | `256` | Number of histogram bins between the 0.1 and 99.9 percentiles. |
| `smooth` | `3.0` | Gaussian smoothing of the histogram, in bins. Raise if a ripple is taken for a valley. |
| `min_depth` | `0.1` | Depth of the valley as a share of the height of the lower peak beside it. Lower to accept a shallower valley. |

If there is no such valley, the function raises `ValueError` and writes no flood map.
This happens when water covers little of the scene, or when water and land values
overlap. Use the local thresholds then.

#### `postProcess` — Morphological cleanup

```python
postProcess(inImg, outImg, minObject=100, minHoleSize=10000)
```

Pixels outside the image (no-data, 255 in `flood.tif`) are not counted as water;
they are 0 in the output.

| Parameter | Default | Guidance |
|---|---|---|
| `minObject` | `100` | Minimum flood object size in pixels. Objects smaller than this are removed as noise. At 10 m resolution, 100 px = 10,000 m² = 1 ha. Increase to `500` to remove small commission errors in urban areas. |
| `minHoleSize` | `10000` | Maximum interior hole size (pixels) that will be filled. Holes larger than this are left open, preserving islands. At 10 m resolution, 10,000 px = 1 km². |

---

### Commission Error Filter — `fimsens.filter`

#### `filter_flood_map` — Keep the water that the flood can explain

```python
filter_flood_map(flood_path, dem_path, output_dir, rivers_path=None, directed=True, smooth=False,
                 min_boundary=30, k_sigma=3.0, n_std=1.0, level_cut=2.0, river_margin=10000)
```

Water bodies are 4-connected objects; holes are not filled. Each one leaves at the
first rule that applies:

| Rule | Question | Class if it applies |
|---|---|---|
| 1. Size | Too few boundary pixels to estimate a water level? | marked as small; skips rules 2 and 3 |
| 2. Storage | Does the water fit in the depression it lies in? | `4` depression water |
| 3. Seeds | Is it one of the few largest objects left? | `1` seed |
| 4. Required rise | Would the flood have to rise too far to reach it? | `6` removed |
| 5. River system | Does it drain to a river without confirmed flood? | `5` other river system |
| 6. What is left | Large object | `2` flood |
| | Small object that the flood reaches at its present level | `3` low confidence |
| | Any other small object | `7` unconfirmed |

`flood_filtered.tif` holds classes 1, 2 and 3; `water_filtered.tif` also holds class 4.
Classes 5, 6 and 7 are left out of both, but stay in `flood_classes.tif`.

- **Water level** of a boundary: the highest significant peak of its elevations plus `n_std` standard deviations.
- **Flood level** at an object: interpolated from the water levels along the boundaries of the seeds (one per 200 pixels, 5 nearest, inverse distance squared). Levels that do not follow the fall of the flood along the valley are not used; this removes boundaries that run inside the river channel.
- **Required rise**: the lowest pass on the way from the seeds to the object, minus the flood level there. At 0 or below, the flood reaches the object as it is.
- **σ** in rule 4: the standard deviation of the difference between each level and the level interpolated from the others.

| Parameter | Default | Guidance |
|---|---|---|
| `flood_path` | — | Flood map, 1 = water, in a projection in metres. For radar, use the map after `postProcess`: speckle breaks up the boundaries and lowers the water levels. |
| `dem_path` | — | Elevation in metres. It is put on the grid of the flood map. |
| `rivers_path` | `None` | River lines in any vector format, reaching at least `river_margin` beyond the study area, for example NHDPlus HR (USA) or SWORD (global). `None` skips rule 5. |
| `directed` | `True` | `True` if the lines are drawn downstream (NHD). `False` for SWORD: all lines that connect then form one river system. |
| `smooth` | `False` | One opening and one closing before labeling. It also removes narrow water. |
| `min_boundary` | `30` | Objects with fewer boundary pixels are small. |
| `k_sigma` | `3.0` | Rule 4 removes objects with a required rise above `k_sigma` × σ. Lower values remove more. |
| `n_std` | `1.0` | Standard deviations added to the peak for all water levels. `0` uses the peak alone. |
| `level_cut` | `2.0` | Seed levels farther than this many spreads from the trend along the valley are not used. |
| `river_margin` | `10000` | Metres beyond the study area within which rivers are followed. Rivers that meet farther away count as separate systems. |

Returns the object table and a dict with `sigma_m`, `max_rise_m` (the limit of rule 4),
`n_seeds` and `n_levels`. For arrays instead of files, use `label_objects`, `read_dem`,
`load_rivers`, `classify_objects`, `class_map`, `flood_map` and `water_map`.

### Earlier filter rules

The rules used up to version 1.1.0 remain available for comparison. They remove
objects by size, water level and distance. Their water levels are now estimated
differently, so install version 1.1.0 to repeat earlier results exactly.

```python
import numpy as np, rasterio
from fimsens.filter import (
    generate_flood_objects, compute_object_attributes,
    build_reference_layer, add_depression_attributes, ObjectFilter,
)

fim_objs, meta, n = generate_flood_objects("output/flood_clean.tif", "output/fim_objects.tif")
attrs = compute_object_attributes(fim_objs, meta, dem_path=dem)
attrs = add_depression_attributes(attrs, fim_objs, dem, pix_area_m2=100)   # 10 m pixels

# Water levels of the large, confirmed objects serve as the reference
filt = ObjectFilter(attrs)
filt.rule0_remove_small(50).rule1_identify_large()
filt.save_large_objects(fim_objs, "output/large_objects.tif", meta)
ref_df = build_reference_layer("output/large_objects.tif", dem, "output/")

filt2 = ObjectFilter(attrs)
filt2.rule0_remove_small(50).rule1_identify_large().rule2_depression_water() \
     .rule3_filter_by_delta_lwse(ref_df).rule4_filter_by_distance(reference_df=ref_df)
filt2.save_results("output/")

df = filt2.get_results()
keep = df.loc[df["predict"].isin([1, 2, 5, 7]), "ID"]
meta.update(dtype="uint8", nodata=255)
with rasterio.open("output/flood_filtered.tif", "w", **meta) as dst:
    dst.write(np.isin(fim_objs, keep).astype("uint8"), 1)
```

#### `generate_flood_objects` — Object labeling

```python
generate_flood_objects(fim_path, output_path, min_front=0, min_back=100,
                       morph_operation='eded', connectivity=2)
```

| Parameter | Default | Guidance |
|---|---|---|
| `min_front` | `0` | Remove foreground objects smaller than this many pixels before labeling. Use `0` to keep all objects (Rule 0 of `ObjectFilter` handles size filtering later). |
| `min_back` | `100` | Fill interior holes smaller than this many pixels. Helps close gaps caused by SAR shadowing or floating vegetation. |
| `morph_operation` | `'eded'` | Morphological sequence applied before labeling: `'e'` = erosion, `'d'` = dilation. `'eded'` removes small protrusions while preserving overall shape. `'ed'` is a lighter alternative. |
| `connectivity` | `2` | `1` = 4-connected (cardinal directions only). `2` = 8-connected (includes diagonals). Use `2` for flood mapping — diagonal connectivity better reflects continuous water bodies. |

#### `ObjectFilter` — Sequential rule-based filter

Rules are applied in order. Each rule only acts on objects not yet classified.

**Rule 0 — Remove small objects**

```python
filt.rule0_remove_small(threshold_px=50)
```

| Parameter | Default | Guidance |
|---|---|---|
| `threshold_px` | `50` | Objects with area below this pixel count are labelled as false positives (predict=0). At 10 m resolution, 50 px = 5,000 m². Increase in noisy environments (e.g., urban SAR). |

**Rule 1 — Identify large confirmed objects**

```python
filt.rule1_identify_large(n_clusters=2, n_init=50)
```

| Parameter | Default | Guidance |
|---|---|---|
| `n_clusters` | `2` | Number of KMeans clusters in log-area space. `2` separates large confirmed flood objects from smaller uncertain ones. Rarely needs changing. |
| `n_init` | `50` | KMeans restarts. Higher values reduce sensitivity to random initialisation. `50` is conservative; `10` is faster with minimal quality loss for large datasets. |

**Rule 2 — Depression-stored water**

```python
filt.rule2_depression_water()
```

No tunable parameters. Classifies objects as depression water (predict=2) if they occupy a DEM pit (`has_pit=1`) and their estimated water volume fits within the depression volume (`depth_vol < depre_vol`). Requires `add_depression_attributes()` to have been run first.

**Water levels** (`compute_object_attributes`, `build_reference_layer`)

| Parameter | Default | Guidance |
|---|---|---|
| `n_std` | `1.0` | LWSE is the highest significant peak of the boundary elevations plus this many standard deviations of the elevations of that peak, as in Stage 4. `0` uses the peak alone. Use the same value in both functions. |

**Rule 3 — LWSE consistency filter**

```python
filt.rule3_filter_by_delta_lwse(reference_df, threshold_high=None, threshold_low=None,
                                 k_neighbors=5, min_threshold=5.0)
```

| Parameter | Default | Guidance |
|---|---|---|
| `threshold_high` | `auto` | Objects whose LWSE exceeds the local reference mean by more than this (metres) are flagged as false positives (predict=4). Default: `max(mean + 2σ, min_threshold)` from the reference layer. Override if you know the expected maximum LWSE deviation for your study area. |
| `threshold_low` | `auto` | Objects whose LWSE falls below the local reference mean by more than this are flagged as tentative flood (predict=5). Default: `mean − 2σ`. |
| `k_neighbors` | `5` | Number of nearest reference segments used to compute the local LWSE mean. Increase to `10` in areas with sparse reference coverage. |
| `min_threshold` | `5.0` | Minimum value of `threshold_high` in metres. Prevents overly tight filtering when reference variance is very low (e.g., flat terrain). |

**Rule 4 — Distance from confirmed flood**

```python
filt.rule4_filter_by_distance(distance_threshold='auto', n_init=50, reference_df=None)
```

| Parameter | Default | Guidance |
|---|---|---|
| `distance_threshold` | `'auto'` | Objects farther than this pixel distance from the nearest confirmed (predict=1) object are classified as false positives (predict=6). `'auto'` uses KMeans to find the gap between near and far clusters in log-distance space. Set a fixed value (e.g., `1300`) to override, for instance when the auto-threshold produces poor splits. |
| `n_init` | `50` | KMeans restarts for the auto-threshold estimation (same rationale as Rule 1). |
| `reference_df` | `None` | Table from `build_reference_layer`. If given, distance is measured to the boundary segments of the large objects instead of their centroids; better for large, irregular water bodies. |

**Predict value legend:**

| Value | Meaning |
|---|---|
| `0` | False positive — too small (Rule 0) |
| `1` | True flood — large confirmed object (Rule 1) |
| `2` | Depression-stored water, retained (Rule 2) |
| `4` | False positive — LWSE too high (Rule 3) |
| `5` | Tentative flood — LWSE too low (Rule 3) |
| `6` | False positive — too far from confirmed flood (Rule 4) |
| `7` | True flood — proximate to confirmed flood (Rule 4) |

---

### Flood Grow & Depth — `fimsens.grow`

#### `generate_lwse_layers` — Local Water Surface Elevation estimation

```python
generate_lwse_layers(input_image, dem_path, output_boundary_path, output_centroid_path,
                     n_points=200, min_pixels=20, k_neighbors=5, add_std=True)
```

1. The flood map is closed (3 × 3) and split into 4-connected objects.
2. Boundary pixels, the edges of interior holes included, are cut into segments. The edge of a hole shorter than `n_points` joins the nearest segment.
3. The water level of a segment (`LWSE`) is the highest peak of its boundary elevations (KDE, Scott's rule) whose prominence is at least 10 % of the density maximum.
4. Outliers are marked in the column `outlier` and have no `LWSE_new`.

| Parameter | Default | Guidance |
|---|---|---|
| `n_points` | `200` | Boundary pixels per LWSE segment. Each segment's pixels are pooled to estimate one LWSE value via KDE. Smaller values (`100`) give finer spatial resolution but noisier estimates. Larger values (`500`) produce smoother estimates for large flood objects. `200` is a good default for 10 m imagery. |
| `min_pixels` | `20` | Skip flood objects with fewer than this many pixels, in total or along the boundary. These are too small for reliable LWSE estimation; they stay in the flood map. |
| `k_neighbors` | `5` | Neighbours each LWSE point is compared with. A point is an outlier, and not used, if its difference from their mean lies outside mean ± 2 standard deviations of the differences of all points. In a water body with no more points than this, none is excluded. |
| `add_std` | `True` | LWSE is the highest significant peak of the boundary elevations. `True` adds the standard deviation of the elevations of that peak; `False` uses the peak alone. Without it, water levels, extent and depth are lower. |

#### `idw2Flood1` — IDW depth mapping with region grow

```python
idw2Flood1(fcName, demName, floodSeedRaster, idw_temp, outRaster, outClassRaster,
           output_shapefile, alignedSeedRaster,
           fieldName='LWSE_new', max_points=5, power=2.0, flood_class=1,
           by_unit=True, tolerance=0.5, k_neighbors=5, outUnitRaster=None)
```

**Connected units.** The water surface is interpolated separately in
each hydraulically connected unit instead of once from all points:

1. Every pixel is assigned to the flood object whose water would reach it over the lowest pass.
2. Neighbouring objects are merged into one unit where the pass between them is no higher than both local water levels plus `tolerance`.
3. Outside the main unit, the level of an object in a closed depression is limited to that depression's spill elevation.
4. A point is compared only with neighbours in the same unit to find outliers, and IDW uses only the points of the same unit. Terrain without seeds takes the level of the water that reaches it.

A pond on high ground therefore stays in the result as water, but no longer
floods the slopes between itself and the valley. Open `outUnitRaster` in a GIS to
check the partition: 0 is the main unit.

The centroid shapefile must come from `generate_lwse_layers` of the same version, and
`floodSeedRaster` must be the map it was made from.

| Parameter | Default | Guidance |
|---|---|---|
| `fieldName` | `'LWSE_new'` | Field in the LWSE centroid shapefile to interpolate. `'LWSE_new'`: without outliers (with `by_unit=True`, compared with neighbours in the same unit). `'LWSE'`: the unfiltered estimate. |
| `max_points` | `5` | Nearest LWSE points used at each pixel (with `by_unit=True`, of the same unit only). Increase for a smoother surface, decrease to keep it more local. `None` or `0` uses all points. |
| `by_unit` | `True` | Interpolate within connected units. `False` makes one surface across all water bodies. |
| `tolerance` | `0.5` | Metres by which the ground between two water bodies may exceed the lower of their levels and still count as connected. Bridges roads and levees with culverts or bridges. At `0`, embankments in the DEM split floodplains into many units. |
| `k_neighbors` | `5` | Neighbours in the same unit that each point is compared with to find outliers. The standard deviation is that of all units together. Units with no more points than this are not judged. |
| `outUnitRaster` | `None` | Optional path for the raster of unit numbers. |
| `power` | `2.0` | IDW distance-decay exponent for the LWSE surface. Increase to `3`–`4` to make the surface follow the nearest point more closely. |
| `flood_class` | `1` | Pixel value in `floodSeedRaster` that marks confirmed flood pixels. Change only if your seed raster uses a different convention. |

**Output classification raster classes (`outClassRaster`):**

| Value | Meaning |
|---|---|
| `0` | Non-flood |
| `1` | Seed flood (the flood map after closing) |
| `2` | Grown flood (DEM < LWSE surface, 4-connected to seed) |

---

## License

MIT License — see [LICENSE](../LICENSE) for details.

## Citation

If you use FIMsens in your research, please cite:

> Tian, D. (2026). *FIMsens: a modular multi-sensor toolset for flood extent and
> depth mapping* (Version 1.1.0) [Computer software].
> https://github.com/tian-dandan/fimsens
