# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The network lines of the fetched GeoDanmark streams, as the file the conditioning reads."""
import sys
from osgeo import gdal
gdal.UseExceptions()
src, dst = sys.argv[1:3]
ds = gdal.OpenEx(src)
for field in ("netvaerk", "vandloebstype"):
    rows = ds.ExecuteSQL("SELECT %s, COUNT(*) FROM vandloebsmidte GROUP BY %s" % (field, field))
    print(field, [(f.GetField(0), f.GetField(1)) for f in rows])
    ds.ReleaseResultSet(rows)
ds = None
gdal.VectorTranslate(dst, src, format="GPKG", layerName="vandloebsmidte",
                     where="lower(netvaerk) IN ('true', '1')", layerCreationOptions=["SPATIAL_INDEX=YES"])
out = gdal.OpenEx(dst)
print("written:", out.GetLayer(0).GetFeatureCount(), "lines")
