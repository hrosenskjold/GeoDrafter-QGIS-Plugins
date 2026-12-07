# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""GeoDanmark stream centre lines (vandloebsmidte) from Datafordeler's WFS into one GeoPackage.

Fetched in 20 km cells over the catchments still to do, de-duplicated on the feature id.
The API key is read from the QGIS settings (Dataforsyningen plugin) and never printed.

    streams_fetch.py <todo.gpkg> <out.gpkg> [--test]
"""
import os
import sys
import time

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dhm_fetch  # noqa: E402

KEY = dhm_fetch.read_key()
URL = "WFS:https://wfs.datafordeler.dk/GEODKV/GEODKV_WFS/1.0.0/WFS?apikey=" + KEY
LAYER = "geodkv_v001:vandloebsmidte_current"
CELL = 20000
gdal.SetConfigOption("OGR_WFS_PAGING_ALLOWED", "ON")
gdal.SetConfigOption("OGR_WFS_PAGE_SIZE", "10000")
gdal.SetConfigOption("GDAL_HTTP_TIMEOUT", "600")
gdal.SetConfigOption("GDAL_HTTP_MAX_RETRY", "5")
gdal.SetConfigOption("GDAL_HTTP_RETRY_DELAY", "20")


def clean(text):
    return str(text).replace(KEY, "***")


todo_path, out_path = sys.argv[1], sys.argv[2]
test = "--test" in sys.argv
todo_ds = ogr.Open(todo_path)
todo = todo_ds.GetLayer(0)
cells = set()
for f in todo:
    xmin, xmax, ymin, ymax = f.GetGeometryRef().GetEnvelope()
    for e in range(int((xmin - 1000) // CELL), int((xmax + 1000) // CELL) + 1):
        for n in range(int((ymin - 1000) // CELL), int((ymax + 1000) // CELL) + 1):
            cells.add((e, n))
cells = sorted(cells)
print("%d cells of 20 km" % len(cells), flush=True)

try:
    wfs = gdal.OpenEx(URL, gdal.OF_VECTOR)
    src = wfs.GetLayerByName(LAYER)
    defn = src.GetLayerDefn()
except Exception as exc:
    raise SystemExit("WFS: " + clean(exc)[:400])
fields = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
print("fields:", fields, flush=True)
keep = [n for n in fields if n.lower() in ("id_lokalid", "vandloebstype", "netvaerk", "hovedforloeb", "midtebredde",
                                           "synligvandloebsmidte", "faldretning", "fraknude", "tilknude")]
id_field = next((n for n in fields if n.lower() == "id_lokalid"), None)

srs = osr.SpatialReference()
srs.ImportFromEPSG(25832)
if os.path.exists(out_path):
    os.remove(out_path)
out_ds = ogr.GetDriverByName("GPKG").CreateDataSource(out_path)
out = out_ds.CreateLayer("vandloebsmidte", srs, ogr.wkbLineString)
for name in keep:
    out.CreateField(ogr.FieldDefn(name, ogr.OFTString))
seen = set()
t0 = time.time()
failed = []
for number, (e, n) in enumerate(cells[:2] if test else cells, 1):
    for attempt in range(4):
        try:
            src.SetSpatialFilterRect(e * CELL, n * CELL, (e + 1) * CELL, (n + 1) * CELL)
            src.ResetReading()
            added = 0
            out.StartTransaction()
            for f in src:
                key = f.GetField(id_field) if id_field else f.GetFID()
                if key in seen:
                    continue
                seen.add(key)
                g = f.GetGeometryRef()
                if g is None or g.IsEmpty():
                    continue
                g = g.GetLinearGeometry()
                g.FlattenTo2D()
                parts = [g] if g.GetGeometryType() == ogr.wkbLineString else [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]
                for part in parts:
                    if part.GetGeometryType() != ogr.wkbLineString or part.GetPointCount() < 2:
                        continue
                    nf = ogr.Feature(out.GetLayerDefn())
                    nf.SetGeometry(part)
                    for name in keep:
                        value = f.GetField(name)
                        if value is not None:
                            nf.SetField(name, str(value))
                    out.CreateFeature(nf)
                    added += 1
            out.CommitTransaction()
            print("[%d/%d] cell %d %d: %d lines (%d in all, %.0f min)"
                  % (number, len(cells), e, n, added, out.GetFeatureCount(), (time.time() - t0) / 60), flush=True)
            break
        except Exception as exc:
            try:
                out.RollbackTransaction()
            except Exception:
                pass
            print("   cell %d %d attempt %d: %s" % (e, n, attempt + 1, clean(exc)[:200]), flush=True)
            time.sleep(30 * (attempt + 1))
    else:
        failed.append((e, n))
out_ds.ExecuteSQL("SELECT CreateSpatialIndex('vandloebsmidte', 'geom')") if False else None
out_ds = None
print("DONE: %d lines, %d cells failed %s, %.0f min" % (len(seen), len(failed), failed[:10], (time.time() - t0) / 60), flush=True)
