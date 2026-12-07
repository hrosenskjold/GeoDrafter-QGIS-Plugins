# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Build the 10 m data GeoDrafter Catchment reads from the 2 m "oplandsgrundlag" tiles.

Source: the releases of github.com/Limfjordssekretariatet/oplandsgrundlag – one zip per stream
catchment with a hydrologically conditioned 2 m D8 pointer (WhiteboxTools codes) and its flow
accumulation, masked to the catchment plus a 500 m margin.

    python build_foundation.py tiles  --zips <folder with index.json and *.zip> --work <folder>
    python build_foundation.py merge  --zips <folder> --work <folder> --out <folder>

Method (2 m -> 10 m, factor 5), "flow paths kept open":

* The outlet pixel of a 10 m cell is its 2 m pixel with the largest flow accumulation – where
  the largest stream of the cell leaves it.
* The 2 m flow path is followed downstream from that pixel. The 10 m cell drains to the first
  neighbouring cell whose own outlet pixel the path passes: the two cells are then on the same
  2 m stream, through whatever culvert or breach the 2 m model opened. When the path leaves the
  3 x 3 neighbourhood without meeting an outlet pixel, the cell drains to the last neighbour
  the path went through.
* A cell always drains to a cell with a larger 2 m accumulation at its outlet pixel, so the
  10 m network of one tile cannot hold loops.
* Tiles overlap, and a stream that crosses from one tile into another has lost its upstream
  area in the second (in flat reaches it may even run the other way there). Each 10 m cell is
  therefore taken from the tile that knows the largest 2 m accumulation at it, counted in
  doublings above 4 ha; between equals, from the tile in which it lies deepest inside the mask.
* The 10 m accumulation is counted on the finished 10 m network, so it says exactly what a
  trace on that network gives.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
from osgeo import gdal, ogr, osr

gdal.UseExceptions()

FACTOR = 5
FINE = 2.0
COARSE = FINE * FACTOR
MIN_VALID = 13              # of 25 pixels: a 10 m cell counts when most of it has data
MAX_STEPS = 120
STRIP_PIXELS = 120_000_000  # 2 m pixels held at a time
HALO = 2                    # 10 m cells read around a strip
CLASS_FLOOR = 10_000        # 2 m pixels (4 ha): below this the accumulation does not choose the tile
CORE_DEPTH_M = 500.0        # the margin of the tiles: deeper than this = the tile's own catchment

# WhiteboxTools D8 pointer: code -> (row step, col step)
STEP = {1: (-1, 1), 2: (0, 1), 4: (1, 1), 8: (1, 0), 16: (1, -1), 32: (0, -1), 64: (-1, -1), 128: (-1, 0)}
D_ROW = np.zeros(256, dtype=np.int64)
D_COL = np.zeros(256, dtype=np.int64)
for _code, (_dr, _dc) in STEP.items():
    D_ROW[_code], D_COL[_code] = _dr, _dc
# (row step + 1, col step + 1) -> code
CODE_OF = np.zeros((3, 3), dtype=np.uint8)
for _code, (_dr, _dc) in STEP.items():
    CODE_OF[_dr + 1, _dc + 1] = _code

LOG8_FLOOR = 64
LOG8_OFFSET = 46


def encode_log8(cells):
    """Same encoding as d8.encode_log8 in the plugin."""
    cells = np.asarray(cells)
    out = np.zeros(cells.shape, dtype=np.uint8)
    out[cells > 0] = 1
    big = cells >= LOG8_FLOOR
    steps = np.round(8.0 * np.log2(cells[big].astype(np.float64))) - LOG8_OFFSET
    out[big] = np.clip(steps, 2, 255).astype(np.uint8)
    return out


def read_index(zips):
    with open(os.path.join(zips, "index.json"), encoding="utf-8") as fh:
        return json.load(fh)


def global_grid(index):
    """(x0, y0, rows, cols) of the 10 m grid holding every tile."""
    ext = np.array([t["udstraekning"] for t in index["fliser"]])
    x0 = np.floor(ext[:, 0].min() / COARSE) * COARSE - COARSE
    y0 = np.ceil(ext[:, 3].max() / COARSE) * COARSE + COARSE
    x1 = np.ceil(ext[:, 2].max() / COARSE) * COARSE + COARSE
    y1 = np.floor(ext[:, 1].min() / COARSE) * COARSE - COARSE
    return float(x0), float(y0), int(round((y0 - y1) / COARSE)), int(round((x1 - x0) / COARSE))


# -- one tile ------------------------------------------------------------------------------------

def upscale_block(pointer, acc, first, last):
    """10 m direction, outlet accumulation and valid pixel count of a block of 2 m pixels.

    ``pointer`` (uint8) and ``acc`` (float32, 0 = no data) are (5R, 5C); directions are worked
    out for the 10 m rows first..last-1, the rows around them are the halo.
    """
    rows, cols = acc.shape[0] // FACTOR, acc.shape[1] // FACTOR
    width = acc.shape[1]
    cells = acc.reshape(rows, FACTOR, cols, FACTOR).transpose(0, 2, 1, 3).reshape(rows, cols, FACTOR * FACTOR)
    k = cells.argmax(axis=2)
    out_acc = np.take_along_axis(cells, k[:, :, None], axis=2)[:, :, 0]
    n_valid = (cells > 0).sum(axis=2).astype(np.uint8)
    del cells
    rr, cc = np.mgrid[0:rows, 0:cols]
    outlet = (rr * FACTOR + k // FACTOR) * width + cc * FACTOR + k % FACTOR
    outlet[n_valid < MIN_VALID] = -1
    del k

    direction = np.zeros((rows, cols), dtype=np.uint8)
    inner = np.zeros((rows, cols), dtype=bool)
    inner[first:last, HALO:cols - HALO] = True
    start = np.flatnonzero(inner & (outlet >= 0))
    cell_r, cell_c = start // cols, start % cols
    pos = outlet.ravel()[start]
    last_adj = np.zeros(start.size, dtype=np.uint8)
    flat_pointer, flat_acc, flat_outlet = pointer.ravel(), acc.ravel(), outlet.ravel()
    height = acc.shape[0]
    result = direction.ravel()
    for _ in range(MAX_STEPS):
        if not start.size:
            break
        code = flat_pointer[pos]
        nr = pos // width + D_ROW[code]
        nc = pos % width + D_COL[code]
        alive = (code != 0) & (nr >= 0) & (nr < height) & (nc >= 0) & (nc < width)
        npos = np.where(alive, nr * width + nc, 0)
        alive &= flat_acc[npos] > 0
        dr = nr // FACTOR - cell_r
        dc = nc // FACTOR - cell_c
        alive &= (np.abs(dr) <= 1) & (np.abs(dc) <= 1)
        dr_s, dc_s = np.where(alive, dr, 0), np.where(alive, dc, 0)
        target = (cell_r + dr_s) * cols + cell_c + dc_s
        alive &= flat_outlet[target] >= 0
        moved = alive & ((dr_s != 0) | (dc_s != 0))
        last_adj = np.where(moved, CODE_OF[dr_s + 1, dc_s + 1], last_adj)
        hit = moved & (npos == flat_outlet[target])
        stop = hit | ~alive
        result[start[stop]] = last_adj[stop]
        go = ~stop
        start, cell_r, cell_c, pos, last_adj = start[go], cell_r[go], cell_c[go], npos[go], last_adj[go]
    result[start] = last_adj
    return direction, out_acc, n_valid


def process_tile(job):
    zip_path, tile_id, grid_x0, grid_y0, out_path = job
    if os.path.isfile(out_path):
        return tile_id, "kept"
    t0 = time.time()
    if os.path.isdir(zip_path):                     # a tile kept as a folder
        base = zip_path.replace("\\", "/") + "/"
    else:
        base = "/vsizip/" + zip_path.replace("\\", "/") + "/"
    ds_p = gdal.Open(base + "02_d8_pointer.tif")
    ds_a = gdal.Open(base + "02_d8_akkumulering.tif")
    gt = ds_p.GetGeoTransform()
    n_rows, n_cols = ds_p.RasterYSize, ds_p.RasterXSize
    if (ds_a.RasterYSize, ds_a.RasterXSize) != (n_rows, n_cols) or ds_a.GetGeoTransform() != gt:
        raise ValueError("%s: pointer and accumulation differ in grid" % tile_id)
    if gt[1] != FINE or gt[5] != -FINE or gt[0] % FINE or gt[3] % FINE:
        raise ValueError("%s: not on the 2 m grid: %r" % (tile_id, gt))
    # position on the 10 m grid, in 2 m pixels
    px0 = int(round((gt[0] - grid_x0) / FINE))
    py0 = int(round((grid_y0 - gt[3]) / FINE))
    c0, r0 = px0 // FACTOR - HALO, py0 // FACTOR - HALO
    c1 = -(-(px0 + n_cols) // FACTOR) + HALO
    r1 = -(-(py0 + n_rows) // FACTOR) + HALO
    rows, cols = r1 - r0, c1 - c0
    direction = np.zeros((rows, cols), dtype=np.uint8)
    out_acc = np.zeros((rows, cols), dtype=np.float32)
    n_valid = np.zeros((rows, cols), dtype=np.uint8)
    band_p, band_a = ds_p.GetRasterBand(1), ds_a.GetRasterBand(1)
    strip = max(8, STRIP_PIXELS // (cols * FACTOR * FACTOR))
    for a in range(0, rows, strip):
        b = min(a + strip, rows)
        ra, rb = max(a - HALO, 0), min(b + HALO, rows)
        block_p = np.zeros(((rb - ra) * FACTOR, cols * FACTOR), dtype=np.uint8)
        block_a = np.zeros(((rb - ra) * FACTOR, cols * FACTOR), dtype=np.float32)
        # the block in tile pixels
        top = (r0 + ra) * FACTOR - py0
        y_from, y_to = max(top, 0), min(top + block_p.shape[0], n_rows)
        if y_to > y_from:
            x_off = px0 - c0 * FACTOR
            block_p[y_from - top:y_to - top, x_off:x_off + n_cols] = band_p.ReadAsArray(0, y_from, n_cols, y_to - y_from)
            block_a[y_from - top:y_to - top, x_off:x_off + n_cols] = band_a.ReadAsArray(0, y_from, n_cols, y_to - y_from)
        block_p[block_a <= 0] = 0
        d, oa, nv = upscale_block(block_p, block_a, a - ra, b - ra)
        direction[a:b], out_acc[a:b], n_valid[a:b] = d[a - ra:b - ra], oa[a - ra:b - ra], nv[a - ra:b - ra]
    from scipy import ndimage
    valid = n_valid >= MIN_VALID
    depth = (ndimage.distance_transform_edt(valid) * COARSE).astype(np.float32)
    np.savez_compressed(out_path + ".tmp.npz", r0=r0, c0=c0, direction=direction, out_acc=out_acc,
                        n_valid=n_valid, depth=depth)
    os.replace(out_path + ".tmp.npz", out_path)
    return tile_id, "%d x %d cells, %.0f s" % (rows, cols, time.time() - t0)


def run_tiles(args):
    index = read_index(args.zips)
    x0, y0, rows, cols = global_grid(index)
    print("10 m grid: origin %.0f, %.0f, %d rows x %d cols" % (x0, y0, rows, cols), flush=True)
    os.makedirs(os.path.join(args.work, "tiles"), exist_ok=True)
    jobs = []
    for tile in sorted(index["fliser"], key=lambda t: -t["bytes"]):
        zip_path = os.path.join(args.zips, tile["fil"])
        if args.only and tile["flise_id"] not in args.only:
            continue
        if not os.path.isfile(zip_path) or os.path.getsize(zip_path) != tile["bytes"]:
            print("  missing or incomplete:", tile["fil"], flush=True)
            continue
        jobs.append((zip_path, tile["flise_id"], x0, y0, os.path.join(args.work, "tiles", tile["flise_id"] + ".npz")))
    done = 0
    with Pool(args.workers) as pool:
        for tile_id, text in pool.imap_unordered(process_tile, jobs):
            done += 1
            print("  [%d/%d] %s: %s" % (done, len(jobs), tile_id, text), flush=True)


# -- all tiles together --------------------------------------------------------------------------

def accumulate(direction, valid, owner, cut):
    """Cells upstream of each cell (itself included) on the 10 m network.

    Returns (accumulation, loops, one_tile). ``one_tile`` says that everything upstream of the
    cell comes from the cell's own tile. When the network holds loops and ``cut`` is False,
    the loops are returned (lists of cell numbers) and the accumulation is None; with ``cut``
    each loop is opened at one cell, which becomes an outlet.
    """
    rows, cols = direction.shape
    n = rows * cols
    flat_dir = direction.ravel()
    idx = np.flatnonzero(valid.ravel() & (flat_dir != 0))
    tr = idx // cols + D_ROW[flat_dir[idx]]
    tc = idx % cols + D_COL[flat_dir[idx]]
    ok = (tr >= 0) & (tr < rows) & (tc >= 0) & (tc < cols)
    target = np.full(n, -1, dtype=np.int64)
    t = tr[ok] * cols + tc[ok]
    good = valid.ravel()[t]
    target[idx[ok][good]] = t[good]
    del idx, tr, tc, ok, t, good
    cut_loops = []
    while True:
        acc = valid.ravel().astype(np.int64)
        lo, hi = owner.ravel().copy(), owner.ravel().copy()
        has = target >= 0
        indeg = np.bincount(target[has], minlength=n).astype(np.int32)
        frontier = np.flatnonzero(valid.ravel() & (indeg == 0))
        while frontier.size:
            tg = target[frontier]
            keep = tg >= 0
            tg, src = tg[keep], frontier[keep]
            if not tg.size:
                break
            np.add.at(acc, tg, acc[src])
            np.minimum.at(lo, tg, lo[src])
            np.maximum.at(hi, tg, hi[src])
            np.subtract.at(indeg, tg, 1)
            cand = np.unique(tg)
            frontier = cand[indeg[cand] == 0]
        left = np.flatnonzero(valid.ravel() & (indeg > 0))
        if not left.size:
            return acc.reshape(rows, cols), cut_loops, (lo == hi).reshape(rows, cols)
        # the cells left are on a loop or below one: walk each loop once
        on_loop = np.zeros(n, dtype=bool)
        on_loop[left] = True
        state = np.zeros(n, dtype=np.int8)
        loops = []
        for cell in left.tolist():
            path = []
            while cell >= 0 and on_loop[cell] and state[cell] == 0:
                state[cell] = 1
                path.append(cell)
                cell = int(target[cell])
            if cell >= 0 and on_loop[cell] and state[cell] == 1:
                loops.append(path[path.index(cell):])
            for p in path:
                state[p] = 2
        if not cut:
            return None, loops, None
        for members in loops:
            target[members[0]] = -1
            flat_dir[members[0]] = 0
        cut_loops.extend(loops)


def write_tif(path, array, x0, y0):
    rows, cols = array.shape
    ds = gdal.GetDriverByName("GTiff").Create(
        path, cols, rows, 1, gdal.GDT_Byte,
        ["COMPRESS=DEFLATE", "ZLEVEL=9", "PREDICTOR=2", "TILED=YES", "BLOCKXSIZE=512", "BLOCKYSIZE=512"])
    ds.SetGeoTransform((x0, COARSE, 0.0, y0, 0.0, -COARSE))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(25832)
    ds.SetProjection(srs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(0)
    band.WriteArray(array)
    ds.FlushCache()
    ds = None


def write_coverage(path, valid, x0, y0, min_area=1e6):
    """Outline of the cells with data as GeoJSON in WGS84, simplified to 50 m."""
    rows, cols = valid.shape
    mem = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
    mem.SetGeoTransform((x0, COARSE, 0.0, y0, 0.0, -COARSE))
    band = mem.GetRasterBand(1)
    band.WriteArray(valid.astype(np.uint8))
    src = osr.SpatialReference()
    src.ImportFromEPSG(25832)
    vec = gdal.GetDriverByName("MEM").Create("", 0, 0, 0, gdal.GDT_Unknown)
    layer = vec.CreateLayer("p", src, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    union = None
    for feature in layer:
        g = feature.GetGeometryRef()
        if g.GetArea() >= min_area:                 # leave out specks
            g = g.Simplify(50.0).Buffer(0)
            union = g if union is None else union.Union(g)
    dst = osr.SpatialReference()
    dst.ImportFromEPSG(4326)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    union.Transform(osr.CoordinateTransformation(src, dst))
    feature = {"type": "Feature", "properties": {"name": "Limfjorden"},
               "geometry": json.loads(union.ExportToJson(options=["COORDINATE_PRECISION=6"]))}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": [feature]}, fh, separators=(",", ":"))


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def run_merge(args):
    index = read_index(args.zips)
    x0, y0, rows, cols = global_grid(index)
    best = np.full((rows, cols), -1.0, dtype=np.float32)
    best_size = np.full((rows, cols), -1, dtype=np.int8)
    direction = np.zeros((rows, cols), dtype=np.uint8)
    fine_acc = np.zeros((rows, cols), dtype=np.float32)
    owner = np.full((rows, cols), -1, dtype=np.int16)
    tiles = sorted(index["fliser"], key=lambda t: t["flise_id"])
    missing = []
    for number, tile in enumerate(tiles):
        path = os.path.join(args.work, "tiles", tile["flise_id"] + ".npz")
        if not os.path.isfile(path):
            missing.append(tile["flise_id"])
            continue
        z = np.load(path)
        r0, c0 = int(z["r0"]), int(z["c0"])
        d, depth = z["direction"], z["depth"]
        window = (slice(r0, r0 + d.shape[0]), slice(c0, c0 + d.shape[1]))
        size = np.floor(np.log2(np.maximum(z["out_acc"], CLASS_FLOOR) / CLASS_FLOOR)).astype(np.int8)
        better = (z["n_valid"] >= MIN_VALID) & (
            (size > best_size[window]) | ((size == best_size[window]) & (depth > best[window])))
        best[window][better] = depth[better]
        best_size[window][better] = size[better]
        direction[window][better] = d[better]
        fine_acc[window][better] = z["out_acc"][better]
        owner[window][better] = number
    if missing:
        print("TILES MISSING:", ", ".join(missing))
        if not args.allow_missing:
            sys.exit(1)
    valid = best > 0
    print("cells with data: %d (%.0f km2)" % (valid.sum(), valid.sum() * COARSE * COARSE / 1e6), flush=True)

    # a cell whose neighbour belongs to another tile may point at a cell that points back
    # Where tiles meet, a cell may drain to a cell of another tile that drains back. Such a loop
    # is taken as a whole from the tile that has the largest stream on it; what is left after a
    # few rounds is opened at one cell.
    def repair(loops):
        by_tile = {}
        for members in loops:
            m = np.array(members, dtype=np.int64)
            by_tile.setdefault(int(owner.ravel()[m[np.argmax(fine_acc.ravel()[m])]]), []).append(m)
        for number, groups in by_tile.items():
            z = np.load(os.path.join(args.work, "tiles", tiles[number]["flise_id"] + ".npz"))
            m = np.concatenate(groups)
            r, c = m // cols - int(z["r0"]), m % cols - int(z["c0"])
            inside = (r >= 0) & (r < z["direction"].shape[0]) & (c >= 0) & (c < z["direction"].shape[1])
            m, r, c = m[inside], r[inside], c[inside]
            ok = z["n_valid"][r, c] >= MIN_VALID
            m, r, c = m[ok], r[ok], c[ok]
            direction.ravel()[m] = z["direction"][r, c]
            fine_acc.ravel()[m] = z["out_acc"][r, c]
            best.ravel()[m] = z["depth"][r, c]
            owner.ravel()[m] = number

    before = direction.copy() if args.debug else None
    repaired = 0
    for _round in range(8):
        acc, loops, one_tile = accumulate(direction, valid, owner, cut=False)
        if acc is not None:
            break
        repaired += len(loops)
        print("  loops between tiles: %d, taking each from one tile" % len(loops), flush=True)
        repair(loops)
    else:
        acc, loops, one_tile = accumulate(direction, valid, owner, cut=True)
    loops_cut = len(loops)
    cut_ha = [float(fine_acc.ravel()[np.array(m)].max()) * FINE * FINE / 1e4 for m in loops]
    print("loops repaired: %d | loops opened at a cell: %d (largest stream on one: %.1f ha)"
          % (repaired, loops_cut, max(cut_ha) if cut_ha else 0.0), flush=True)
    if args.debug:
        for name, array in (("before", before), ("direction", direction), ("best", best), ("owner", owner),
                            ("fine_acc", fine_acc), ("acc", acc), ("one_tile", one_tile)):
            np.save(os.path.join(args.work, "debug_%s.npy" % name), array)

    # compare with the 2 m model where its accumulation is complete: inside a tile's own catchment,
    # with everything upstream taken from that same tile
    core = valid & one_tile & (best >= CORE_DEPTH_M + COARSE)
    a10 = acc[core].astype(np.float64) * COARSE * COARSE
    a2 = fine_acc[core].astype(np.float64) * FINE * FINE
    report = {"cells": int(valid.sum()), "core_cells": int(core.sum()), "loops_repaired": int(repaired), "loops_cut": int(loops_cut), "classes": []}
    print("10 m catchment against the 2 m catchment of the same outlet pixel:")
    for lo, hi in ((1e4, 1e5), (1e5, 1e6), (1e6, 1e7), (1e7, 1e8), (1e8, 1e11)):
        pick = (a2 >= lo) & (a2 < hi)
        if not pick.any():
            continue
        rel = (a10[pick] - a2[pick]) / a2[pick] * 100.0
        row = {"from_ha": lo / 1e4, "to_ha": hi / 1e4, "outlets": int(pick.sum()),
               "median_pct": float(np.median(rel)), "median_abs_pct": float(np.median(np.abs(rel))),
               "p90_abs_pct": float(np.percentile(np.abs(rel), 90)),
               "p99_abs_pct": float(np.percentile(np.abs(rel), 99)),
               "within_5_pct": float((np.abs(rel) <= 5).mean() * 100),
               "within_10_pct": float((np.abs(rel) <= 10).mean() * 100)}
        report["classes"].append(row)
        print("  %8.0f-%-9.0f ha: %9d outlets, median %+5.1f %%, |median| %4.1f %%, 90 %% within %5.1f %%, "
              "99 %% within %6.1f %%, within 10 %%: %5.1f %%"
              % (row["from_ha"], row["to_ha"], row["outlets"], row["median_pct"], row["median_abs_pct"],
                 row["p90_abs_pct"], row["p99_abs_pct"], row["within_10_pct"]), flush=True)

    # crop to the data and write
    keep_r, keep_c = np.flatnonzero(valid.any(axis=1)), np.flatnonzero(valid.any(axis=0))
    ra, rb, ca, cb = int(keep_r[0]), int(keep_r[-1]) + 1, int(keep_c[0]), int(keep_c[-1]) + 1
    direction, acc, valid = direction[ra:rb, ca:cb], acc[ra:rb, ca:cb], valid[ra:rb, ca:cb]
    direction[~valid] = 0
    ox, oy = x0 + ca * COARSE, y0 - ra * COARSE
    os.makedirs(args.out, exist_ok=True)
    names = {"pointer": "limfjorden_d8_10m.tif", "accumulation": "limfjorden_acc_10m.tif",
             "coverage": "limfjorden_coverage.geojson"}
    # the plugin reads "no flow" and "no data" both as 0 in the pointer; data or not is in the accumulation
    write_tif(os.path.join(args.out, names["pointer"]), direction, ox, oy)
    write_tif(os.path.join(args.out, names["accumulation"]), encode_log8(acc), ox, oy)
    write_coverage(os.path.join(args.out, names["coverage"]), valid, ox, oy)
    files = {}
    for key, name in names.items():
        path = os.path.join(args.out, name)
        files[key] = {"file": name, "bytes": os.path.getsize(path), "sha256": sha256_of(path)}
    region = {
        "id": "limfjorden", "name": "Limfjorden (Denmark)", "epsg": 25832, "resolution_m": COARSE,
        "accumulation_encoding": "log8",
        "extent": [ox, oy - direction.shape[0] * COARSE, ox + direction.shape[1] * COARSE, oy],
        "rows": int(direction.shape[0]), "cols": int(direction.shape[1]),
        "core_km2": round(float(valid.sum()) * COARSE * COARSE / 1e6, 1),
        "files": files,
        "attribution": "Contains data from Klimadatastyrelsen (Danmarks Højdemodel and its hydrological "
                       "adjustments); conditioned at 2 m by Limfjordsrådets sekretariat "
                       "(oplandsgrundlag v%s)." % index.get("grundlag_version"),
        "method": "D8 flow directions of the 2 m conditioned model carried to 10 m along the 2 m flow "
                  "paths (tools/catchment_data/build_foundation.py).",
    }
    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"format": 1, "regions": [region]}, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(args.out, "comparison_2m.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    for key, entry in files.items():
        print("  %s: %s, %.1f MB" % (key, entry["file"], entry["bytes"] / 1e6))
    print("extent:", region["extent"], "| %d x %d" % (region["rows"], region["cols"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("tiles")
    p.add_argument("--zips", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--only", nargs="*")
    p.set_defaults(run=run_tiles)
    p = sub.add_parser("merge")
    p.add_argument("--zips", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--allow-missing", action="store_true")
    p.add_argument("--debug", action="store_true", help="keep the merged arrays in the work folder")
    p.set_defaults(run=run_merge)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
