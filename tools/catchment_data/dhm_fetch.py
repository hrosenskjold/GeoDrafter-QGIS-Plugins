# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Fetch DHM/Terraen at 2 m from Datafordeler's WCS into the 1 km tile layout the
conditioning script reads (DTM_<n10>_<e10>_TIF_UTM32-ETRS89/DTM_1km_<n>_<e>.tif).

The terrain is requested in 5 km squares and cut into 1 km tiles; tiles that are all sea
(0.00) are left out, as in the DHM distribution. The API key is the one the Dataforsyningen
plugin keeps in the QGIS settings; it is never printed or written anywhere.

    python dhm_fetch.py --root <folder> --squares <file with "n5 e5" lines> [--workers 4]
"""
import argparse
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
WCS = "https://wcs.datafordeler.dk/DHMNedboer/dhm_wcs/1.0.0/WCS"
RES = 2.0
INI = os.path.join(os.environ["APPDATA"], "QGIS", "QGIS3", "profiles", "default", "QGIS", "QGIS3.ini")
KEY = None
WKT = ('PROJCS["ETRS89 / UTM zone 32N",GEOGCS["ETRS89",DATUM["European_Terrestrial_Reference_System_1989",'
       'SPHEROID["GRS 1980",6378137,298.257222101]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]],'
       'PROJECTION["Transverse_Mercator"],PARAMETER["latitude_of_origin",0],PARAMETER["central_meridian",9],'
       'PARAMETER["scale_factor",0.9996],PARAMETER["false_easting",500000],PARAMETER["false_northing",0],'
       'UNIT["metre",1],AUTHORITY["EPSG","25832"]]')
_counter = threading.Lock()
_serial = [0]


def read_key():
    with open(INI, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("Dataforsyningen\\datafordeler_apikey="):
                return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("no Datafordeler API key in the QGIS settings (Dataforsyningen plugin)")


def clean(text):
    return str(text).replace(KEY, "***") if KEY else str(text)


def get_square(xmin, ymin, size_m, tries=8):
    """Terrain of a square as a float32 array, rows north to south."""
    n = int(size_m / RES)
    url = ("%s?apikey=%s&service=WCS&version=1.0.0&request=GetCoverage&coverage=dhm_terraen&CRS=EPSG:25832"
           "&BBOX=%d,%d,%d,%d&WIDTH=%d&HEIGHT=%d&FORMAT=GTiff"
           % (WCS, KEY, xmin, ymin, xmin + size_m, ymin + size_m, n, n))
    last = ""
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=600) as response:
                data = response.read()
                kind = response.headers.get("Content-Type", "")
            if "tiff" not in kind.lower():
                raise IOError("answer is %s: %s" % (kind, data[:200].decode("utf-8", "replace")))
            with _counter:
                _serial[0] += 1
                name = "/vsimem/wcs_%d_%d.tif" % (os.getpid(), _serial[0])
            gdal.FileFromMemBuffer(name, data)
            ds = gdal.Open(name)
            array = ds.GetRasterBand(1).ReadAsArray().astype(np.float32)
            gt = ds.GetGeoTransform()
            ds = None
            gdal.Unlink(name)
            if array.shape != (n, n) or abs(gt[0] - xmin) > 1e-6 or abs(gt[3] - (ymin + size_m)) > 1e-6:
                raise IOError("unexpected grid %r %r" % (array.shape, gt))
            array[~np.isfinite(array)] = 0.0
            return array
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
            if exc.code in (401, 403):
                raise IOError("square %d %d refused: %s" % (xmin, ymin, last))
        except (urllib.error.URLError, IOError, OSError, RuntimeError) as exc:
            last = clean(exc)
        time.sleep(min(300, 10 * 2 ** attempt))
    raise IOError("square %d %d failed: %s" % (xmin, ymin, last))


def write_tile(path, array, xmin, ymax):
    tmp = path + ".tmp"
    ds = gdal.GetDriverByName("GTiff").Create(tmp, array.shape[1], array.shape[0], 1, gdal.GDT_Float32,
                                              ["COMPRESS=DEFLATE", "PREDICTOR=3", "TILED=YES"])
    ds.SetGeoTransform((xmin, RES, 0.0, ymax, 0.0, -RES))
    ds.SetProjection(WKT)
    ds.GetRasterBand(1).WriteArray(array)
    ds = None
    os.replace(tmp, path)


def fetch_square(root, n5, e5):
    """One 5 km square -> up to 25 tiles. Returns (tiles written, seconds); -1 when it was there."""
    xmin, ymin = e5 * 5000, n5 * 5000
    folder = os.path.join(root, "DTM_%d_%d_TIF_UTM32-ETRS89" % (ymin // 10000, xmin // 10000))
    marker = os.path.join(folder, "_done_%d_%d" % (n5, e5))
    if os.path.isfile(marker):
        return -1, 0.0
    t0 = time.time()
    os.makedirs(folder, exist_ok=True)
    array = get_square(xmin, ymin, 5000)
    n = int(1000 / RES)
    written = 0
    for j in range(5):          # rows of tiles, north to south
        for i in range(5):
            part = array[j * n:(j + 1) * n, i * n:(i + 1) * n]
            if not part.any():
                continue
            e_km = xmin // 1000 + i
            n_km = ymin // 1000 + 4 - j
            write_tile(os.path.join(folder, "DTM_1km_%d_%d.tif" % (n_km, e_km)), part,
                       e_km * 1000, (n_km + 1) * 1000)
            written += 1
    with open(marker, "w") as fh:
        fh.write("%d\n" % written)
    return written, time.time() - t0


def main():
    global KEY
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--squares", required=True, nargs="+")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    KEY = read_key()
    squares = []
    for path in args.squares:
        squares += [tuple(int(v) for v in line.split()) for line in open(path) if line.strip()]
    done = failed = tiles = 0
    t0 = time.time()

    def work(square):
        try:
            return square, fetch_square(args.root, *square), None
        except Exception as exc:  # keep the night going
            return square, None, clean(exc)

    with ThreadPoolExecutor(args.workers) as pool:
        for square, result, error in pool.map(work, squares):
            done += 1
            if error:
                failed += 1
                print("[%d/%d] %d %d FAILED: %s" % (done, len(squares), square[0], square[1], error[:300]), flush=True)
            elif result[0] >= 0:
                tiles += result[0]
                if done % 10 == 0 or result[1] > 60:
                    print("[%d/%d] %d %d: %d tiles, %.0f s (%.2f h elapsed, %d tiles so far)"
                          % (done, len(squares), square[0], square[1], result[0], result[1],
                             (time.time() - t0) / 3600, tiles), flush=True)
    print("DONE: %d squares, %d failed, %d tiles, %.2f h" % (done, failed, tiles, (time.time() - t0) / 3600), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
