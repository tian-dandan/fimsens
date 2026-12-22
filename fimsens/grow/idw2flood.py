"""
idw2flood.py
------------
IDW interpolation of LWSE point shapefile → flood depth and classification rasters.

Two entry points:
  idw2Flood   – depth-only: LWSE surface minus DEM elevation.
  idw2Flood1  – depth + region-grow: seed mask expanded by DEM < LWSE condition.
                Since 1.0.0 the surface is interpolated separately within each
                hydraulically connected unit (see units.py).
"""

import os
from osgeo import gdal, ogr, osr
import geopandas as gpd
import numpy as np
import pyproj
from scipy import ndimage

from .units import check_max_points, connected_units, idw_by_unit


def _read_dem(dataset):
    """DEM band as float, with no-data and non-finite cells set to NaN."""
    band = dataset.GetRasterBand(1)
    dem = band.ReadAsArray()
    if dem.dtype != np.float64:
        dem = dem.astype(np.float32)
    nodata = band.GetNoDataValue()
    if nodata is not None and not np.isnan(nodata):
        dem[dem == dem.dtype.type(nodata)] = np.nan
    dem[~np.isfinite(dem)] = np.nan
    return dem


def _write_raster(path, array, geotransform, projection, gdal_type, nodata=None):
    if os.path.exists(path):
        os.remove(path)
    rows, cols = array.shape
    ds = gdal.GetDriverByName('GTiff').Create(path, cols, rows, 1, gdal_type)
    ds.SetGeoTransform(geotransform)
    ds.SetProjection(projection)
    band = ds.GetRasterBand(1)
    if nodata is not None:
        band.SetNoDataValue(nodata)
    band.WriteArray(array)
    ds = None


def _require_north_up(geotransform, dem_path: str, caller: str) -> None:
    """
    Reject a DEM whose geotransform carries rotation (shear) terms.

    Both IDW functions difference the interpolated LWSE surface against the DEM
    array pixel-by-pixel (``lwse - demData``).  That is only meaningful when the
    two arrays sit on the same grid, which in turn requires the DEM to be
    north-up: ``gdal.Grid`` always writes an axis-aligned raster, so a rotated
    DEM would be silently differenced against a surface it does not align with.

    Every raster produced by :mod:`fimsens.download` is north-up by
    construction (the GEE tile requests hard-code ``shearX``/``shearY`` to 0 and
    the mosaic step goes through ``gdal.Warp``), so this guard only fires for
    externally supplied DEMs.
    """
    if geotransform[2] != 0 or geotransform[4] != 0:
        raise ValueError(
            f"[{caller}] DEM has a rotated geotransform (shear terms "
            f"{geotransform[2]}, {geotransform[4]}): {dem_path}\n"
            f"{caller} assumes a north-up grid — the IDW surface and the DEM "
            f"are differenced pixel-by-pixel, which is meaningless on a rotated "
            f"grid.\nReproject the DEM onto the flood-map grid first:\n\n"
            f"    from fimsens.filter import align_rasters\n"
            f"    demName = align_rasters(demName, fim_raster, 'dem_aligned.tif')\n"
        )


def reproject_shapefile(input_shapefile, snap_raster_file, output_shapefile):
    """Reproject a shapefile to match the CRS of a raster and save the result."""
    src_ds = ogr.Open(input_shapefile)
    src_layer = src_ds.GetLayer()
    src_crs = src_layer.GetSpatialRef()

    raster_ds = gdal.Open(snap_raster_file)
    raster_projection = raster_ds.GetProjection()
    raster_crs = osr.SpatialReference()
    raster_crs.ImportFromWkt(raster_projection)

    transformer = pyproj.Transformer.from_crs(
        src_crs.ExportToProj4(), raster_crs.ExportToProj4(), always_xy=True
    )

    driver = ogr.GetDriverByName('ESRI Shapefile')
    output_ds = driver.CreateDataSource(output_shapefile)
    output_layer = output_ds.CreateLayer('reprojected', geom_type=ogr.wkbPoint)

    src_layer_defn = src_layer.GetLayerDefn()
    for i in range(src_layer_defn.GetFieldCount()):
        field_defn = src_layer_defn.GetFieldDefn(i)
        output_layer.CreateField(field_defn)

    for feature in src_layer:
        geom = feature.GetGeometryRef()
        x, y = geom.GetX(), geom.GetY()
        new_x, new_y = transformer.transform(x, y)

        new_geom = ogr.Geometry(ogr.wkbPoint)
        new_geom.SetPoint(0, new_x, new_y)

        new_feature = ogr.Feature(output_layer.GetLayerDefn())
        new_feature.SetGeometry(new_geom)
        for i in range(feature.GetFieldCount()):
            new_feature.SetField(i, feature.GetField(i))

        output_layer.CreateFeature(new_feature)
        new_feature = None

    src_ds = None
    output_ds = None
    print(f"Reprojected shapefile saved to {output_shapefile}")


def _region_grow(seed_mask, dem, lwse):
    """
    Seeds plus every pixel 8-connected to one through pixels with DEM < LWSE.

    DEM no-data (NaN) never floods.
    """
    with np.errstate(invalid="ignore"):
        labels, n = ndimage.label(seed_mask | (dem < lwse), structure=np.ones((3, 3), dtype=int))
    wet = np.zeros(n + 1, dtype=bool)
    wet[np.unique(labels[seed_mask])] = True
    wet[0] = False
    return wet[labels]


def _single_surface(points_path, field, surface_path, geotransform, projection, shape,
                    power, max_points):
    """
    One IDW surface across all points, written to *surface_path*.

    All points: gdal.Grid, exactly as before 1.0.0. Nearest points: our own
    search, because GDAL's ``invdist`` silently ignores max_points unless a
    search radius is set as well.
    """
    max_points = check_max_points(max_points)
    x0, dx, _, y0, _, dy = geotransform
    rows, cols = shape
    if max_points is None:
        ds = gdal.Grid(surface_path, points_path, format='GTiff',
                       outputBounds=[x0, y0 + rows * dy, x0 + cols * dx, y0],
                       width=cols, height=rows, outputType=gdal.GDT_Float32,
                       algorithm=f'invdist:power={power}:smoothing=0.0', zfield=field)
        surface = ds.GetRasterBand(1).ReadAsArray()
        ds = None
        return surface
    points = gpd.read_file(points_path)
    points = points[np.isfinite(points[field])]
    # distances are measured from pixel centres
    yx = np.column_stack([(y0 - points.geometry.y) - abs(dy) / 2,
                          (points.geometry.x - x0) - abs(dx) / 2])
    surface = idw_by_unit(np.zeros(shape, np.int32), np.array([0]), np.array([len(points)]), yx,
                          points[field].to_numpy(dtype=float), (abs(dy), abs(dx)), power, max_points)
    _write_raster(surface_path, surface, geotransform, projection, gdal.GDT_Float32)
    return surface


def _surface_by_unit(fcName, fieldName, dem, seed_mask, geotransform, projection,
                     surface_path, points_path, unit_path, tolerance, power, k_neighbors,
                     max_points):
    """Read the LWSE points, run connected_units() and write its by-products."""
    points = gpd.read_file(fcName)
    source = 'LWSE' if fieldName == 'LWSE_new' else fieldName
    missing = {source, 'seed_x', 'seed_y'} - set(points.columns)
    if missing:
        raise ValueError(
            f"idw2Flood1(by_unit=True): {fcName} has no column "
            f"{', '.join(sorted(missing))}.\nRe-create it with "
            f"generate_lwse_layers() from fimsens 1.0.0 or later, or pass "
            f"by_unit=False to interpolate one surface across all water bodies."
        )
    points = points[np.isfinite(points[source])].reset_index(drop=True)
    if points.empty:
        raise ValueError(f"idw2Flood1(): no valid {source} value in {fcName}.")

    seed_x, seed_y = points['seed_x'].to_numpy(), points['seed_y'].to_numpy()
    if points.crs is not None:
        to_dem = pyproj.Transformer.from_crs(points.crs, projection, always_xy=True)
        seed_x, seed_y = to_dem.transform(seed_x, seed_y)
        points = points.to_crs(projection)

    objects, _ = ndimage.label(seed_mask, structure=np.ones((3, 3), dtype=int))
    x0, dx, _, y0, _, dy = geotransform
    rows, cols = objects.shape
    r = np.floor((seed_y - y0) / dy).astype(int)
    c = np.floor((seed_x - x0) / dx).astype(int)
    inside = (r >= 0) & (r < rows) & (c >= 0) & (c < cols)
    object_id = np.zeros(len(points), dtype=np.int64)
    object_id[inside] = objects[r[inside], c[inside]]
    # Seeds resampled to another grid may lose the exact pixel: look around it.
    for i in np.flatnonzero(inside & (object_id == 0)):
        near = objects[max(r[i] - 2, 0):r[i] + 3, max(c[i] - 2, 0):c[i] + 3]
        near = near[near > 0]
        if near.size:
            object_id[i] = np.bincount(near).argmax()
    if not (object_id > 0).any():
        raise ValueError(
            "idw2Flood1(): none of the LWSE points lies on a seed pixel. "
            "fcName and floodSeedRaster must come from the same flood map.")
    if (object_id == 0).any():
        print(f"  {int((object_id == 0).sum())} LWSE points are not on a seed object — ignored.")

    points = points[object_id > 0].reset_index(drop=True)
    points['row'] = (points.geometry.y.to_numpy() - y0) / dy
    points['col'] = (points.geometry.x.to_numpy() - x0) / dx
    table = points[['row', 'col']].assign(object_id=object_id[object_id > 0],
                                          level=points[source])
    surface, unit, used = connected_units(
        dem, objects, table, pixel_size=(abs(dy), abs(dx)), tolerance=tolerance,
        power=power, k_neighbors=k_neighbors, replace_outliers=fieldName != 'LWSE',
        max_points=max_points)

    for name in ('unit', 'spill', 'capped', 'level_used'):
        points[name] = used[name]
    points.to_file(points_path)
    _write_raster(surface_path, surface, geotransform, projection, gdal.GDT_Float32,
                  nodata=float('nan'))
    if unit_path is not None:
        _write_raster(unit_path, unit, geotransform, projection, gdal.GDT_Int32, nodata=-1)
    print(f"  {int(used['unit'].max()) + 1} hydraulically connected units; "
          f"{int((used['unit'] == 0).sum())} of {len(used)} LWSE points in the main unit, "
          f"{int(used['capped'].sum())} capped at a spill elevation.")
    return surface


def idw2Flood(fcName, fieldName, demName, outRaster, idw_temp, output_shapefile,
              max_points=12, power=3.0):
    """
    IDW interpolation of LWSE → flood depth raster (LWSE − DEM, NaN where LWSE < DEM).

    Parameters
    ----------
    fcName           : str   Input LWSE point shapefile.
    fieldName        : str   Field name for LWSE values (e.g. 'LWSE_new').
    demName          : str   DEM raster path. Must be north-up — see
                             _require_north_up().
    outRaster        : str   Output flood depth GeoTIFF path.
    idw_temp         : str   Temporary IDW raster path.
    output_shapefile : str   Temporary reprojected shapefile path.
    max_points       : int   Nearest points used at each pixel. Default 12. Raise
                             it for a smoother surface; lower it to keep the surface
                             more local. None (or 0) uses all points.
    power            : float IDW distance-decay exponent for the LWSE surface.
                             Default 3.0. Higher (4-5) makes the surface follow
                             individual LWSE points closely, useful in
                             topographically complex terrain; lower (2) gives a
                             smoother, more regionally averaged surface, better
                             for flat floodplains.
                             Note: the THRESHOLD interpolation in
                             fimsens.raw.interpFlood defaults to 2.0 — the two
                             are intentionally different, not a typo.
    """
    dem = gdal.Open(demName)
    demData = _read_dem(dem)
    dem__prj = dem.GetProjection()
    geotransform = dem.GetGeoTransform()
    _require_north_up(geotransform, demName, "idw2Flood")

    cols = dem.RasterXSize
    rows = dem.RasterYSize

    reproject_shapefile(fcName, demName, output_shapefile)

    idwRaster = _single_surface(output_shapefile, fieldName, idw_temp, geotransform,
                                dem__prj, (rows, cols), power, max_points)
    result_array = np.where(idwRaster >= demData, idwRaster - demData, np.nan)

    if os.path.exists(outRaster):
        os.remove(outRaster)
    driver = gdal.GetDriverByName('GTiff')
    outds = driver.Create(outRaster, cols, rows, 1, gdal.GDT_Float32)
    outds.SetGeoTransform(geotransform)
    outds.SetProjection(dem__prj)
    out_band = outds.GetRasterBand(1)
    out_band.WriteArray(result_array)
    out_band.SetNoDataValue(float('nan'))
    outds = None
    print(f"Flood depth raster saved: {outRaster}")


def idw2Flood1(fcName, demName, floodSeedRaster, idw_temp, outRaster, outClassRaster,
               output_shapefile, alignedSeedRaster,
               fieldName='LWSE_new', max_points=12, power=3.0, flood_class=1,
               by_unit=True, tolerance=0.5, k_neighbors=5, outUnitRaster=None):
    """
    LWSE surface + region-grow → flood depth map and 3-class classification raster.

    By default the surface is interpolated separately within each hydraulically
    connected unit, so a pond on high ground keeps its own level and neither
    raises the valley water surface nor is lowered by it. The method is
    described in :mod:`fimsens.grow.units`. ``by_unit=False`` interpolates one
    surface across all water bodies; together with ``max_points=None`` it
    reproduces versions before 1.0.0.

    Class values in outClassRaster:
        1 = seed flood (confirmed)
        2 = grown flood (DEM < LWSE, connected to seed)
        0 = non-flood

    .. note::
       The parameter order changed on 2026-08-18: ``fieldName`` moved from
       second position to the end so it could take a default (Python requires
       defaulted parameters to come last). Call this function with KEYWORD
       arguments. Positional callers written against the old order will pass
       the field name where demName is expected.

    Parameters
    ----------
    fcName            : str   Input LWSE point shapefile.
    demName           : str   DEM raster path. Must be north-up — see
                              _require_north_up().
    floodSeedRaster   : str   Binary seed flood raster (flood pixels = flood_class).
    idw_temp          : str   Output path of the interpolated water surface.
    outRaster         : str   Output flood depth GeoTIFF path.
    outClassRaster    : str   Output 3-class classification raster path.
    output_shapefile  : str   Output path of the LWSE points in the DEM's CRS.
                              With by_unit=True it also holds, per point, the
                              ``unit``, the ``spill`` elevation, whether the
                              level was ``capped`` and the ``level_used``.
    alignedSeedRaster : str   Temporary aligned seed raster path.
    fieldName         : str   Field holding LWSE values. Default 'LWSE_new',
                              the outlier-filtered version. Use 'LWSE' to
                              compare against the raw estimate.
                              With by_unit=True, 'LWSE_new' means: take 'LWSE'
                              and replace outliers within each unit. The column
                              itself is not read, because its replacements mix
                              points of different water bodies.
    max_points        : int   Nearest points used at each pixel. Default 12. Raise
                              it for a smoother surface; lower it to keep the surface
                              more local. None (or 0) uses all points. With
                              by_unit=True only points of the pixel's own unit
                              count.
    power             : float IDW distance-decay exponent for the LWSE surface.
                              Default 3.0. Higher (4-5) follows individual LWSE
                              points closely, useful in complex terrain; lower
                              (2) gives a smoother regional surface, better for
                              flat floodplains.
                              Note: fimsens.raw.interpFlood interpolates a
                              different surface and defaults to 2.0 — the two
                              are intentionally different, not a typo.
    flood_class       : int   Pixel value in floodSeedRaster that marks seeds (default 1).
    by_unit           : bool  Interpolate within hydraulically connected units.
                              Default True.
    tolerance         : float Metres by which the ground between two water
                              bodies may exceed the lower of their levels and
                              still count as connected. Default 0.5. It bridges
                              roads and levees that have culverts or bridges in
                              reality; 0 splits floodplains at every
                              embankment in the DEM.
    k_neighbors       : int   Neighbours for outlier replacement within a unit.
                              Default 5.
    outUnitRaster     : str   Optional output raster of unit numbers (0 = main
                              unit, -1 = no data).
    """
    if not isinstance(demName, str) or not os.path.exists(demName):
        raise ValueError(
            f"idw2Flood1(): demName does not point to an existing file: "
            f"{demName!r}.\nIf that looks like a field name rather than a "
            f"path, this call is using the OLD parameter order: fieldName "
            f"moved from second position to the end on 2026-08-18, so the "
            f"second positional argument is now demName. Update this call to "
            f"use keyword arguments."
        )
    dem = gdal.Open(demName)
    demData = _read_dem(dem)
    dem_proj = dem.GetProjection()
    geotransform = dem.GetGeoTransform()
    _require_north_up(geotransform, demName, "idw2Flood1")
    cols, rows = dem.RasterXSize, dem.RasterYSize

    min_x = geotransform[0]
    max_x = min_x + cols * geotransform[1]
    max_y = geotransform[3]
    min_y = max_y + rows * geotransform[5]
    out_bounds = [min_x, min_y, max_x, max_y]

    warp_options = gdal.WarpOptions(
        format='GTiff',
        dstSRS=dem_proj,
        outputBounds=out_bounds,
        width=cols,
        height=rows,
        resampleAlg=gdal.GRA_NearestNeighbour,
        dstNodata=9999,
    )
    gdal.Warp(alignedSeedRaster, floodSeedRaster, options=warp_options)

    floodSeedDS = gdal.Open(alignedSeedRaster)
    floodSeed = floodSeedDS.GetRasterBand(1).ReadAsArray()
    floodSeedDS = None

    seed_mask = floodSeed == flood_class

    if by_unit:
        lwse = _surface_by_unit(
            fcName, fieldName, demData, seed_mask, geotransform, dem_proj,
            idw_temp, output_shapefile, outUnitRaster, tolerance, power, k_neighbors,
            max_points)
    else:
        reproject_shapefile(fcName, demName, output_shapefile)
        lwse = _single_surface(output_shapefile, fieldName, idw_temp, geotransform,
                               dem_proj, (rows, cols), power, max_points)

    grown_mask = _region_grow(seed_mask, demData, lwse)

    depth_map = np.full_like(demData, np.nan, dtype=float)
    depth_map[seed_mask] = np.maximum(0, lwse[seed_mask] - demData[seed_mask])
    depth_map[grown_mask & ~seed_mask] = lwse[grown_mask & ~seed_mask] - demData[grown_mask & ~seed_mask]

    class_map = np.zeros_like(demData, dtype=np.uint8)
    class_map[seed_mask] = 1
    class_map[grown_mask & ~seed_mask] = 2

    driver = gdal.GetDriverByName('GTiff')

    if os.path.exists(outRaster):
        os.remove(outRaster)
    outds = driver.Create(outRaster, cols, rows, 1, gdal.GDT_Float32)
    outds.SetGeoTransform(geotransform)
    outds.SetProjection(dem_proj)
    outds.GetRasterBand(1).WriteArray(depth_map)
    outds.GetRasterBand(1).SetNoDataValue(float('nan'))
    outds = None

    if os.path.exists(outClassRaster):
        os.remove(outClassRaster)
    classds = driver.Create(outClassRaster, cols, rows, 1, gdal.GDT_Byte)
    classds.SetGeoTransform(geotransform)
    classds.SetProjection(dem_proj)
    classds.GetRasterBand(1).WriteArray(class_map)
    classds = None

    print("Flood depth and classification rasters saved.")


def raster_to_polygons(input_raster_path, output_vector_path, field_name="class"):
    """Convert a classified raster (e.g., 3-class flood map) into polygons."""
    src_ds = gdal.Open(input_raster_path)
    band = src_ds.GetRasterBand(1)

    drv = ogr.GetDriverByName("ESRI Shapefile")
    if os.path.exists(output_vector_path):
        drv.DeleteDataSource(output_vector_path)
    out_ds = drv.CreateDataSource(output_vector_path)
    srs = osr.SpatialReference()
    srs.ImportFromWkt(src_ds.GetProjection())
    out_layer = out_ds.CreateLayer("flood_polygons", srs=srs, geom_type=ogr.wkbPolygon)

    field_defn = ogr.FieldDefn(field_name, ogr.OFTInteger)
    out_layer.CreateField(field_defn)

    gdal.Polygonize(band, None, out_layer, 0, [], callback=None)

    src_ds = None
    out_ds = None
    print(f"Raster polygonized to: {output_vector_path}")
