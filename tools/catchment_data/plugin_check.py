# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Run the installed plugin on the real data: from a local folder, or from the published address.

Usage: plugin_check.py <plugins_dir> <work_dir> <data folder, or "published"> [danmark] [bornholm] [-Word ...]
(run with the Python of QGIS; -Word leaves out the cases with that word in their name)
Settings, profile and downloads go to <work_dir>; the real QGIS profile is not touched.
"""
import os
import sys
import time

plugins_dir, work = sys.argv[1], sys.argv[2]
source = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] != "published" else ""
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, plugins_dir)

from qgis.PyQt.QtCore import QCoreApplication, QSettings  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

QCoreApplication.setOrganizationName("GeoDrafterCheck")
QCoreApplication.setApplicationName("catchment-check")
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, os.path.join(work, "settings"))

from qgis.core import Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsPointXY, QgsProject, QgsRectangle, QgsSettings  # noqa: E402
from qgis.gui import QgsMapCanvas  # noqa: E402

app = QgsApplication([], True, os.path.join(work, "profile"))
app.initQgis()
print("QGIS", Qgis.QGIS_VERSION)


class Bar:
    def __init__(self):
        self.log = []

    def pushWarning(self, title, text):  # noqa: N802
        self.log.append(("warning", text))

    def pushInfo(self, title, text):  # noqa: N802
        self.log.append(("info", text))

    def pushSuccess(self, title, text):  # noqa: N802
        self.log.append(("success", text))


class Iface:
    def __init__(self):
        self.window = QMainWindow()
        self.canvas = QgsMapCanvas(self.window)
        self.window.setCentralWidget(self.canvas)
        self.bar = Bar()

    def mainWindow(self):  # noqa: N802
        return self.window

    def mapCanvas(self):  # noqa: N802
        return self.canvas

    def messageBar(self):  # noqa: N802
        return self.bar

    def addDockWidget(self, area, dock):  # noqa: N802
        self.window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):  # noqa: N802
        self.window.removeDockWidget(dock)

    def addToolBarIcon(self, action):  # noqa: N802
        pass

    def removeToolBarIcon(self, action):  # noqa: N802
        pass

    def addPluginToMenu(self, name, action):  # noqa: N802
        pass

    def removePluginMenu(self, name, action):  # noqa: N802
        pass


import geodrafter_catchment  # noqa: E402
from geodrafter_catchment.datastore import DataStore  # noqa: E402

failed = []
iface = Iface()
iface.canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:25832"))
iface.canvas.setExtent(QgsRectangle(440000, 6215000, 585000, 6360000))
iface.window.show()
QgsSettings().setValue("geodrafter/catchment/online_ok", True)     # the user's "yes" to going online
plugin = geodrafter_catchment.classFactory(iface)
plugin.initGui()
plugin.store = DataStore(cache_root=os.path.join(work, "cache"))
plugin.store.set_source(source)
print("source:", plugin.store.source())
plugin.panel_action.setChecked(True)
app.processEvents()

import numpy as np  # noqa: E402
from osgeo import gdal  # noqa: E402

# (name, a point of the region, window to find the largest stream in or None, click or None, lowest, highest ha)
CASES = {
    "danmark": [("Ry Å (Limfjorden)", None, (541655, 6329135), 55000.0, 75000.0),
                ("largest stream of Jutland", (440000, 6050000, 620000, 6410000), None, 150000.0, 290000.0),
                ("Odense Å south of Odense", (580000, 6128000, 596000, 6138000), None, 40000.0, 65000.0),
                ("largest stream of Zealand", (625000, 6100000, 730000, 6215000), None, 60000.0, 95000.0),
                ("hillside in Himmerland", None, (545000, 6300000), None, None)],
    "bornholm": [("largest stream of Bornholm", (855000, 6100000, 900000, 6160000), None, 2000.0, 12000.0)],
}
wanted = [a for a in sys.argv[4:]] or ["danmark", "bornholm"]
skip = [a[1:] for a in wanted if a.startswith("-")]          # e.g. -Zealand: leave cases with that word out
wanted = [a for a in wanted if not a.startswith("-")]
START = {"danmark": QgsPointXY(541655, 6329135), "bornholm": QgsPointXY(875000, 6125000)}
for region_id in wanted:
    region, _xy = plugin._region_at(START[region_id])
    print("region:", region and (region.id, region.name, region.resolution), "| messages:", iface.bar.log)
    if region is None or region.id != region_id:
        failed.append("no region " + region_id)
        continue
    if not plugin.store.ready(region):
        megabytes = sum(int(e.get("bytes", 0)) for _u, _d, e in plugin.store.missing(region)) / 1e6
        print("downloading %.1f MB ..." % megabytes)
        t0 = time.time()
        plugin._pending = None
        plugin._start_download(region)
        last = -1
        while plugin.job is not None and time.time() - t0 < 3600:
            app.processEvents()
            value = plugin.panel.progress.value()
            if value // 25 != last:
                last = value // 25
                print("   %d %%" % value, flush=True)
            time.sleep(0.01)
        print("download ended after %.0f s | ready: %s | messages: %s" % (time.time() - t0, plugin.store.ready(region), iface.bar.log))
        if not plugin.store.ready(region):
            failed.append("download " + region_id)
            continue
    print("data status:", plugin.panel.data_status.text())
    ds = gdal.Open(plugin.store.path(region, "accumulation"))
    gt = ds.GetGeoTransform()
    for name, window, click, lo, hi in CASES[region_id]:
        if any(word in name for word in skip):
            continue
        if window is not None:
            c0 = max(int((window[0] - gt[0]) / gt[1]), 0)
            r0 = max(int((gt[3] - window[3]) / gt[1]), 0)
            c1 = min(int((window[2] - gt[0]) / gt[1]), ds.RasterXSize)
            r1 = min(int((gt[3] - window[1]) / gt[1]), ds.RasterYSize)
            if c1 <= c0 or r1 <= r0:
                print("  %-36s window outside the data" % name)
                failed.append(name)
                continue
            stored = ds.GetRasterBand(1).ReadAsArray(c0, r0, c1 - c0, r1 - r0)
            r, c = np.unravel_index(int(stored.argmax()), stored.shape)
            del stored
            point = QgsPointXY(gt[0] + (c0 + c + 0.5) * gt[1] + 60, gt[3] - (r0 + r + 0.5) * gt[1])
        else:
            point = QgsPointXY(*click)
        plugin.panel.snap_box.setChecked(True)
        plugin.panel.tolerance.setValue(150)
        iface.bar.log = []
        t0 = time.time()
        feature = plugin.pick(point)
        took = time.time() - t0
        if feature is None:
            print("  %-36s at %.0f, %.0f no feature: %s" % (name, point.x(), point.y(), iface.bar.log))
            if lo is not None:
                failed.append(name)
            continue
        ok = lo is None or lo <= feature["area_ha"] <= hi
        geom = feature.geometry()
        print("  %-36s at %.0f, %.0f: %10.1f ha, moved %5.0f m, %.1f s, valid %s, polygon/attribute %.4f %s"
              % (name, point.x(), point.y(), feature["area_ha"], feature["moved_m"], took, geom.isGeosValid(),
                 geom.area() / 1e4 / feature["area_ha"], "" if ok else "<-- OUTSIDE THE EXPECTED RANGE"))
        if not ok or not geom.isGeosValid():
            failed.append(name)
    ds = None
coverage = plugin.show_coverage()
print("  coverage layer:", coverage is not None and coverage.isValid() and coverage.featureCount(), "feature(s)")
if coverage is None:
    failed.append("coverage")
plugin.unload()
QgsProject.instance().removeAllMapLayers()
print("RESULT:", "all passed" if not failed else "FAILED: " + ", ".join(failed))
app.exitQgis()
