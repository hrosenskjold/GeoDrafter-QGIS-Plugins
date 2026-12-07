# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""From a position to a catchment outline: raster access (GDAL) around the numpy core.

No QGIS classes here; polygons are handed over as WKB.
"""

import numpy as np
from osgeo import gdal, ogr

from . import d8


class NoDataHere(Exception):
    """The position is outside the precomputed data."""


class RegionRasters:
    """The flow direction and flow accumulation rasters of one region, read in windows."""

    def __init__(self, pointer_path, accumulation_path, accumulation_encoding="cells"):
        self._encoding = accumulation_encoding
        try:
            self._pointer = gdal.Open(pointer_path)
            self._accumulation = gdal.Open(accumulation_path)
        except RuntimeError as exc:     # GDAL with exceptions switched on
            raise IOError(str(exc))
        if self._pointer is None or self._accumulation is None:
            raise IOError("cannot open %s / %s" % (pointer_path, accumulation_path))
        gt = self._pointer.GetGeoTransform()
        rows, cols = self._pointer.RasterYSize, self._pointer.RasterXSize
        same = (self._accumulation.RasterYSize == rows and self._accumulation.RasterXSize == cols
                and np.allclose(self._accumulation.GetGeoTransform(), gt))
        if not same or gt[2] != 0 or gt[4] != 0 or abs(gt[1] + gt[5]) > 1e-9:
            raise IOError("flow direction and accumulation rasters do not share a north-up grid")
        self.grid = d8.Grid(gt[0], gt[3], gt[1], rows, cols)

    def read_pointer(self, row0, col0, n_rows, n_cols):
        return self._pointer.GetRasterBand(1).ReadAsArray(col0, row0, n_cols, n_rows)

    def read_accumulation(self, row0, col0, n_rows, n_cols):
        """Approximate upstream cell counts (float); 0 = outside the data."""
        stored = self._accumulation.GetRasterBand(1).ReadAsArray(col0, row0, n_cols, n_rows)
        return d8.decode_accumulation(stored, self._encoding)

    def close(self):
        self._pointer = None
        self._accumulation = None


class Delineation:
    """A traced catchment: outline parts as WKB (data CRS), size and where it was started."""

    def __init__(self, wkb_parts, cells, cell_size, outlet, moved, at_data_edge):
        self.wkb_parts = wkb_parts
        self.cells = cells
        self.area_m2 = cells * cell_size * cell_size
        self.outlet = outlet                # centre of the outlet cell (x, y)
        self.moved = moved                  # distance from the asked position to the outlet cell centre
        self.at_data_edge = at_data_edge


def _memory_vector():
    driver = ogr.GetDriverByName("Memory")
    if driver is not None:
        return driver.CreateDataSource("")
    return gdal.GetDriverByName("MEM").Create("", 0, 0, 0, gdal.GDT_Unknown)   # GDAL 3.11+


def mask_to_wkb(mask, x0, y0, cell):
    """Outline(s) of the True cells as a list of polygon WKB (may touch at corners)."""
    rows, cols = mask.shape
    raster = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
    raster.SetGeoTransform((x0, cell, 0.0, y0, 0.0, -cell))
    band = raster.GetRasterBand(1)
    band.WriteArray(mask.astype(np.uint8))
    vector = _memory_vector()
    layer = vector.CreateLayer("catchment", None, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, ["8CONNECTED=8"])
    parts = []
    layer.ResetReading()
    for feature in layer:
        geometry = feature.GetGeometryRef()
        if geometry is not None and not geometry.IsEmpty():
            parts.append(bytes(geometry.ExportToWkb()))
    return parts


def delineate(rasters, x, y, search_radius=0):
    """Catchment of the position (x, y) in the data CRS.

    With ``search_radius`` > 0 (cells) the outlet moves to the nearest cell of the
    largest flow path within that distance (see d8.stream_cell).
    """
    grid = rasters.grid
    cell = grid.cell_at(x, y)
    if cell is None:
        raise NoDataHere()
    row, col = cell
    reach = int(search_radius) + 1
    r0, c0 = max(row - reach, 0), max(col - reach, 0)
    r1, c1 = min(row + reach + 1, grid.rows), min(col + reach + 1, grid.cols)
    accumulation = rasters.read_accumulation(r0, c0, r1 - r0, c1 - c0)
    if search_radius > 0:
        best = d8.stream_cell(accumulation, row - r0, col - c0, int(search_radius))
        if best is None:
            raise NoDataHere()
        row, col = best[0] + r0, best[1] + c0
    if accumulation[row - r0, col - c0] <= 0:
        raise NoDataHere()
    catchment = d8.trace(rasters.read_pointer, grid.rows, grid.cols, row, col)
    ox, oy = grid.window_origin(catchment.row0, catchment.col0)
    parts = mask_to_wkb(catchment.mask, ox, oy, grid.cell)
    outlet = grid.center(row, col)
    moved = float(np.hypot(outlet[0] - x, outlet[1] - y))
    return Delineation(parts, catchment.cells, grid.cell, outlet, moved, catchment.at_data_edge)
