# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Condition the catchments of one or more phases, several at a time.

Each tile runs the (work copy of the) N-regneark batch script in its own process, as that script
does itself; this driver only chooses what runs together so memory holds, waits for the terrain
squares a tile needs, and keeps going when a tile fails.

    run_conditioning.py --phases jylland oerne bornholm --workers 6

Expects beside this file: todo.gpkg (from plan.py), dhm/ (from dhm_fetch.py), nregneark/Scripts/
(the scripts of the Vandprojekter N-regneark plugin of Limfjordsrådets sekretariat, set to burn the
GeoDanmark network lines and to keep only the D8 pointer and accumulation) with its Grunddata/
(DHMLinje adjustment lines, Vandloeb_GeoDanmark/vandloebsmidte.gpkg from make_streams.py), and wb/
(the Whitebox Workflows for QGIS plugin and the whitebox-workflows package).
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from osgeo import gdal, ogr

gdal.UseExceptions()
HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "nregneark" / "Scripts"
BATCH = SCRIPTS / "Praeberegn_Oplandsgrundlag.py"
MARGIN = 500.0


def load_batch():
    spec = importlib.util.spec_from_file_location("praeberegn_kopi", BATCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def squares_of(geom):
    xmin, xmax, ymin, ymax = geom.GetEnvelope()
    return [(n, e) for e in range(int((xmin - MARGIN) // 5000), int((xmax + MARGIN) // 5000) + 1)
            for n in range(int((ymin - MARGIN) // 5000), int((ymax + MARGIN) // 5000) + 1)]


def terrain_ready(root, geom):
    for n5, e5 in squares_of(geom):
        folder = root / ("DTM_%d_%d_TIF_UTM32-ETRS89" % (n5 * 5000 // 10000, e5 * 5000 // 10000))
        if not (folder / ("_done_%d_%d" % (n5, e5))).is_file():
            return False
    return True


def cells_of(geom):
    xmin, xmax, ymin, ymax = geom.GetEnvelope()
    return (xmax - xmin + 2 * MARGIN) * (ymax - ymin + 2 * MARGIN) / 4.0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phases", nargs="+", required=True)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--budget", type=float, default=450e6, help="2 m cells in work at the same time")
    parser.add_argument("--max-cells", type=float, default=0, help="leave larger tiles for later")
    parser.add_argument("--library", default=str(HERE / "library"))
    parser.add_argument("--work", default=str(HERE / "work"))
    parser.add_argument("--dhm", default=str(HERE / "dhm"))
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()
    library, work, dhm = Path(args.library), Path(args.work), Path(args.dhm)
    logs = HERE / "logs"
    for folder in (library, work, logs, work / "_valgte"):
        folder.mkdir(parents=True, exist_ok=True)
    batch = load_batch()

    def log(text=""):
        print(time.strftime("%H:%M:%S ") + text, flush=True)

    ds = ogr.Open(str(HERE / "todo.gpkg"))
    layer = ds.GetLayer(0)
    jobs = []
    for phase in args.phases:
        layer.SetAttributeFilter("fase = '%s'" % phase)
        chosen = []
        for f in layer:
            g = f.GetGeometryRef().Clone()
            g.FlattenTo2D()
            name = f.GetField("navn") or ""
            chosen.append((batch._flise_id(name, f.GetField("fid0")), name, g))
        chosen.sort(key=lambda t: t[2].GetArea())
        chosen = batch.saml_smaa(chosen, 3.0, 10.0, log=log)
        log("%s: %d tiles" % (phase, len(chosen)))
        jobs += [(phase,) + c for c in chosen]
    if args.only:
        jobs = [j for j in jobs if j[1] in args.only]
    if args.max_cells:
        jobs = [j for j in jobs if cells_of(j[3]) <= args.max_cells]
    # phases in order; within a phase the small ones first, so results come early
    order = {p: i for i, p in enumerate(args.phases)}
    jobs.sort(key=lambda j: (order[j[0]], cells_of(j[3])))

    env = dict(os.environ)
    env["GEODRAFTER_WB"] = str(HERE / "wb")
    pending = [j for j in jobs if not (library / j[1] / "manifest.json").is_file()]
    log("%d tiles in all, %d already there, %d to do" % (len(jobs), len(jobs) - len(pending), len(pending)))
    running, failed, done, attempts = [], [], 0, {}
    t0 = time.time()
    waiting_logged = 0

    def start(job):
        phase, tile_id, name, geom = job
        geometry_file = batch.skriv_omraade(geom, work / "_valgte" / (tile_id + ".gpkg"), 25832)
        command = [sys.executable, str(BATCH), "--oplande", str(HERE / "todo.gpkg"), "--bibliotek", str(library),
                   "--geometri-fil", str(geometry_file), "--flise-id", tile_id, "--flise-navn", name,
                   "--i-samme-proces", "--forsoeg", "1", "--margin", str(MARGIN), "--epsg", "25832",
                   "--arbejdsmappe", str(work), "--dhm", str(dhm)]
        out = open(logs / (tile_id + ".log"), "a", encoding="utf-8")
        process = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cells = cells_of(geom)
        running.append({"job": job, "process": process, "out": out, "start": time.time(), "cells": cells,
                        "limit": 2400 + cells / 1e6 * 45})

    while pending or running:
        # finished or overdue
        for r in list(running):
            code = r["process"].poll()
            overdue = time.time() - r["start"] > r["limit"]
            if code is None and not overdue:
                continue
            if code is None:
                r["process"].kill()
                r["process"].wait()
            r["out"].close()
            running.remove(r)
            phase, tile_id, name, geom = r["job"]
            ok = (library / tile_id / "manifest.json").is_file()
            minutes = (time.time() - r["start"]) / 60
            if ok:
                done += 1
                log("ok     %-34s %7.1f km2 %6.0f mio. cells %5.1f min  (%d done, %d left, %d running, %.1f h)"
                    % (tile_id, geom.GetArea() / 1e6, r["cells"] / 1e6, minutes, done, len(pending), len(running),
                       (time.time() - t0) / 3600))
            else:
                attempts[tile_id] = attempts.get(tile_id, 0) + 1
                reason = "over the time limit" if overdue else "exit %s" % code
                tail = ""
                try:
                    with open(logs / (tile_id + ".log"), encoding="utf-8", errors="replace") as fh:
                        lines = [line.strip() for line in fh if line.strip()]
                    tail = lines[-1][:160] if lines else ""
                except OSError:
                    pass
                if attempts[tile_id] < 2 and not overdue:
                    pending.append(r["job"])
                    log("retry  %-34s %s after %.1f min: %s" % (tile_id, reason, minutes, tail))
                else:
                    failed.append((tile_id, reason, tail))
                    log("FAILED %-34s %s after %.1f min: %s" % (tile_id, reason, minutes, tail))
        # start what fits
        in_work = sum(r["cells"] for r in running)
        started = False
        for job in list(pending):
            if len(running) >= args.workers:
                break
            cells = cells_of(job[3])
            if running and in_work + cells > args.budget:
                continue
            if not terrain_ready(dhm, job[3]):
                continue
            pending.remove(job)
            start(job)
            in_work += cells
            started = True
        if not running and pending and not started:
            if time.time() - waiting_logged > 600:
                log("waiting for terrain: %d tiles cannot start yet" % len(pending))
                waiting_logged = time.time()
            if time.time() - t0 > 60:
                try:
                    fetched = "DONE:" in open(HERE / "dhm_fetch.log", encoding="utf-8", errors="replace").read()[-400:]
                except OSError:
                    fetched = False
                if fetched and not any(terrain_ready(dhm, j[3]) for j in pending):
                    for job in pending:
                        failed.append((job[1], "terrain missing", ""))
                        log("FAILED %-34s terrain squares missing" % job[1])
                    pending = []
        with open(HERE / ("status_%s.json" % "_".join(args.phases)), "w", encoding="utf-8") as fh:
            json.dump({"done": done, "pending": len(pending), "running": [r["job"][1] for r in running],
                       "failed": failed, "hours": (time.time() - t0) / 3600}, fh, indent=1)
        time.sleep(5)
    log("FINISHED %s: %d done, %d failed, %.1f h" % (" ".join(args.phases), done, len(failed), (time.time() - t0) / 3600))
    for tile_id, reason, tail in failed:
        log("   failed: %s (%s) %s" % (tile_id, reason, tail))


if __name__ == "__main__":
    main()
