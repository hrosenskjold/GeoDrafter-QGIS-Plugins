# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Which catchments are left to condition, and which 5 km terrain squares they need.

Writes todo.gpkg (the polygons, with a phase), squares_<phase>.txt ("n5 e5" lines, in 5 km units)
and prints a summary.   plan.py <oplande.shp> <limfjord index.json> <out folder>
"""
import json
import os
import sys

from osgeo import gdal, ogr, osr

gdal.UseExceptions()
gdal.SetConfigOption("SHAPE_ENCODING", "ISO-8859-1")
shp, index_path, out = sys.argv[1:4]
MARGIN = 500.0

# what the Limfjord tiles already hold: their coverage (catchment + 500 m), shrunk again
done = None
for tile in json.load(open(index_path, encoding="utf-8"))["fliser"]:
    g = ogr.CreateGeometryFromWkt(tile["daekning_wkt"]).Buffer(0)
    done = g if done is None else done.Union(g)
done = done.Buffer(-400.0)

# Jutland against the islands: a line through Lillebaelt, south of Djursland, east of Laesoe
border = ogr.CreateGeometryFromWkt(
    "POLYGON((400000 6000000,552000 6000000,552000 6050000,550000 6130000,545000 6150000,560000 6165000,"
    "580000 6180000,585000 6208000,640000 6212000,640000 6420000,400000 6420000,400000 6000000))")

src = ogr.Open(shp)
layer = src.GetLayer(0)
defn = layer.GetLayerDefn()
names = [defn.GetFieldDefn(i).GetName() for i in range(defn.GetFieldCount())]
print("fields:", names)
name_field = next((n for n in ("VLNAVN", "navn", "NAVN", "SUBNETNAVN") if n in names), None)
srs = osr.SpatialReference()
srs.ImportFromEPSG(25832)
path = os.path.join(out, "todo.gpkg")
if os.path.exists(path):
    os.remove(path)
ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
todo = ds.CreateLayer("todo", srs, ogr.wkbMultiPolygon)
for field, kind in (("fid0", ogr.OFTInteger), ("navn", ogr.OFTString), ("km2", ogr.OFTReal), ("fase", ogr.OFTString)):
    todo.CreateField(ogr.FieldDefn(field, kind))
squares = {"jylland": set(), "oerne": set(), "bornholm": set()}
stats = {"done": [0, 0.0], "jylland": [0, 0.0], "oerne": [0, 0.0], "bornholm": [0, 0.0]}
biggest = []
for feature in layer:
    g = feature.GetGeometryRef()
    if g is None or g.IsEmpty():
        continue
    g = g.Buffer(0)
    area = g.GetArea()
    inside = g.Intersection(done)
    if inside is not None and inside.GetArea() >= 0.5 * area:
        stats["done"][0] += 1
        stats["done"][1] += area / 1e6
        continue
    c = g.Centroid()
    phase = "bornholm" if c.GetX() > 840000 else ("jylland" if border.Contains(c) else "oerne")
    stats[phase][0] += 1
    stats[phase][1] += area / 1e6
    name = (feature.GetField(name_field) if name_field else "") or ""
    biggest.append((area / 1e6, name, feature.GetFID(), phase, g.GetEnvelope()))
    f = ogr.Feature(todo.GetLayerDefn())
    f.SetGeometry(ogr.ForceToMultiPolygon(g))
    f.SetField("fid0", feature.GetFID())
    f.SetField("navn", name)
    f.SetField("km2", area / 1e6)
    f.SetField("fase", phase)
    todo.CreateFeature(f)
    xmin, xmax, ymin, ymax = g.GetEnvelope()
    for e in range(int((xmin - MARGIN) // 5000), int((xmax + MARGIN) // 5000) + 1):
        for n in range(int((ymin - MARGIN) // 5000), int((ymax + MARGIN) // 5000) + 1):
            squares[phase].add((n, e))
ds = None
seen = set()
for phase in ("jylland", "oerne", "bornholm"):
    new = sorted(squares[phase] - seen)
    seen |= squares[phase]
    with open(os.path.join(out, "squares_%s.txt" % phase), "w") as fh:
        fh.writelines("%d %d\n" % s for s in new)
    print("%-9s %4d catchments, %7.0f km2, %5d squares of 5 km (%.0f GB at 2 m)"
          % (phase, stats[phase][0], stats[phase][1], len(new), len(new) * 25 / 1000))
print("already in the Limfjord tiles: %d catchments, %.0f km2" % tuple(stats["done"]))
biggest.sort(reverse=True)
print("largest:")
for km2, name, fid, phase, env in biggest[:25]:
    cells = (env[1] - env[0] + 1000) * (env[3] - env[2] + 1000) / 4 / 1e6
    print("  %7.0f km2  %-28s fid %4d  %-8s box %4.0f x %4.0f km = %5.0f mio. cells"
          % (km2, name[:28], fid, phase, (env[1] - env[0]) / 1000, (env[3] - env[2]) / 1000, cells))
sizes = [b[0] for b in biggest]
print("size classes: <1 km2 %d | 1-5 %d | 5-25 %d | 25-100 %d | 100-500 %d | >500 %d"
      % (sum(s < 1 for s in sizes), sum(1 <= s < 5 for s in sizes), sum(5 <= s < 25 for s in sizes),
         sum(25 <= s < 100 for s in sizes), sum(100 <= s < 500 for s in sizes), sum(s >= 500 for s in sizes)))
