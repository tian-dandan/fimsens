"""
fimsens.grow — Flood growing and depth estimation.

Functions
---------
generate_lwse_layers : binary flood raster + DEM → boundary & centroid shapefiles
                       with Local Water Surface Elevation (LWSE) per segment.
idw2Flood1           : LWSE surface per hydraulically connected unit + region-grow
                       → depth map and 3-class flood raster.
idw2Flood            : one IDW surface from all LWSE points → flood depth raster.
connected_units      : the unit partition used by idw2Flood1, on plain arrays.
"""

from .._deps import helpful_import

with helpful_import("grow"):
    from .flood_lwse import generate_lwse_layers
    from .idw2flood import idw2Flood, idw2Flood1, raster_to_polygons
    from .units import connected_units

__all__ = [
    "generate_lwse_layers",
    "idw2Flood",
    "idw2Flood1",
    "raster_to_polygons",
    "connected_units",
]
