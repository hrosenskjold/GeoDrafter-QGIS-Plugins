# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The 10 m data of GeoDrafter Catchment for a whole country part, from 2 m tiles of two kinds:
the published "oplandsgrundlag" zips (Limfjorden) and tiles conditioned here (folders with a
manifest.json). Same method as build_foundation.py, whose tile step it uses; the merge keeps
its work on the cells with data only, so a grid of a thousand million cells fits in memory.

    build_national.py tiles  --zips <folder> --library <folder> --work <folder>
    build_national.py merge  --zips <folder> --library <folder> --work <folder> --out <folder>
                             --region danmark --name "Denmark"
    build_national.py index  --out <folder> --regions danmark bornholm
"""
import argparse
import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
from osgeo import gdal, ogr, osr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_foundation as bf  # noqa: E402

gdal.UseExceptions()
COARSE, FINE, MIN_VALID = bf.COARSE, bf.FINE, bf.MIN_VALID
X0, Y0 = 400000.0, 6430000.0        # upper left corner of the 10 m grid all tiles are placed on
BORNHOLM_FROM_X = 800000.0
TRACE_STEPS = 400                   # 10 m cells a repaired loop is followed downstream in its tile
ROUNDS = 12
CONTROL_PCT = 98.0                  # of the 10-100 ha outlets within 10 % of the 2 m model


def log(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def sources(args):
    """[(tile id, path, extent, is new)] of every tile there is."""
    out = []
    if args.zips:
        for t in bf.read_index(args.zips)["fliser"]:
            path = os.path.join(args.zips, t["fil"])
            if os.path.isfile(path) and os.path.getsize(path) == t["bytes"]:
                out.append(("L_" + t["flise_id"], path, t["udstraekning"], False))
    if args.library and os.path.isdir(args.library):
        for name in sorted(os.listdir(args.library)):
            manifest = os.path.join(args.library, name, "manifest.json")
            if os.path.isfile(manifest):
                with open(manifest, encoding="utf-8") as fh:
                    out.append(("N_" + name, os.path.join(args.library, name), json.load(fh)["udstraekning"], True))
    return out


def region_of(extent):
    return "bornholm" if extent[0] >= BORNHOLM_FROM_X else "danmark"


def run_tiles(args):
    folder = os.path.join(args.work, "tiles10")
    os.makedirs(folder, exist_ok=True)
    jobs = []
    for tile_id, path, extent, _new in sources(args):
        out = os.path.join(folder, tile_id + ".npz")
        if not os.path.isfile(out):
            jobs.append(((extent[2] - extent[0]) * (extent[3] - extent[1]), (path, tile_id, X0, Y0, out)))
    jobs = [j for _size, j in sorted(jobs, key=lambda j: -j[0])]
    log("%d tiles to carry to 10 m" % len(jobs))
    done = failed = 0
    with Pool(args.workers, maxtasksperchild=4) as pool:
        for result in pool.imap_unordered(safe_tile, jobs):
            done += 1
            failed += result[1].startswith("FAILED")
            if result[1].startswith("FAILED") or done % 25 == 0 or done == len(jobs):
                log("[%d/%d] %s: %s" % (done, len(jobs), result[0], result[1]))
    log("TILES DONE: %d, %d failed" % (done, failed))


def safe_tile(job):
    try:
        return bf.process_tile(job)
    except Exception as exc:  # one bad tile must not stop the rest
        return job[1], "FAILED %s" % str(exc)[:300]


# -- the network on the cells with data -------------------------------------------------------------

def targets_of(direction, cells, lookup, valid_flat, rows, cols):
    """Number (among the cells with data) of the cell each of ``cells`` drains to, -1 for none."""
    out = np.full(cells.size, -1, dtype=np.int32)
    flat_dir = direction.ravel()
    step = 40_000_000
    for a in range(0, cells.size, step):
        c = cells[a:a + step].astype(np.int64)
        d = flat_dir[c]
        tr = c // cols + bf.D_ROW[d]
        tc = c % cols + bf.D_COL[d]
        ok = (d != 0) & (tr >= 0) & (tr < rows) & (tc >= 0) & (tc < cols)
        t = np.where(ok, tr * cols + tc, 0)
        ok &= valid_flat[t]
        part = out[a:a + step]
        part[ok] = lookup[t[ok]]
    return out


def accumulate(target, owner_c, cut):
    """Cells upstream of each cell (itself included), and whether they all come from one tile.

    Returns (accumulation, loops, one_tile). With loops in the network and ``cut`` False the
    loops are returned and the accumulation is None; with ``cut`` each loop is opened at one
    cell (its target becomes -1) and the loops opened are returned.
    """
    m = target.size
    cut_loops = []
    while True:
        acc = np.ones(m, dtype=np.int32)
        lo, hi = owner_c.copy(), owner_c.copy()
        indeg = np.zeros(m, dtype=np.int8)
        step = 100_000_000
        for a in range(0, m, step):
            t = target[a:a + step]
            indeg += np.bincount(t[t >= 0], minlength=m).astype(np.int8)
        frontier = np.flatnonzero(indeg == 0).astype(np.int32)
        while frontier.size:
            tg = target[frontier]
            keep = tg >= 0
            tg, src = tg[keep], frontier[keep]
            if not tg.size:
                break
            order = np.argsort(tg, kind="stable")
            tg, src = tg[order], src[order]
            first = np.flatnonzero(np.concatenate(([True], tg[1:] != tg[:-1])))
            u = tg[first]
            acc[u] += np.add.reduceat(acc[src], first)
            lo[u] = np.minimum(lo[u], np.minimum.reduceat(lo[src], first))
            hi[u] = np.maximum(hi[u], np.maximum.reduceat(hi[src], first))
            indeg[u] -= np.diff(np.concatenate((first, [tg.size]))).astype(np.int8)
            frontier = u[indeg[u] == 0]
        left = np.flatnonzero(indeg > 0)
        if not left.size:
            return acc, cut_loops, lo == hi
        del acc, lo, hi
        # the cells left are on a loop or below one: walk each loop once
        on_loop = np.zeros(m, dtype=bool)
        on_loop[left] = True
        state = np.zeros(m, dtype=np.int8)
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
        del on_loop, state
        if not cut:
            return None, loops, None
        for members in loops:
            target[members[0]] = -1
        cut_loops.extend(loops)


def write_coverage(path, valid, x0, y0, name, min_area=1e6, tolerance=100.0):
    rows, cols = valid.shape
    mem = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, gdal.GDT_Byte)
    mem.SetGeoTransform((x0, COARSE, 0.0, y0, 0.0, -COARSE))
    band = mem.GetRasterBand(1)
    band.WriteArray(valid.view(np.uint8))
    src = osr.SpatialReference()
    src.ImportFromEPSG(25832)
    vec = gdal.GetDriverByName("MEM").Create("", 0, 0, 0, gdal.GDT_Unknown)
    layer = vec.CreateLayer("p", src, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn("v", ogr.OFTInteger))
    gdal.Polygonize(band, band, layer, 0, [])
    multi = ogr.Geometry(ogr.wkbMultiPolygon)
    for feature in layer:
        g = feature.GetGeometryRef()
        if g.GetArea() >= min_area:                 # leave out specks
            g = g.Simplify(tolerance).Buffer(0)
            for part in ([g] if g.GetGeometryType() == ogr.wkbPolygon else [g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]):
                if part.GetGeometryType() == ogr.wkbPolygon and not part.IsEmpty():
                    multi.AddGeometry(part)
    union = multi.UnaryUnion()
    dst = osr.SpatialReference()
    dst.ImportFromEPSG(4326)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    union.Transform(osr.CoordinateTransformation(src, dst))
    feature = {"type": "Feature", "properties": {"name": name},
               "geometry": json.loads(union.ExportToJson(options=["COORDINATE_PRECISION=5"]))}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": [feature]}, fh, separators=(",", ":"))


def classes_of(a10, a2):
    rows = []
    for lo, hi in ((1e4, 1e5), (1e5, 1e6), (1e6, 1e7), (1e7, 1e8), (1e8, 1e11)):
        pick = (a2 >= lo) & (a2 < hi)
        if not pick.any():
            continue
        rel = np.abs((a10[pick] - a2[pick]) / a2[pick] * 100.0)
        rows.append({"from_ha": lo / 1e4, "to_ha": hi / 1e4, "outlets": int(pick.sum()),
                     "median_abs_pct": float(np.median(rel)), "p90_abs_pct": float(np.percentile(rel, 90)),
                     "p99_abs_pct": float(np.percentile(rel, 99)),
                     "within_5_pct": float((rel <= 5).mean() * 100), "within_10_pct": float((rel <= 10).mean() * 100)})
    return rows


def run_merge(args):
    every = [s for s in sources(args) if region_of(s[2]) == args.region]
    if args.only_new:
        every = [s for s in every if s[3]]
    tiles, missing = [], []
    for s in every:
        (tiles if os.path.isfile(os.path.join(args.work, "tiles10", s[0] + ".npz")) else missing).append(s)
    if missing:
        log("TILES NOT CARRIED TO 10 m (left out): %s" % ", ".join(s[0] for s in missing))
    ext = np.array([s[2] for s in tiles])
    ca = int((ext[:, 0].min() - X0) // COARSE) - 4
    cb = int(-(-(ext[:, 2].max() - X0) // COARSE)) + 4
    ra = int((Y0 - ext[:, 3].max()) // COARSE) - 4
    rb = int(-(-(Y0 - ext[:, 1].min()) // COARSE)) + 4
    rows, cols = rb - ra, cb - ca
    if rows * cols >= 2 ** 31:
        raise SystemExit("grid too large")
    log("%s: %d tiles, grid %d x %d" % (args.region, len(tiles), rows, cols))
    best = np.full((rows, cols), -1.0, dtype=np.float32)
    best_size = np.full((rows, cols), -1, dtype=np.int8)
    direction = np.zeros((rows, cols), dtype=np.uint8)
    fine_acc = np.zeros((rows, cols), dtype=np.float32)
    owner = np.full((rows, cols), -1, dtype=np.int16)

    def load(number):
        z = np.load(os.path.join(args.work, "tiles10", tiles[number][0] + ".npz"))
        return z, int(z["r0"]) - ra, int(z["c0"]) - ca

    for number in range(len(tiles)):
        z, r0, c0 = load(number)
        d, depth, out_acc = z["direction"], z["depth"], z["out_acc"]
        window = (slice(r0, r0 + d.shape[0]), slice(c0, c0 + d.shape[1]))
        size = np.floor(np.log2(np.maximum(out_acc, bf.CLASS_FLOOR) / bf.CLASS_FLOOR)).astype(np.int8)
        # a cell where the tile's flow ends (its edge, when the tile does not reach the sea) gives
        # way to a tile in which the water runs on
        runs, ran = d != 0, direction[window] != 0
        better = (z["n_valid"] >= MIN_VALID) & ((runs & ~ran) | ((runs == ran) & (
            (size > best_size[window]) | ((size == best_size[window]) & (depth > best[window])))))
        best[window][better] = depth[better]
        best_size[window][better] = size[better]
        direction[window][better] = d[better]
        fine_acc[window][better] = out_acc[better]
        owner[window][better] = number
    del best_size
    valid = best > 0
    cells = np.flatnonzero(valid.ravel()).astype(np.int32)       # grid number of each cell with data
    m = cells.size
    log("cells with data: %d (%.0f km2)" % (m, m * COARSE * COARSE / 1e6))
    lookup = np.cumsum(valid.ravel(), dtype=np.int32)
    lookup -= 1
    target = targets_of(direction, cells, lookup, valid.ravel(), rows, cols)
    owner_c = owner.ravel()[cells]

    # Where tiles meet, a cell may drain to a cell of another tile that drains back. Such a loop
    # is taken as a whole from the tile that has the largest stream on it; what is left after a
    # few rounds is opened at one cell.
    def repair(loops):
        by_tile = {}
        for members in loops:
            g = cells[np.array(members, dtype=np.int64)].astype(np.int64)
            by_tile.setdefault(int(owner.ravel()[g[np.argmax(fine_acc.ravel()[g])]]), []).append(g)
        for number, groups in by_tile.items():
            z, r0, c0 = load(number)
            g = np.concatenate(groups)
            r, c = g // cols - r0, g % cols - c0
            inside = (r >= 0) & (r < z["direction"].shape[0]) & (c >= 0) & (c < z["direction"].shape[1])
            g, r, c = g[inside], r[inside], c[inside]
            ok = z["n_valid"][r, c] >= MIN_VALID
            g, r, c = g[ok], r[ok], c[ok]
            d_t, acc_t, nv_t, depth_t = z["direction"], z["out_acc"], z["n_valid"], z["depth"]
            direction.ravel()[g] = d_t[r, c]
            fine_acc.ravel()[g] = acc_t[r, c]
            best.ravel()[g] = depth_t[r, c]
            owner.ravel()[g] = number
            changed = [g]
            # ... and the tile's own way on from the loop with it, until that reaches cells the tile
            # already has, or a stream another tile knows as larger
            for _step in range(TRACE_STEPS):
                code = d_t[r, c]
                r, c = r + bf.D_ROW[code], c + bf.D_COL[code]
                go = (code != 0) & (r >= 0) & (r < d_t.shape[0]) & (c >= 0) & (c < d_t.shape[1])
                r, c = r[go], c[go]
                go = nv_t[r, c] >= MIN_VALID
                r, c = r[go], c[go]
                g = (r + r0) * cols + (c + c0)
                mine = np.floor(np.log2(np.maximum(acc_t[r, c], bf.CLASS_FLOOR) / bf.CLASS_FLOOR))
                theirs = np.floor(np.log2(np.maximum(fine_acc.ravel()[g], bf.CLASS_FLOOR) / bf.CLASS_FLOOR))
                go = (owner.ravel()[g] != number) & (theirs <= mine)
                r, c, g = r[go], c[go], g[go]
                if not g.size:
                    break
                g, first = np.unique(g, return_index=True)
                r, c = r[first], c[first]
                direction.ravel()[g] = d_t[r, c]
                fine_acc.ravel()[g] = acc_t[r, c]
                best.ravel()[g] = depth_t[r, c]
                owner.ravel()[g] = number
                changed.append(g)
            g = np.concatenate(changed)
            k = lookup[g]
            target[k] = targets_of(direction, g.astype(np.int32), lookup, valid.ravel(), rows, cols)
            owner_c[k] = number

    repaired = 0
    for _round in range(ROUNDS):
        acc, loops, one_tile = accumulate(target, owner_c, cut=False)
        if acc is not None:
            break
        repaired += len(loops)
        log("  loops between tiles: %d, taking each from one tile" % len(loops))
        repair(loops)
    else:
        acc, loops, one_tile = accumulate(target, owner_c, cut=True)
        for members in loops:
            direction.ravel()[cells[members[0]]] = 0
    cut_ha = [float(fine_acc.ravel()[cells[np.array(mm)]].max()) * FINE * FINE / 1e4 for mm in loops]
    log("loops repaired: %d | loops opened at a cell: %d (largest stream on one: %.1f ha)"
        % (repaired, len(loops), max(cut_ha) if cut_ha else 0.0))
    lookup = target = None      # (not del: repair() above still names them)

    # compare with the 2 m model where its accumulation is complete: inside a tile's own catchment,
    # with everything upstream taken from that same tile
    core = one_tile & (best.ravel()[cells] >= bf.CORE_DEPTH_M + COARSE)
    is_new = np.array([s[3] for s in tiles])[owner_c]
    a10 = acc.astype(np.float64) * COARSE * COARSE
    a2 = fine_acc.ravel()[cells].astype(np.float64) * FINE * FINE
    report = {"region": args.region, "tiles": len(tiles), "tiles_left_out": [s[0] for s in missing],
              "cells": int(m), "core_cells": int(core.sum()), "loops_repaired": int(repaired),
              "loops_cut": len(loops), "largest_cut_ha": max(cut_ha) if cut_ha else 0.0}
    for key, pick in (("all", core), ("new_tiles", core & is_new), ("limfjord_tiles", core & ~is_new)):
        report[key] = classes_of(a10[pick], a2[pick])
        log("10 m catchment against the 2 m catchment of the same outlet pixel, %s:" % key)
        for row in report[key]:
            log("  %8.0f-%-9.0f ha: %9d outlets, |median| %4.1f %%, 90 %% within %5.1f %%, "
                "99 %% within %6.1f %%, within 10 %%: %5.1f %%"
                % (row["from_ha"], row["to_ha"], row["outlets"], row["median_abs_pct"],
                   row["p90_abs_pct"], row["p99_abs_pct"], row["within_10_pct"]))
    small = [r for r in report["new_tiles"] or report["all"] if r["from_ha"] == 10.0]
    report["control_pct"] = small[0]["within_10_pct"] if small else None
    report["passes"] = bool(small and small[0]["within_10_pct"] >= CONTROL_PCT)
    log("CONTROL (10-100 ha within 10 %%, at least %.0f %%): %s -> %s"
        % (CONTROL_PCT, report["control_pct"], "PASSES" if report["passes"] else "FAILS"))
    del core, is_new, a10, a2, one_tile
    owner_c = best = fine_acc = owner = None

    # the rasters, cropped to the data
    acc8 = np.zeros(rows * cols, dtype=np.uint8)
    step = 50_000_000
    for a in range(0, m, step):
        acc8[cells[a:a + step]] = bf.encode_log8(acc[a:a + step])
    acc8 = acc8.reshape(rows, cols)
    del acc
    cells = None
    direction[~valid] = 0
    keep_r, keep_c = np.flatnonzero(valid.any(axis=1)), np.flatnonzero(valid.any(axis=0))
    r_a, r_b, c_a, c_b = int(keep_r[0]), int(keep_r[-1]) + 1, int(keep_c[0]), int(keep_c[-1]) + 1
    direction, acc8, valid = direction[r_a:r_b, c_a:c_b], acc8[r_a:r_b, c_a:c_b], valid[r_a:r_b, c_a:c_b]
    ox, oy = X0 + (ca + c_a) * COARSE, Y0 - (ra + r_a) * COARSE
    os.makedirs(args.out, exist_ok=True)
    names = {"pointer": "%s_d8_10m.tif" % args.file_stem, "accumulation": "%s_acc_10m.tif" % args.file_stem,
             "coverage": "%s_coverage.geojson" % args.file_stem}
    # the plugin reads "no flow" and "no data" both as 0 in the pointer; data or not is in the accumulation
    bf.write_tif(os.path.join(args.out, names["pointer"]), np.ascontiguousarray(direction), ox, oy)
    bf.write_tif(os.path.join(args.out, names["accumulation"]), np.ascontiguousarray(acc8), ox, oy)
    log("rasters written")
    write_coverage(os.path.join(args.out, names["coverage"]), np.ascontiguousarray(valid), ox, oy, args.name)
    files = {}
    for key, name in names.items():
        path = os.path.join(args.out, name)
        files[key] = {"file": name, "bytes": os.path.getsize(path), "sha256": bf.sha256_of(path)}
        log("  %s: %s, %.1f MB" % (key, name, files[key]["bytes"] / 1e6))
    version = bf.read_index(args.zips).get("grundlag_version") if args.zips and not args.only_new else None
    attribution = ("Contains data from Klimadatastyrelsen (Danmarks Højdemodel, its hydrological adjustments "
                   "and the GeoDanmark streams)")
    if version is not None:
        attribution += ("; the Limfjord catchments conditioned at 2 m by Limfjordsrådets sekretariat "
                        "(oplandsgrundlag v%s)" % version)
    region = {
        "id": args.region, "name": args.name, "epsg": 25832, "resolution_m": COARSE,
        "accumulation_encoding": "log8",
        "extent": [ox, oy - direction.shape[0] * COARSE, ox + direction.shape[1] * COARSE, oy],
        "rows": int(direction.shape[0]), "cols": int(direction.shape[1]),
        "core_km2": round(float(valid.sum()) * COARSE * COARSE / 1e6, 1),
        "files": files,
        "attribution": attribution + ".",
        "method": "D8 flow directions of a 2 m conditioned model carried to 10 m along the 2 m flow "
                  "paths (tools/catchment_data/build_foundation.py).",
    }
    with open(os.path.join(args.out, "region_%s.json" % args.region), "w", encoding="utf-8") as fh:
        json.dump(region, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(args.out, "comparison_%s.json" % args.region), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    log("extent: %s | %d x %d | MERGE DONE" % (region["extent"], region["rows"], region["cols"]))


def run_index(args):
    regions = []
    for name in args.regions:
        with open(os.path.join(args.out, "region_%s.json" % name), encoding="utf-8") as fh:
            regions.append(json.load(fh))
    with open(os.path.join(args.out, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"format": 1, "regions": regions}, fh, ensure_ascii=False, indent=1)
    print("index.json:", ", ".join(r["id"] for r in regions))


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, run in (("tiles", run_tiles), ("merge", run_merge), ("index", run_index)):
        p = sub.add_parser(name)
        p.add_argument("--zips", default=os.path.join(here, "zips"))
        p.add_argument("--library", default=os.path.join(here, "library"))
        p.add_argument("--work", default=os.path.join(here, "work10"))
        p.add_argument("--out", default=os.path.join(here, "out"))
        p.add_argument("--workers", type=int, default=4)
        p.add_argument("--region", default="danmark")
        p.add_argument("--name", default="Denmark")
        p.add_argument("--file-stem", default=None)
        p.add_argument("--only-new", action="store_true", help="leave the Limfjord zips out")
        p.add_argument("--regions", nargs="*", default=["danmark"])
        p.set_defaults(run=run)
    args = parser.parse_args()
    if args.file_stem is None:
        args.file_stem = args.region
    if args.only_new:
        args.zips = None
    args.run(args)


if __name__ == "__main__":
    main()
