# FIMsens — Parameter Guide

This guide is a companion to `examples/01_single_event_interactive.ipynb`. The recommended workflow is:

1. **Run `examples/01_single_event_interactive.ipynb` from start to finish** as it is (Goldsboro, North Carolina, October 2016, one Sentinel-1 image) to verify your environment is set up correctly.
2. **Come back to this guide** to understand what each parameter controls and how to change it for your own flood event.

All parameters referenced here correspond directly to cells in `examples/01_single_event_interactive.ipynb`.

---

## Section 0 — Global Configuration

These are the first things to change when applying the pipeline to a new event.

### Study area

| Variable | Options | Notes |
|---|---|---|
| `AOI_BBOX` | `[xmin, ymin, xmax, ymax]` in WGS-84 decimal degrees | Easiest option. Get coordinates from Google Maps or QGIS. |
| `AOI_SHAPEFILE` | Path to `.shp`, `.geojson`, or `.gpkg` | Set this and leave `AOI_BBOX` as `None` if you have a shapefile. The pipeline uses the bounding box of the shapefile, not the exact polygon. |

### Date range

| Variable | Format | Notes |
|---|---|---|
| `START_DATE` | `'YYYY-MM-DD'` | Set to just before or at the start of the flood event. |
| `END_DATE` | `'YYYY-MM-DD'` | Set to just after the flood peak; the day itself is not included. Sentinel-1 passes every few days, so a window of one to three weeks gives several scenes to compare. |
| `max_cloud` | `0`–`100` (%) | Argument of `GEESearcher.search_all`. Only applies to Sentinel-2 and Landsat, which the notebook does not use. Use `≤ 20` for clean optical imagery; raise to `90` if the event was cloudy and you just need scene metadata. |

### GEE project

| Variable | Notes |
|---|---|
| `GEE_PROJECT` | Your Google Earth Engine project ID (e.g. `'ee-yourname'`). Found at [code.earthengine.google.com](https://code.earthengine.google.com) under your account settings. Write it in the notebook, or set the environment variable `GEE_PROJECT`. |

### Output directories

`ROOT` controls where all output files are saved. Sub-folders `01_download/`, `02_raw/`, `03_filter/`, `04_grow/` are created automatically. Change `ROOT` for each new event to keep results organised, e.g.:

```python
ROOT = r'D:\floods\mississippi_2023'
```

---

## Stage 1 — Download

### Scene selection

The notebook lists the scenes found, shows a quick look of each one and picks one by date. For browsing on a map and ticking scenes, use `GEEPreview`; section 1.4 shows how.

**Choosing a Sentinel-1 scene:**
- Pick the scene **closest to the flood peak** in time that covers the whole study area.
- If both ascending and descending passes are available, prefer the one with a lower incidence angle over the flooded area (descending orbits are standard for mid-latitudes).
- VV+VH dual-polarisation products are automatically filtered. VV is the primary band for open-water detection; VH is more sensitive to flooded vegetation.

### Download settings (`GEEDownloader`)

| Parameter | Default | Options | Notes |
|---|---|---|---|
| `target_scale` | `10` | `10`–`30` | Pixel size in metres. Sentinel-1 and the main Sentinel-2 bands: 10; Landsat: 30. Use 20 for Sentinel-1 only if storage is limited or the scene is very large. |
| `tile_size` | `1000` | `512`–`2000` | Number of pixels per download tile. Reduce to `512` if GEE returns a "request size too large" error. |
| `inner_threads` | `10` | `4`–`20` | Concurrent tile downloads. Reduce to `4` on slow or metered connections. |

### DEM selection

Choose the DEM based on your study area. The DEM is used in all downstream stages (object attributes, depression analysis, depth estimation).

| Option | Coverage | Resolution | Best for |
|---|---|---|---|
| `'SRTM 30m'` | Global | 30 m | Default; works everywhere |
| `'NASADEM 30m'` | Global | 30 m | Slightly improved accuracy over SRTM in many areas |
| `'Copernicus GLO-30'` | Global | 30 m | Best global accuracy; recommended when available |
| `'ALOS AW3D30 30m'` | Global | 30 m | DSM (includes vegetation canopy height); use in areas with dense forest if SRTM is void-filled |
| `'USGS 3DEP 10m'` | USA only | 10 m | Best option for flood mapping in the contiguous USA and Hawaii; Alaska is covered in part |
| `'USGS 3DEP 1m'` | USA only (sparse) | 1 m | Lidar-derived; highest accuracy but large file size and incomplete coverage |

> Use a higher-resolution DEM if available — depth estimation accuracy depends directly on DEM quality.

---

## Stage 2 — Raw Flood Mapping

Run the functions in this order; each one needs the output of an earlier one:

`leeFilt` → `imagePrep` → `regionGrow` → `region_split` → `bimodalFit` →
`filterOutliers` → `interpFlood` → `postProcess`

`region_split` works on the 0/1 water map from `regionGrow` (`water_connect.tif`),
not on the image.

A shorter alternative uses one automatic threshold for the whole scene (section 2.9):

`leeFilt` → `imagePrep` → `valleyThreshold` → `postProcess`

### 2.1 Lee speckle filter

| Parameter | Default | When to change |
|---|---|---|
| `window_size` | `7` | Increase to `9` or `11` for noisier images (e.g. urban areas, rough terrain). Larger windows smooth more speckle but blur flood boundaries. Must be an odd number. |
| `enl` | `4.9` | This value is specific to **Sentinel-1 IW GRD**. If you use a different product (e.g. EW mode or multi-looked), recompute as `(mean / std)²` from a homogeneous area of the image. |
| `db_input` | `True` | Keep `True` for GEE downloads (S1 is exported in dB). Set `False` only if you have pre-converted the image to linear power scale. |
| `enhanced` | `False` | Set `True` for Enhanced Lee filter, which better preserves point targets (buildings, ships) at a small cost in speckle suppression over water. |

### 2.2 Image preparation (`imagePrep`)

| Parameter | Default | When to change |
|---|---|---|
| `threshold` | `20` | JRC occurrence (%) above which a pixel is a permanent-water seed. Lower to `10` or `5` for narrow rivers. |
| `image_type` | `'SAR'` | Set `'optical'` for Sentinel-2 or Landsat. |
| `nir_band_index` | `1` | Band number of NIR, optical only. `4` in files from `fimsens.download`. |

### 2.3 Region grow

| Parameter | Default | Options | When to change |
|---|---|---|---|
| `threshold` | none; must be given | dB for SAR, reflectance for optical | The growth threshold. The notebook uses `-15` dB. A pixel is added to the flood if its value is below this **and** it is 8-connected to a permanent-water seed pixel. |

**Typical values by polarisation and surface:**

| Scenario | Recommended value |
|---|---|
| S1 VV, open water (rivers, lakes) | `−15` to `−18` dB |
| S1 VV, rough or wind-disturbed water | `−12` to `−15` dB |
| S1 VH, open water | `−20` to `−23` dB |
| Optical NIR [0–1] | `0.08` to `0.12` |

If the grown flood area is **too small**: raise the threshold (less negative for SAR, higher for optical).  
If the grow is **over-extending** into non-water areas (dark roads, shadows): lower it.

### 2.4 Adaptive tile splitting

| Parameter | Default | When to change |
|---|---|---|
| `threshold` | `0.3` | Controls which tiles are selected for bimodal fitting. A tile is selected if `threshold < water fraction < 1 − threshold`. Decrease to `0.2` if too few tiles are selected. Increase to `0.4` to keep only evenly mixed tiles. |
| `tile_size` | `5000` | Initial tile side length in metres. Use `2000`–`3000` for small, localised floods; `5000`–`8000` for large regional events. |
| `levels` | `4` | Number of tile sizes tried, each half the previous one. Increase to `5` for very heterogeneous land cover. |

### 2.5 Bimodal gamma threshold fitting

| Parameter | Default | Options | When to change |
|---|---|---|---|
| `gamma` | `None` | String of 4 numbers: `'alpha1 alpha2 rate1 rate2'` | `None` takes the preset for `image_type`: `'18 31 1 2'` for SAR in dB, `'12 10 1.8 0.33'` for optical NIR [0–1]. Only adjust if the fitting consistently fails (check the BC values in `threshold.shp`). |
| `image_type` | `'SAR'` | `'SAR'`, `'optical'` | Change to `'optical'` when mapping floods from Sentinel-2 or Landsat NIR reflectance. |

### 2.6 Outlier threshold filtering

| Parameter | Default | When to change |
|---|---|---|
| `BC` | `0.555` | The Bimodality Coefficient threshold. Tiles with BC > 0.555 are treated as well-bimodal and kept within ±2σ of the mean threshold; others only within ±1.5σ. Raise to `0.6` to apply the stricter ±1.5σ to more tiles. Lower to `0.5` if good tiles are being incorrectly excluded. |

### 2.7 IDW flood classification

| Parameter | Default | When to change |
|---|---|---|
| `power` | `2.0` | IDW distance-decay exponent. Increase to `3`–`4` if the threshold surface has sharp local variation (complex terrain); the surface becomes more localised. Decrease to `1.5` for a smoother, more globally influenced surface in flat terrain. |

### 2.8 Post-processing

| Parameter | Default | When to change |
|---|---|---|
| `minObject` | `100` | Minimum flood object size in pixels. At 10 m resolution: 100 px = 1 ha. Increase to `500` in urban areas with many small commission errors. Decrease to `20` for detailed mapping of narrow channels. |
| `minHoleSize` | `10000` | Maximum hole size to fill, in pixels. At 10 m resolution: 10,000 px = 1 km². Decrease if you want to preserve smaller islands. Increase if there are large gaps inside water bodies. |

Pixels outside the image (no-data, 255 in `flood.tif`) are not counted as water;
they are 0 in the output.

### 2.9 Alternative: one automatic threshold (`valleyThreshold`)

| Parameter | Default | When to change |
|---|---|---|
| `bins` | `256` | Rarely. |
| `smooth` | `3.0` | Raise to `5` if a small ripple in the histogram is taken for the valley. |
| `min_depth` | `0.1` | Lower to `0.05` if you can see a valley in `valley_histogram.csv` but the function finds none. Raise to `0.2` to accept only clear valleys. |

| | Local thresholds (SLAT) | `valleyThreshold` |
|---|---|---|
| Threshold | varies over the scene | one for the whole scene |
| You must supply | a growth threshold and a permanent-water map | nothing |
| Works when | some tiles mix water and land | the whole-scene histogram has two separate peaks |
| Suits | large or varied scenes, little water | a quick first map, or a check on SLAT |

If the function reports that there is no valley, use the local thresholds.

---

## Stage 3 — Commission Error Filter

### 3.1 `filter_flood_map`

Start with the defaults and look at `flood_classes.tif`: it names the rule that
decided each water body. The rules are listed in the user guide.

| Parameter | Default | When to change |
|---|---|---|
| `min_boundary` | `30` | Raise to `45`–`60` if the water levels of small objects look random; lower to `15`–`20` for very narrow or small floods. |
| `k_sigma` | `3.0` | Lower to `2` if water on high ground is still kept (class 2); raise to `4` if real flood is removed (class 6). |
| `n_std` | `1.0` | Set to `0` to use the peak alone: lower water levels, and more flood passes for depression water. |
| `level_cut` | `2.0` | Lower to `1.5` if parts of the river channel still pull the flood level down; raise to `3` where the flood surface does not fall evenly, such as above a dam. |
| `rivers_path` | `None` | Supply river lines where more than one river runs through the scene. Without them, water on another river is kept if the flood could reach it. |
| `directed` | `True` | `False` for SWORD and other lines that are not drawn downstream. |
| `river_margin` | `10000` | Lower to `5000` if separate rivers are joined too early downstream; raise if the lines of one river meet farther away. The river file must reach this far. |
| `smooth` | `False` | `True` for a noisy map that has not been through `postProcess`. |

| What you see | Try |
|---|---|
| "No object … is left to start from" | Check the flood map; lower `min_boundary` |
| "Fewer than 3 water levels" | The largest water bodies are too small for this method; map a larger area |
| Real flood in class 6 on one stretch of the river | Look at the flood level there; raise `k_sigma` |
| Real flood in class 5 | `directed=False`, or a larger `river_margin` |

### 3.2 Earlier rules

Used up to version 1.1.0 (`ObjectFilter`) and still available.

#### Object generation

| Parameter | Default | When to change |
|---|---|---|
| `morph_operation` | `'eded'` | Morphological sequence before labeling: `'e'` = erosion, `'d'` = dilation. `'eded'` smooths boundaries without significantly changing object area. Use `'ed'` for a lighter pass. Rarely needs changing. |
| `min_back` | `100` | Fill interior holes ≤ this many pixels before labeling. Increase to `500` if objects have large internal gaps from SAR layover or shadow. |
| `connectivity` | `2` | `1` = 4-connected (cardinal only); `2` = 8-connected (includes diagonals). Keep `2` for flood mapping. |

#### DEM grid

The DEM must have the same grid as the flood map, otherwise
`add_depression_attributes` stops with an error. Use
`dem_path = align_rasters(dem, flood_map, output)` first, and the path it returns
afterwards.

#### Filter rules

**Rule 0 — Remove small objects**

| Parameter | Default | When to change |
|---|---|---|
| `threshold_px` | `50` | Objects with fewer than this many pixels are classified as noise. At 10 m: 50 px = 5,000 m². Increase to `200`–`500` in areas with many small false positives (urban, agricultural). Decrease if you need to map small water bodies. |

**Rule 1 — Identify large confirmed objects**

| Parameter | Default | When to change |
|---|---|---|
| `n_clusters` | `2` | Number of KMeans clusters in log-area space. Keep at `2` (small vs large). |
| `n_init` | `50` | KMeans restarts. Reduce to `10` for faster processing on large datasets; the quality difference is minimal. |

**Water levels** (`compute_object_attributes`, `build_reference_layer`)

| Parameter | Default | When to change |
|---|---|---|
| `n_std` | `1.0` | LWSE is the highest significant peak of the boundary elevations plus this many standard deviations of the elevations of that peak, as in Stage 4. `0` uses the peak alone. Use the same value in both functions. |

**Rule 3 — LWSE consistency**

| Parameter | Default | When to change |
|---|---|---|
| `threshold_high` | `None` (auto) | Auto = `max(mean + 2σ, 5.0 m)` of reference delta_LWSE. Override (e.g. `10.0`) if auto-thresholding is too aggressive and is removing true flood objects on hilly terrain. |
| `threshold_low` | `None` (auto) | Auto = `mean − 2σ`. Override if objects below a river's LWSE are being incorrectly retained. |
| `k_neighbors` | `5` | Number of reference LWSE segments used to estimate the local mean. Increase to `10` if the reference layer is sparse (few large flood objects). |
| `min_threshold` | `5.0` | Floor on `threshold_high` in metres. Prevents over-filtering on very flat terrain where LWSE variance is near zero. Lower to `2.0` in flat coastal areas; raise to `10.0` in mountainous terrain. |

**Rule 4 — Distance from confirmed flood**

| Parameter | Default | When to change |
|---|---|---|
| `distance_threshold` | `'auto'` | Auto uses KMeans to find the near/far gap in log-distance space. Override with a fixed pixel distance (e.g. `1300`) if auto-split produces poor results. |
| `reference_df` | `None` | Table from `build_reference_layer`. If given, distance is measured to the edge of the large objects instead of their centre. Recommended for large, irregular floods; the notebook uses it. |

---

## Stage 4 — Flood Depth Estimation

### 4.1 LWSE layers

| Parameter | Default | When to change |
|---|---|---|
| `n_points` | `200` | Boundary pixels per LWSE segment. Each segment's pixels are pooled to estimate one LWSE value via KDE. Decrease to `100` for finer spatial resolution on large flood objects; increase to `500` for smoother estimates and fewer segments. |
| `min_pixels` | `20` | Skip flood objects with fewer than this many pixels, in total or along the boundary. Increase to `50` if small objects are generating noisy LWSE estimates. |
| `k_neighbors` | `5` | Neighbours each LWSE point is compared with. A point is an outlier, and not used, if its difference from their mean lies outside mean ± 2 standard deviations of the differences of all points. In a water body with no more points than this, none is excluded. |
| `add_std` | `True` | LWSE is the highest significant peak of the boundary elevations. `True` adds the standard deviation of the elevations of that peak; `False` uses the peak alone. Without it, water levels, extent and depth are lower. |

### 4.2 Depth mapping

| Parameter | Default | When to change |
|---|---|---|
| `fieldName` | `'LWSE_new'` | The LWSE field to interpolate. `'LWSE_new'` leaves out the outliers (recommended). Use `'LWSE'` to compare against the raw estimate. |
| `by_unit` | `True` | Interpolates the water surface separately in each hydraulically connected unit, so ponds on high ground do not affect the valley. `False` makes one surface across all water bodies. |
| `tolerance` | `0.5` | Metres by which the ground between two water bodies may exceed the lower of their levels and still count as connected. Increase to `1.0` if roads or levees cut the floodplain into separate units; decrease if ponds are merged with the valley. Check with `outUnitRaster`. |
| `max_points` | `5` | Nearest LWSE points used at each pixel (with `by_unit=True`, of the same unit only). Increase for a smoother surface, decrease to keep it more local. `None` or `0` uses all points. |
| `power` | `2.0` | IDW distance-decay exponent for the LWSE surface. Increase to `3`–`4` to make the surface follow the nearest point more closely. |

---

## Common scenarios

### Flood from Sentinel-2 (optical, cloud-free)

Change in Section 0:
```python
START_DATE = '...'
END_DATE   = '...'
```

In Stage 1, search with a strict cloud filter and pick a Sentinel-2 scene:
```python
results = GEESearcher().search_all(AOI, START_DATE, END_DATE, max_cloud=10)
scenes  = results['s2']
```

Change in Stage 2:
```python
# leeFilt: skip (not needed for optical)
# imagePrep:
image_type     = 'optical'
nir_band_index = 4
# bimodalFit:
gamma      = '12 10 1.8 0.33'
image_type = 'optical'
# regionGrow:
threshold  = 0.10   # NIR reflectance [0-1]
```

### Very large flood (regional scale, > 10,000 km²)

```python
# region_split: larger tiles
tile_size = 8000
levels    = 5

# postProcess: keep more detail
minObject   = 50
minHoleSize = 50000

# generate_lwse_layers: coarser segments for efficiency
n_points = 500
```

### Small localised flood (< 10 km²)

```python
# region_split
tile_size = 2000
levels    = 3

# postProcess: preserve small objects
minObject   = 20
minHoleSize = 1000

# generate_lwse_layers: finer segments
n_points = 100
```

---

## Output files reference

| File | Stage | Description |
|---|---|---|
| `01_download/CaseS1_*.tif` | 1 | Sentinel-1 SAR backscatter, dB, VV + VH bands |
| `01_download/CaseJRC_*.tif` | 1 | JRC permanent water occurrence (0–100 %) |
| `01_download/CaseDEM_*.tif` | 1 | DEM in metres |
| `02_raw/S1_lee.tif` | 2 | Lee-filtered SAR image (dB) |
| `02_raw/rs_band.tif`, `jrc_seed.tif` | 2 | Image band and permanent-water seed on one grid (`imagePrep`) |
| `02_raw/water_connect.tif` | 2 | Initial water map from region grow |
| `02_raw/regions.shp` | 2 | Tiles used for threshold fitting |
| `02_raw/threshold.shp`, `threshold_filtered.shp` | 2 | Threshold per tile, before and after outlier removal |
| `02_raw/threshold_idw.tif` | 2 | Spatially varying threshold surface |
| `02_raw/flood.tif` | 2 | Flood map from the local thresholds, or from `valleyThreshold` (0/1; 255 = outside the image) |
| `02_raw/valley_histogram.csv` | 2 | Histogram used by `valleyThreshold` (only with that method) |
| `02_raw/flood_clean.tif` | 2 | Post-processed binary flood map |
| `03_filter/object_attributes.csv` | 3 | Per-object morphometric + elevation attributes |
| `03_filter/object_predict.csv` | 3 | Per-object filter results (predict values 0–7) |
| `03_filter/object_predict.shp` | 3 | Same as CSV but as point shapefile |
| `03_filter/flood_filtered.tif` | 3 | Commission-error-filtered binary flood mask |
| `04_grow/centroid_elev.shp` | 4 | Segment centroids with LWSE, `outlier` (0/1) and LWSE_new (empty for outliers) |
| `04_grow/FloodClass.tif` | 4 | Classification: 0 = dry, 1 = seed flood, 2 = grown flood |
| `04_grow/FloodDepth.tif` | 4 | Flood depth in metres (NaN where non-flood) |
| `04_grow/units.tif` | 4 | Connected units (`outUnitRaster`); 0 = main unit |
| `04_grow/lwse_used.shp` | 4 | Water levels with unit, outlier flag and the level used (`output_shapefile`) |
| `flood_extent_depth.png` | 4 | Figure of flood extent and depth |
