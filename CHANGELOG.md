# Changelog

All notable changes to FIMsens are recorded here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versioning follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Check this file before upgrading a production environment to a new tag.

## [Unreleased]

### Planned
- Programmatic scene-selection strategy for batch processing (nearest to flood
  peak, highest coverage, lowest cloud) — currently selection is only available
  through the interactive widget, which blocks unattended batch runs.
- QA / processing-metadata output alongside each result.
- Module renaming to match the method names (`raw` → SLAT,
  `filter` → FOR-Filter, `grow` → RS-FloodXDepth, `download` → discovery),
  with backwards-compatible aliases.
- Small test chip under `examples/data/` so the pipeline can be run without a
  Google Earth Engine account.

---

## [1.2.0] — 2026-12-23

### Added
- **`fimsens.filter.filter_flood_map`**: new rules for Stage 3, in one call. A water body
  is kept if the river flood can explain it: by its size, by the storage of the
  depression it lies in, by how far the flood would have to rise to reach it, and by the
  river system it drains to. There is no distance limit and no fixed water-level limit.
  Depression water is kept apart from the flood and does not enter Stage 4.
- The same rules for arrays: `label_objects`, `read_dem`, `load_rivers`,
  `classify_objects`, `class_map`, `flood_map`, `water_map`.
- `n_std` in `compute_object_attributes` and `build_reference_layer` (Stage 3): how
  many standard deviations are added to the water level (default 1, 0 = none).

### Changed
- The guides now use `filter_flood_map` for Stage 3. The earlier rules (`ObjectFilter`)
  remain available.
- The earlier rules now take water levels as Stage 4 does: the highest significant
  peak of the boundary elevations plus one standard deviation. Before, they used the
  most frequent elevation. The objects removed by their Rules 2 and 3 change.

### Documentation
- The example notebook uses the new Stage 3.

---

## [1.1.0] — 2026-12-22

### Added
- **`fimsens.raw.valleyThreshold`**: an alternative to the local thresholds in
  Stage 2. It uses one automatic threshold for the whole scene, the first deep valley
  of the VV or NIR histogram, after the initial threshold of
  [Kordelas et al. (2018)](https://doi.org/10.3390/rs10060910). The default method is unchanged.

---

## [1.0.2] — 2026-12-22

### Changed

- **`USGS 3DEP 10m` now comes from `USGS/3DEP/10m_collection`.** Earth Engine
  has deprecated `USGS/3DEP/10m`. The name to use in FIMsens is unchanged, but
  elevations can differ where USGS has newer surveys, so download the DEM again
  rather than mixing old and new files. In Goldsboro, NC, 9 % of the pixels
  differ by more than 0.5 m; the new data agree better with the state's 5 ft DEM
  (mean absolute difference 0.16 m instead of 0.30 m). The flooded area there
  stays the same and the mean depth falls from 1.38 to 1.18 m.

### Documentation

- The example notebook now maps one event from start to end with one Sentinel-1
  image (Goldsboro, NC, October 2016) and keeps the output of every step. It
  runs without clicking; choosing scenes on a map is optional.
- The examples pass `reference_df` to `rule4_filter_by_distance`, so the distance
  is measured to the edge of the large flood objects instead of their centre.

---

## [1.0.1] — 2026-12-22

The water-level estimation in `fimsens.grow` is revised.
**Flood extent and depth differ from 1.0.0 with the same inputs.** To reproduce
1.0.0, install that version. Re-run `generate_lwse_layers` as well as
`idw2Flood1`; do not combine files from the two versions.

### Changed

| | 1.0.0 | 1.0.1 |
|---|---|---|
| `max_points` (default) | 12 | 5 |
| `power` (default) | 3 | 2 |
| Significant KDE peak | density > 0.05 | prominence ≥ 10 % of the density maximum |
| Outlier | outside −2 / +3 sd of 5 neighbours | difference from the mean of 5 neighbours outside mean ± 2 sd of all differences, as in `fimsens.filter` Rule 3; not judged in units of 5 points or fewer |
| Outliers are | replaced with an interpolated level | excluded (`LWSE_new` is empty) |
| Flood map | as given | closed (3 × 3) first, also for the seeds of the growth |
| Boundary | outer contour | edges of interior holes too |
| Flood objects, units and growth | 8-connected | 4-connected |

- `connected_units(replace_outliers=...)` is now `exclude_outliers`.
- With `by_unit=False, max_points=None` the surface is no longer made by
  `gdal.Grid`.

### Added

- `generate_lwse_layers(add_std=True)`. `False` uses the KDE peak alone,
  without the standard deviation.
- Column `outlier` in the centroid file and in `output_shapefile`.

### Fixed

- `generate_lwse_layers` counted no-data (such as 255) in the flood map as
  flood.

### Checked against

Goldsboro, NC (Hurricane Matthew, 2016, 3 m), 794 aerial-photo points and 15
high-water marks:

| | Area (km²) | Omission | Commission | Accuracy | High-water marks, RMSE |
|---|---|---|---|---|---|
| 1.0.0 | 81.6 | 11.0 % | 17.4 % | 82.6 % | 1.62 m |
| 1.0.1, `add_std=True` | 77.9 | 12.1 % | 17.8 % | 81.9 % | 1.30 m |
| 1.0.1, `add_std=False` | 66.9 | 21.4 % | 16.5 % | 78.5 % | 1.71 m |

---

## [1.0.0] — 2026-12-21

`fimsens.grow` now interpolates water levels within hydraulically connected
units, from the 12 nearest points. **Flood extent and depth differ from 0.2.0
with the same inputs**; pass `by_unit=False, max_points=None` to `idw2Flood1` to
reproduce 0.2.0.

### ⚠ Breaking

- **`grow.idw2Flood1` interpolates per connected unit by default**
  (`by_unit=True`). Before, one IDW surface was made from all points by plan
  distance, so ponds on high ground raised the surface around them and flooded
  slopes that water could not reach. Existing calls run unchanged, but give
  different results.
- **`max_points` now works, in `idw2Flood` and `idw2Flood1`.** The default of 12
  was passed to GDAL's `invdist`, which ignores it unless a search radius is set
  too, so every earlier version used all points. Now the 12 nearest points are
  used (with `by_unit=True`, of the same unit). `max_points=None` or `0` uses all
  points.
- **The centroid shapefile needs the new columns `seed_x` / `seed_y`.** Files
  written by earlier versions raise a `ValueError` with instructions; re-run
  `generate_lwse_layers`, or pass `by_unit=False`.
- With `by_unit=True`, `idw_temp` and `output_shapefile` are results rather than
  scratch files: the water surface, and the LWSE points with `unit`, `spill`,
  `capped` and `level_used`.
- `numba` is a core dependency (it was optional).

### Added

- `idw2Flood1(by_unit, tolerance, k_neighbors, outUnitRaster)`.
- `grow.connected_units` — the partition and per-unit surface on plain arrays.
- `tests/test_grow_units.py` and `tests/test_postprocess.py`, the first automated
  tests.
- `download.merge_blocks`, and an optional image `footprint` in
  `direct_download` that skips tiles outside the scene.
- `download.GEEDownloader.fit_extent_to_images` — shrinks the AOI to the ground
  the selected images cover, so JRC and DEM downloads do not exceed it.

### Fixed

- **`raw.postProcess` counted no-data as water.** Pixels outside the image (255
  in `flood.tif`) became flood in `flood_clean.tif` and in every later result.
  Re-run scenes that do not fill their rectangle, such as an area of interest
  crossing the edge of the swath. Other scenes are not affected.
- **Growth could enter DEM no-data.** No-data values such as `-9999` or `-inf`
  satisfied `DEM < LWSE`. They are now treated as missing in `idw2Flood` and
  `idw2Flood1`.
- **Two scenes from the same date could overwrite each other.** Downloaded files
  were named with the first 18 characters of the scene ID, which are identical
  for many Sentinel-1 scenes. The full ID is used now, so file names are longer.

### Documentation

- The Quick Start code in the README and user guide failed: `region_split` was
  given the image instead of the 0/1 water map. Corrected there and in the
  example notebook, whose Stage 2 now runs in the right order, together with
  outdated function names, defaults and parameter descriptions in both guides.
- README introduces the new features and what changed since 0.2.0.
- Signatures in the user guide corrected to the order introduced in 0.2.0.

### Checked against

- `by_unit=False, max_points=None` equals stored 0.2.0 results pixel for pixel in
  two Sentinel-1 areas (US Midwest, 2019).
- Effect of the units alone, measured with `max_points=None`: in these two areas
  the flooded area changes by less than 2 %. In Goldsboro, NC (Hurricane
  Matthew, 2016, 3 m) it goes from 93.2 to 80.5 km², and the area grown outside
  the river valley from 14.9 to 3.4 km²; accuracy at 794 aerial-photo points is
  unchanged (82.4 % → 82.7 %).
- The default of 12 nearest points has only been tested on synthetic data.

### Known limitations

- Valley water levels are still low in the Goldsboro case: about 1 m below
  surveyed high-water marks, which record the peak two days before the image.
- The partition was checked in three areas only. In terrain cut up by levees,
  inspect `outUnitRaster` and adjust `tolerance`.

---

## [0.2.0] — 2026-08-18

First release after a full audit of the merge from `Components_v1` into the
package. 96 of 105 shared functions were byte-identical in logic; the nine that
differed were reviewed individually and two real defects were fixed.

### ⚠ Breaking

- **The package is renamed `fimsense` → `fimsens`.** Update imports:
  `import fimsense` → `import fimsens`. The project's formal name is FIMsens.
- **`grow.generate_lwse_layers` parameter order changed.** The two output paths
  moved ahead of the tuning parameters so the latter could take defaults:
  `(input_image, dem_path, output_boundary_path, output_centroid_path, n_points=200, min_pixels=20, k_neighbors=5)`.
  Callers using keyword arguments are unaffected; positional callers must be
  updated. A guard raises `TypeError` naming this change if an output path is
  not a string.
- **`grow.idw2Flood1` parameter order changed.** `fieldName` moved from second
  position to the end and now defaults to `'LWSE_new'`. A guard raises
  `ValueError` if `demName` does not point to an existing file, which is what
  the old positional order produces.
- **`raw.leeFilt` now defaults to `db_input=True`.** Earth Engine's
  `COPERNICUS/S1_GRD` collection is log-scaled — VV/VH are in dB — so this
  matches what `fimsens.download` produces. The previous default of `False`, and
  the docstring claiming GEE exports linear power, were both wrong.
- The `fimsens-gui` console script is removed. The GUI was never packaged, so
  the command only ever raised `ModuleNotFoundError`. It now lives at
  `gui/fimsens_gui.py` and is run directly; see `gui/README.md`.
- `raw.utils.create_message` is removed (dead code, never called).

### Fixed

- **`filter.ObjectFilter.save_results` silently changed units.** Numeric columns
  above 1e9 are divided by 1e6 to fit the shapefile field width, which in
  practice affects the volume columns `depre_vol` and `depth_vol`. Because the
  scaling is data-dependent, the same column was m³ for a small study area and
  million-m³ for a large one, with nothing in the file to distinguish them.
  Scaled columns are now renamed to carry the unit (`depth_vMm3`, `depre_vMm3`,
  generic fallback `<8 chars>_M`), the removed notice is printed again,
  coordinate columns are excluded from scaling, and name collisions are
  deduplicated before DBF truncation. The CSV was and remains unscaled.
- **`grow.idw2Flood` / `idw2Flood1` assumed a north-up DEM without checking.**
  Both difference the interpolated LWSE surface against the DEM array
  pixel-by-pixel, which is meaningless on a rotated grid. `_require_north_up()`
  now raises with a pointer to `filter.align_rasters`.
- Missing-dependency errors now say what to install. `import fimsens.raw`
  without GDAL previously raised a bare `No module named 'osgeo'`; it now
  explains that GDAL is not pip-installable and gives the conda command.
  Similarly for the `[gee]` and `[viz]` extras. Unrecognised import errors are
  re-raised untouched so real bugs are not disguised.

### Changed

- Default values added, so most calls no longer need every parameter spelled
  out: `filterOutliers(BC=0.555)`, `region_split(threshold=0.3, tile_size=5000,
  levels=4)`, `interpFlood(power=2.0)`, `imagePrep(threshold=20)`,
  `idw2Flood(max_points=12, power=3.0)`,
  `generate_lwse_layers(n_points=200, min_pixels=20, k_neighbors=5)`.
- `raw.bimodalFit(gamma=...)` now defaults to `None` and derives the initial
  parameters from `image_type` via the new `GAMMA_INIT` mapping
  (`'SAR'` → `'18 31 1 2'`, `'optical'` → `'12 10 1.8 0.33'`). A hard-coded
  default would silently disagree with `image_type`. An unknown `image_type`
  now raises instead of quietly taking the SAR branch.
- `raw.regionGrow(threshold=...)` deliberately keeps **no** default. The correct
  value depends on sensor and polarisation (−15 to −18 dB for S1 VV, −20 to −23
  for VH, 0.08–0.12 for optical NIR), and a wrong one fails silently — −15 on
  optical NIR data is always true and classifies the whole scene as flood.
- `imagePrep(threshold=20)` — JRC occurrence percentage for the permanent-water
  seed, established experimentally. Lower it for narrow rivers, where mixed
  pixels dilute occurrence and the channel can otherwise be left without seeds.
- Docstring coverage went from 63/78 to **78/78 public functions**.
- Repository reorganised: `docs/` (user guide, parameter guide), `examples/`,
  `tests/`, `gui/`. `environment.yml` added for conda-based setup.

### Documentation

- README installation section rewritten around `environment.yml` +
  `pip install -e . --no-deps`, explaining why GDAL forces conda and why
  `--no-deps` matters.
- Fixed the repository URL in both READMEs — they pointed at a
  non-existent account, so `git clone` copied from the README failed.
- The Quick Start download example called `GEESearcher.search()` and
  `GEEDownloader.direct_download()`, neither of which exists. Replaced with the
  real entry points and a pointer to the example notebook.
- The Quick Start called `regionGrow(threshold=0.05)` — an optical value applied
  to SAR data, i.e. exactly the silent failure the required-parameter decision
  above is meant to prevent.

---

## [0.1.0] — 2026-06-07

Initial release: the `Components_v1` scripts merged into an installable package.
