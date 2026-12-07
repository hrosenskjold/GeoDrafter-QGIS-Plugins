"""Tests for GeoDrafter Catchment.

The tracing and the data index are pure Python/numpy; the raster access needs GDAL and the
plugin test needs python3-qgis.
"""

import json
import os

import pytest

from conftest import ROOT, needs_qgis

np = pytest.importorskip("numpy")

PLUGIN_DIR = os.path.join(ROOT, "plugins", "geodrafter_catchment")
SOURCE_KEY = "geodrafter/catchment/data_source"

# a valley running south along column MID, a ridge across at row RIDGE, sea from row SEA
ROWS, COLS, CELL, MID, RIDGE, SEA = 160, 120, 10.0, 60, 20, 150
X0, Y0 = 500000.0, 6300000.0


def test_metadata_ok():
    from geodrafter_common.metadata import check_metadata, read_metadata
    meta = read_metadata(PLUGIN_DIR)
    assert check_metadata(meta) == []
    assert meta["name"] == "GeoDrafter Catchment"
    assert meta["homepage"] == "https://geodrafter.com/qgis/catchment/"
    assert meta["experimental"] == "True"
    assert os.path.isfile(os.path.join(PLUGIN_DIR, meta["icon"]))


def _valley():
    """(pointer, upstream cell counts) of the synthetic terrain."""
    from geodrafter_catchment import d8
    rr, cc = np.mgrid[0:ROWS, 0:COLS]
    z = np.abs(cc - MID) * 1.0 - np.abs(rr - RIDGE) * 0.5 + 1000.0
    land = rr < SEA
    pointer = np.zeros((ROWS, COLS), dtype=np.uint8)
    best = np.zeros((ROWS, COLS))
    for d_row, d_col, code in d8.D8:
        nz = np.full((ROWS, COLS), np.inf)
        r_from = slice(max(0, -d_row), ROWS - max(0, d_row))
        c_from = slice(max(0, -d_col), COLS - max(0, d_col))
        r_to = slice(max(0, d_row), ROWS - max(0, -d_row))
        c_to = slice(max(0, d_col), COLS - max(0, -d_col))
        nz[r_from, c_from] = z[r_to, c_to]
        drop = (z - nz) / np.hypot(d_row, d_col)
        better = drop > best + 1e-12
        pointer[better] = code
        best[better] = drop[better]
    pointer[~land] = 0
    step = {code: (d_row, d_col) for d_row, d_col, code in d8.D8}
    acc = np.where(land, 1, 0).astype(np.int64)
    for flat in np.argsort(-z, axis=None, kind="stable"):
        r, c = divmod(int(flat), COLS)
        code = int(pointer[r, c])
        if code and land[r, c]:
            r2, c2 = r + step[code][0], c + step[code][1]
            if 0 <= r2 < ROWS and 0 <= c2 < COLS and land[r2, c2]:
                acc[r2, c2] += acc[r, c]
    return pointer, acc


def _walks_to(pointer, row, col):
    """Independent count: follow every cell downstream and see whether it passes (row, col)."""
    from geodrafter_catchment import d8
    step = {code: (d_row, d_col) for d_row, d_col, code in d8.D8}
    count = 0
    for start_r in range(pointer.shape[0]):
        for start_c in range(pointer.shape[1]):
            r, c = start_r, start_c
            for _ in range(pointer.size):
                if (r, c) == (row, col):
                    count += 1
                    break
                code = int(pointer[r, c])
                if not code:
                    break
                r, c = r + step[code][0], c + step[code][1]
                if not (0 <= r < pointer.shape[0] and 0 <= c < pointer.shape[1]):
                    break
    return count


def test_upstream_mask_is_what_walks_to_the_outlet():
    from geodrafter_catchment import d8
    pointer, acc = _valley()
    for outlet in ((100, MID), (60, MID + 7), (RIDGE - 5, MID)):
        mask = d8.upstream_mask(pointer, *outlet)
        assert mask[outlet]
        assert int(mask.sum()) == _walks_to(pointer, *outlet) == int(acc[outlet])


def test_trace_in_windows_equals_the_whole_raster():
    from geodrafter_catchment import d8
    pointer, _acc = _valley()
    reads = []

    def read_window(row0, col0, n_rows, n_cols):
        reads.append((n_rows, n_cols))
        return pointer[row0:row0 + n_rows, col0:col0 + n_cols]

    outlet = (140, MID)
    whole = d8.upstream_mask(pointer, *outlet)
    result = d8.trace(read_window, ROWS, COLS, outlet[0], outlet[1], first=8)
    assert len(reads) > 2                               # the window had to grow
    assert result.cells == int(whole.sum())
    rows, cols = result.mask.shape
    part = whole[result.row0:result.row0 + rows, result.col0:result.col0 + cols]
    assert np.array_equal(part, result.mask)
    assert result.at_data_edge                          # the valley's catchment reaches the raster sides
    small = d8.trace(read_window, ROWS, COLS, 60, 5, first=8)
    assert small.cells == int(d8.upstream_mask(pointer, 60, 5).sum())


def test_log8_keeps_sizes_within_a_step():
    from geodrafter_catchment import d8
    cells = np.array([0, 1, 63, 64, 100, 1000, 10 ** 6, 4 * 10 ** 8])
    stored = d8.encode_log8(cells)
    assert stored.dtype == np.uint8
    assert list(stored[:4]) == [0, 1, 1, 2]
    back = d8.decode_accumulation(stored, "log8")
    assert back[0] == 0 and back[1] == 1
    assert np.all(np.abs(back[3:] / cells[3:] - 1) < 0.05)
    assert np.array_equal(d8.decode_accumulation(cells, "cells"), cells.astype(float))
    with pytest.raises(ValueError):
        d8.decode_accumulation(cells, "other")


def test_stream_cell_takes_the_nearest_cell_of_the_largest_stream():
    from geodrafter_catchment import d8
    acc = np.ones((21, 21))
    acc[:, 14] = np.arange(1000, 1021)                  # a stream growing southwards
    acc[10, 8] = 50                                     # a small one, nearer
    row, col, value = d8.stream_cell(acc, 10, 10, 5)
    assert (row, col) == (10, 14) and value == 1010     # not the larger cell further down
    assert d8.stream_cell(acc, 10, 10, 2)[:2] == (10, 8)
    assert d8.stream_cell(np.zeros((5, 5)), 2, 2, 2) is None


def test_grid_cells():
    from geodrafter_catchment import d8
    grid = d8.Grid(X0, Y0, CELL, ROWS, COLS)
    assert grid.cell_at(X0 + 5, Y0 - 5) == (0, 0)
    assert grid.cell_at(X0 + 10, Y0 - 10) == (1, 1)
    assert grid.cell_at(X0 - 1, Y0 - 5) is None
    assert grid.cell_at(X0 + COLS * CELL, Y0 - 5) is None
    assert grid.center(1, 2) == (X0 + 25, Y0 - 15)


def _index(**changes):
    region = {"id": "test", "name": "Test valley", "epsg": 25832, "resolution_m": CELL,
              "accumulation_encoding": "log8", "extent": [X0, Y0 - ROWS * CELL, X0 + COLS * CELL, Y0],
              "files": {"pointer": {"file": "p.tif", "bytes": 3},
                        "accumulation": {"file": "a.tif", "bytes": 4}}}
    region.update(changes)
    return json.dumps({"format": 1, "regions": [region]})


def test_index_is_read_and_checked(tmp_path):
    from geodrafter_catchment import foundation
    region = foundation.parse_index(_index())[0]
    assert region.id == "test" and region.resolution == CELL and region.download_bytes() == 7
    assert foundation.regions_at([region], {25832: (X0 + 5, Y0 - 5)}) == [region]
    assert foundation.regions_at([region], {25832: (X0 - 5, Y0 - 5)}) == []
    assert foundation.regions_at([region], {4326: (9.0, 56.0)}) == []
    for bad in ("not json", json.dumps({"format": 2, "regions": []}), _index(id="../x"),
                _index(accumulation_encoding="log16"), _index(extent=[1, 2, 3]),
                _index(files={"pointer": {"file": "../p.tif"}, "accumulation": {"file": "a.tif"}}),
                _index(files={"pointer": {"file": "p.tif"}})):
        with pytest.raises(foundation.FoundationError):
            foundation.parse_index(bad)
    url = "https://example.org/data/"
    assert foundation.join_source(url, "index.json") == url + "index.json"
    assert foundation.join_source(str(tmp_path), "index.json") == os.path.join(str(tmp_path), "index.json")
    path = tmp_path / "p.tif"
    path.write_bytes(b"abc")
    entry = {"bytes": 3, "sha256": foundation.sha256_of(str(path))}
    assert foundation.file_matches(str(path), entry, check_hash=True)
    assert not foundation.file_matches(str(path), {"bytes": 4})
    assert not foundation.file_matches(str(path), {"bytes": 3, "sha256": "0" * 64}, check_hash=True)
    assert not foundation.file_matches(str(tmp_path / "missing.tif"), entry)


def _write_data(folder):
    """The synthetic valley as a data folder the plugin can read."""
    from osgeo import gdal, osr
    from geodrafter_catchment import d8, foundation
    pointer, acc = _valley()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(25832)
    files = {}
    for key, name, array in (("pointer", "test_pointer.tif", pointer),
                             ("accumulation", "test_accumulation.tif", d8.encode_log8(acc))):
        path = os.path.join(folder, name)
        ds = gdal.GetDriverByName("GTiff").Create(path, COLS, ROWS, 1, gdal.GDT_Byte, ["COMPRESS=DEFLATE"])
        ds.SetGeoTransform((X0, CELL, 0.0, Y0, 0.0, -CELL))
        ds.SetProjection(srs.ExportToWkt())
        ds.GetRasterBand(1).WriteArray(array)
        ds = None
        files[key] = {"file": name, "bytes": os.path.getsize(path), "sha256": foundation.sha256_of(path)}
    with open(os.path.join(folder, "index.json"), "w", encoding="utf-8") as fh:
        fh.write(_index(files=files, rows=ROWS, cols=COLS))
    return pointer, acc


def test_region_rasters_read_windows(tmp_path):
    pytest.importorskip("osgeo.gdal")
    try:
        from geodrafter_catchment import engine
    except ImportError:                                 # the package imports qgis; no QGIS here
        pytest.skip("needs python3-qgis")
    pointer, acc = _write_data(str(tmp_path))
    rasters = engine.RegionRasters(str(tmp_path / "test_pointer.tif"),
                                   str(tmp_path / "test_accumulation.tif"), "log8")
    try:
        assert (rasters.grid.rows, rasters.grid.cols, rasters.grid.cell) == (ROWS, COLS, CELL)
        assert np.array_equal(rasters.read_pointer(10, 20, 30, 40), pointer[10:40, 20:60])
        stored = rasters.read_accumulation(100, MID, 1, 1)[0, 0]
        assert abs(stored / acc[100, MID] - 1) < 0.05
    finally:
        rasters.close()


@needs_qgis
def test_click_gives_the_catchment(qapp, tmp_path):
    pytest.importorskip("osgeo.gdal")
    from qgis.core import QgsCoordinateReferenceSystem, QgsPointXY, QgsProject, QgsRectangle, QgsSettings
    from qgis.gui import QgsMapCanvas
    from qgis_fakes import fake_iface
    import geodrafter_catchment
    from geodrafter_catchment.datastore import DataStore

    data = tmp_path / "data"
    data.mkdir()
    _pointer, acc = _write_data(str(data))
    canvas = QgsMapCanvas()
    canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:25832"))
    canvas.setExtent(QgsRectangle(X0, Y0 - ROWS * CELL, X0 + COLS * CELL, Y0))
    iface = fake_iface(canvas, None)
    before = QgsSettings().value(SOURCE_KEY, None)
    plugin = geodrafter_catchment.classFactory(iface)
    plugin.initGui()
    try:
        plugin.store = DataStore(cache_root=str(tmp_path / "cache"))
        plugin.store.set_source(str(data))
        plugin.panel_action.setChecked(True)
        qapp.processEvents()

        def xy(row, col):
            return QgsPointXY(X0 + (col + 0.5) * CELL, Y0 - (row + 0.5) * CELL)

        # exactly the cell that is clicked
        plugin.panel.snap_box.setChecked(False)
        feature = plugin.pick(xy(100, MID))
        assert feature is not None
        area = int(acc[100, MID]) * CELL * CELL
        assert abs(feature["area_ha"] * 1e4 - area) < 1
        assert abs(feature.geometry().area() - area) < 1
        assert feature.geometry().isGeosValid()
        # three cells beside the valley, snapped to the computed flow path
        plugin.panel.snap_box.setChecked(True)
        plugin.panel.tolerance.setValue(50)
        feature = plugin.pick(xy(100, MID + 3))
        assert feature is not None and feature["moved_m"] > 0
        assert abs(feature["area_ha"] * 1e4 - area) < 1
        # outside the data
        assert plugin.pick(QgsPointXY(X0 - 5000, Y0)) is None
    finally:
        plugin.unload()
        QgsProject.instance().removeAllMapLayers()
        if before is None:
            QgsSettings().remove(SOURCE_KEY)
        else:
            QgsSettings().setValue(SOURCE_KEY, before)
