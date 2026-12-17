# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""GeoDrafter Catchment in Denmark – click a position, get the area that drains to it."""

import datetime
import math
import os

from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QApplication, QInputDialog, QMessageBox
from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsCsException, QgsFeature, QgsFillSymbol,
    QgsGeometry, QgsPointXY, QgsProject, QgsSettings, QgsVectorLayer,
)

try:  # Qt6 / QGIS 4
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5 / QGIS 3.40
    from qgis.PyQt.QtWidgets import QAction

from . import foundation
from .geodrafter_common import PUBLISH_AVAILABLE, share_as_web_map, show_about
from .geodrafter_common.toolbar import add_to_menu, add_to_toolbar, remove_actions

PLUGIN_NAME = "GeoDrafter Catchment in Denmark"
SETTING_ONLINE_OK = "geodrafter/catchment/online_ok"
SETTING_SNAP = "geodrafter/catchment/snap"
SETTING_TOLERANCE = "geodrafter/catchment/tolerance_m"
RESULT_LAYER_FLAG = "geodrafter_catchment/results"
LINE_REFINE_CELLS = 1     # after snapping to a line: take the flow path within this many cells
SMALL_CELLS = 1000        # below this the grid is coarse for the catchment (10 ha at 10 m)
RESULT_FIELDS = ("field=nr:integer&field=area_ha:double&field=area_km2:double&field=outlet_x:double"
                 "&field=outlet_y:double&field=snap:string(80)&field=moved_m:double&field=cell_m:double"
                 "&field=data:string(80)&field=note:string(160)&field=created:string(20)")


def tr(text):
    return QCoreApplication.translate("GeoDrafterCatchment", text)


def format_area(area_m2):
    """'12.3 ha (0.12 km²)' – hectares always, km² alongside."""
    hectares = area_m2 / 1e4
    km2 = area_m2 / 1e6
    decimals = 2 if hectares < 10 else (1 if hectares < 1000 else 0)
    ha_text = "%.*f" % (decimals, hectares)
    return "%s ha (%.2f km²)" % (ha_text, km2)


class GeoDrafterCatchmentPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(os.path.abspath(__file__))
        self.actions = []
        self.panel_action = None
        self.panel = None
        self.tool = None
        self.marker = None
        self.store = None
        self.job = None
        self._job_region = None
        self._pending = None          # map point waiting for a download
        self._rasters = {}            # region id -> (paths, RegionRasters)
        self._result_layer_id = None
        self._last_feature_id = None
        self._count = 0

    # -- QGIS plugin API ----------------------------------------------------------------------

    def initGui(self):  # noqa: N802
        window = self.iface.mainWindow()
        icon = QIcon(os.path.join(self.plugin_dir, "icon.svg"))
        self.panel_action = QAction(icon, tr("Catchment"), window)
        self.panel_action.setObjectName("GeoDrafterCatchmentAction")
        self.panel_action.setCheckable(True)
        self.panel_action.setToolTip(tr(
            "GeoDrafter Catchment in Denmark – click a position and get the area that drains to it"))
        self.panel_action.toggled.connect(self.show_panel)
        about = QAction(tr("About GeoDrafter Catchment in Denmark"), window)
        about.triggered.connect(lambda: show_about(window, self.plugin_dir))
        entries = [self.panel_action]
        if PUBLISH_AVAILABLE:
            share = QAction(tr("Share as web map…"), window)
            share.triggered.connect(lambda: share_as_web_map(self.iface, PLUGIN_NAME))
            entries.append(share)
        entries.append(about)
        add_to_toolbar(self.iface, self.panel_action)
        for action in entries:
            add_to_menu(self.iface, action)
            self.actions.append(action)

    def unload(self):
        canvas = self.iface.mapCanvas()
        if self.job is not None:
            self.job.cancel()
            self.job = None
        if self.tool is not None:
            if canvas.mapTool() is self.tool:
                canvas.unsetMapTool(self.tool)
            self.tool = None
        if self.marker is not None:
            self.marker.remove()
            self.marker = None
        if self.panel is not None:
            # the panel lives until Qt deletes it; a layer removed meanwhile must not reach us
            self.panel.blockSignals(True)
            self.iface.removeDockWidget(self.panel)
            self.panel.deleteLater()
            self.panel = None
        self._close_rasters()
        remove_actions(self.iface, self.actions)
        self.actions = []

    # -- building on first use ----------------------------------------------------------------

    def _build(self):
        from .datastore import DataStore
        from .panel import CatchmentPanel
        from .tool import OutletMarker, OutletTool

        canvas = self.iface.mapCanvas()
        settings = QgsSettings()
        self.store = self.store or DataStore()
        self.panel = CatchmentPanel(self.iface.mainWindow())
        self.panel.snap_box.setChecked(settings.value(SETTING_SNAP, True, type=bool))
        self.panel.tolerance.setValue(settings.value(SETTING_TOLERANCE, self.panel.tolerance_m(), type=float))
        self.panel.pick_button.toggled.connect(self.set_picking)
        self.panel.settings_changed.connect(self._save_settings)
        self.panel.download_requested.connect(self.download_here)
        self.panel.cancel_requested.connect(self._cancel_download)
        self.panel.coverage_requested.connect(self.show_coverage)
        self.panel.source_requested.connect(self.choose_source)
        self.panel.zoom_requested.connect(self.zoom_to_last)
        self.panel.visibilityChanged.connect(self._panel_visibility)
        self.tool = OutletTool(canvas)
        self.tool.picked.connect(self.pick)
        self.tool.finished.connect(self._tool_finished)
        self.marker = OutletMarker(canvas)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.panel)
        self._show_source_status()

    def show_panel(self, visible=True):
        if self.panel is None:
            if not visible:
                return
            self._build()
        self.panel.setUserVisible(bool(visible))
        if visible:
            self.set_picking(True)
        else:
            self.set_picking(False)

    def _panel_visibility(self, visible):
        if self.panel_action.isChecked() != visible:
            self.panel_action.blockSignals(True)
            self.panel_action.setChecked(visible)
            self.panel_action.blockSignals(False)
        if not visible:
            self.set_picking(False)

    def set_picking(self, on):
        canvas = self.iface.mapCanvas()
        if on and canvas.mapTool() is not self.tool:
            canvas.setMapTool(self.tool)
        elif not on and self.tool is not None and canvas.mapTool() is self.tool:
            canvas.unsetMapTool(self.tool)
        self._set_button(self.panel.pick_button, on)

    def _tool_finished(self):
        if self.panel is not None:
            self._set_button(self.panel.pick_button, False)

    @staticmethod
    def _set_button(button, on):
        if button.isChecked() != bool(on):
            button.blockSignals(True)
            button.setChecked(bool(on))
            button.blockSignals(False)

    def _save_settings(self):
        if self.panel is None:
            return
        settings = QgsSettings()
        settings.setValue(SETTING_SNAP, self.panel.snap_enabled())
        settings.setValue(SETTING_TOLERANCE, self.panel.tolerance_m())

    # -- data ---------------------------------------------------------------------------------

    def _warn(self, text):
        self.iface.messageBar().pushWarning(PLUGIN_NAME, text)

    def _info(self, text):
        self.iface.messageBar().pushInfo(PLUGIN_NAME, text)

    def _online_allowed(self):
        """The plugin fetches nothing from the web before the user has said yes once."""
        if self.store.is_local() or QgsSettings().value(SETTING_ONLINE_OK, False, type=bool):
            return True
        answer = QMessageBox.question(
            self.iface.mainWindow(), PLUGIN_NAME,
            tr("GeoDrafter Catchment in Denmark works on precomputed flow directions that are downloaded "
               "from\n{}\n\nNothing about you or your project is sent. Look for data there?")
            .format(self.store.source()))
        if answer != QMessageBox.StandardButton.Yes:
            return False
        QgsSettings().setValue(SETTING_ONLINE_OK, True)
        return True

    def _regions(self, refresh=False):
        """Regions of the data source, or None (with a message) when they cannot be had."""
        if not self._online_allowed():
            self.panel.show_data_status(tr("No data source in use. Choose one with Data source…"), False)
            return None
        try:
            return self.store.regions(refresh)
        except foundation.FoundationError as exc:
            self.panel.show_data_status(tr("No data: {}").format(exc), False)
            self._warn(tr("No precomputed data available: {}").format(exc))
            return None

    def _show_source_status(self):
        if self.store.is_local():
            text = tr("Data from the folder {}").format(self.store.source())
        elif QgsSettings().value(SETTING_ONLINE_OK, False, type=bool):
            text = tr("Data from {}").format(self.store.source())
        else:
            text = tr("Data is fetched for the area you click in, after you have said yes.")
        self.panel.show_data_status(text, False)

    def _show_region_status(self, region):
        if self.store.ready(region):
            text = tr("{name}, {res:g} m cells – ready").format(name=region.name, res=region.resolution)
            self.panel.show_data_status(text, False)
        else:
            megabytes = sum(int(e.get("bytes", 0)) for _u, _d, e in self.store.missing(region)) / 1e6
            text = tr("{name}, {res:g} m cells – not downloaded ({mb:.0f} MB)").format(
                name=region.name, res=region.resolution, mb=megabytes)
            self.panel.show_data_status(text, not self.store.is_local())

    def _region_points(self, regions, map_point):
        """The map position in each region's CRS: {epsg: (x, y)}."""
        map_crs = self.iface.mapCanvas().mapSettings().destinationCrs()
        context = QgsProject.instance().transformContext()
        points = {}
        for epsg in {r.epsg for r in regions}:
            crs = QgsCoordinateReferenceSystem.fromEpsgId(epsg)
            try:
                p = QgsCoordinateTransform(map_crs, crs, context).transform(map_point)
            except QgsCsException:
                continue
            points[epsg] = (p.x(), p.y())
        return points

    def _region_at(self, map_point):
        """(region, (x, y) in its CRS) for a map position, or (None, None) with a message."""
        regions = self._regions()
        if regions is None:
            return None, None
        points = self._region_points(regions, map_point)
        hits = sorted(foundation.regions_at(regions, points), key=lambda r: r.resolution)
        if not hits:
            names = ", ".join(r.name for r in regions) or tr("none")
            self._warn(tr("No precomputed data at this position. Areas with data: {}").format(names))
            return None, None
        return hits[0], points[hits[0].epsg]

    def _open_rasters(self, region):
        from .engine import RegionRasters

        paths = (self.store.path(region, "pointer"), self.store.path(region, "accumulation"))
        cached = self._rasters.get(region.id)
        if cached is not None and cached[0] == paths:
            return cached[1]
        if cached is not None:
            cached[1].close()
        rasters = RegionRasters(paths[0], paths[1], region.accumulation_encoding)
        self._rasters[region.id] = (paths, rasters)
        return rasters

    def _close_rasters(self):
        for _paths, rasters in self._rasters.values():
            rasters.close()
        self._rasters = {}

    def download_here(self):
        """Download the data for the middle of the map (the panel's Download button)."""
        region, _xy = self._region_at(QgsPointXY(self.iface.mapCanvas().center()))
        if region is not None:
            self._start_download(region)

    def _start_download(self, region):
        from .datastore import DownloadJob

        if self.job is not None:
            return
        items = self.store.missing(region)
        if not items:
            self._show_region_status(region)
            return
        self._job_region = region
        self.job = DownloadJob(items, self.iface.mainWindow())
        self.job.progress.connect(self.panel.set_progress)
        self.job.finished.connect(self._download_finished)
        self.panel.set_downloading(True)
        self.panel.show_data_status(tr("Downloading {} …").format(region.name), True)
        self.job.start()

    def _cancel_download(self):
        if self.job is not None:
            self.job.cancel()

    def _download_finished(self, ok, reason):
        region, self._job_region = self._job_region, None
        self.job = None
        if self.panel is None:
            return
        self.panel.set_downloading(False)
        pending, self._pending = self._pending, None
        if not ok:
            self._warn(tr("The data was not downloaded: {}").format(reason))
            self._show_region_status(region)
            return
        self._show_region_status(region)
        if pending is not None:
            self.pick(pending)
        else:
            self._info(tr("Data for {} is ready – click an outlet on the map.").format(region.name))

    def choose_source(self):
        from .datastore import DEFAULT_SOURCE

        text, ok = QInputDialog.getText(
            self.iface.mainWindow(), PLUGIN_NAME,
            tr("Folder or web address with index.json (empty = the published data):"),
            text="" if self.store.source() == DEFAULT_SOURCE else self.store.source())
        if not ok:
            return
        self._close_rasters()
        self.store.set_source(text)
        self._show_source_status()
        regions = self._regions(refresh=True)
        if regions:
            self._info(tr("Data source has {} area(s): {}").format(
                len(regions), ", ".join(r.name for r in regions)))

    def show_coverage(self):
        regions = self._regions()
        if not regions:
            return None
        added = None
        for region in regions:
            if "coverage" not in region.files:
                continue
            path = self.store.path(region, "coverage")
            if not os.path.isfile(path):
                from .datastore import fetch_text
                try:
                    text = fetch_text(foundation.join_source(self.store.source(),
                                                             region.files["coverage"]["file"]))
                except IOError as exc:
                    self._warn(tr("Could not get the coverage of {}: {}").format(region.name, exc))
                    continue
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            layer = QgsVectorLayer(path, tr("Catchment data coverage – {}").format(region.name), "ogr")
            if not layer.isValid():
                self._warn(tr("The coverage file of {} could not be read.").format(region.name))
                continue
            layer.renderer().setSymbol(QgsFillSymbol.createSimple(
                {"color": "13,148,136,25", "outline_color": "13,148,136,255", "outline_width": "0.5"}))
            QgsProject.instance().addMapLayer(layer)
            added = layer
        return added

    # -- the catchment ------------------------------------------------------------------------

    def pick(self, map_point):
        """Catchment of a map position (the tool's click). Returns the new feature or None."""
        from .engine import NoDataHere, delineate
        from .snapping import nearest_on_lines

        region, xy = self._region_at(map_point)
        if region is None:
            return None
        if not self.store.ready(region):
            self._show_region_status(region)
            if self.store.is_local():
                self._warn(tr("The files of {} are missing in the data folder.").format(region.name))
                return None
            megabytes = sum(int(e.get("bytes", 0)) for _u, _d, e in self.store.missing(region)) / 1e6
            answer = QMessageBox.question(
                self.iface.mainWindow(), PLUGIN_NAME,
                tr("Download the precomputed data for {name} ({mb:.0f} MB)? It is kept in your "
                   "QGIS profile and only downloaded once.").format(name=region.name, mb=megabytes))
            if answer == QMessageBox.StandardButton.Yes:
                self._pending = map_point
                self._start_download(region)
            return None
        self._show_region_status(region)
        try:
            rasters = self._open_rasters(region)
        except IOError as exc:
            self._warn(tr("The data for {} could not be opened: {}").format(region.name, exc))
            return None

        x, y = xy
        start, radius, snap_text, remark = (x, y), 0, tr("off"), ""
        if self.panel.snap_enabled():
            tolerance = self.panel.tolerance_m()
            line_layer = self.panel.snap_line_layer()
            if line_layer is None:
                radius = max(1, int(round(tolerance / region.resolution)))
                snap_text = tr("computed flow paths")
            else:
                hit = nearest_on_lines(line_layer, QgsPointXY(x, y),
                                       QgsCoordinateReferenceSystem.fromEpsgId(region.epsg), tolerance,
                                       QgsProject.instance().transformContext())
                if hit is None:
                    snap_text = tr("no line within {:.0f} m").format(tolerance)
                    remark = tr("No line of {layer} within {tol:.0f} m – used the clicked cell.").format(
                        layer=line_layer.name(), tol=tolerance)
                else:
                    start, radius, snap_text = (hit[0].x(), hit[0].y()), LINE_REFINE_CELLS, line_layer.name()

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result = delineate(rasters, start[0], start[1], radius)
        except NoDataHere:
            self._warn(tr("No precomputed data at this position (outside the covered area, or water)."))
            return None
        finally:
            QApplication.restoreOverrideCursor()

        geometry = QgsGeometry.unaryUnion([self._from_wkb(part) for part in result.wkb_parts])
        if not geometry.isGeosValid():
            geometry = geometry.makeValid()
        geometry.convertToMultiType()
        moved = math.hypot(result.outlet[0] - x, result.outlet[1] - y)
        notes = []
        if result.at_data_edge:
            notes.append(tr("reaches the edge of the data – may be cut off"))
        if result.cells < SMALL_CELLS:
            notes.append(tr("small catchment: {:g} m cells are coarse for this size")
                         .format(region.resolution))
        feature = self._add_result(region, geometry, result, snap_text, moved, "; ".join(notes))

        map_crs = self.iface.mapCanvas().mapSettings().destinationCrs()
        to_map = QgsCoordinateTransform(QgsCoordinateReferenceSystem.fromEpsgId(region.epsg), map_crs,
                                        QgsProject.instance().transformContext())
        try:
            self.marker.show_at(to_map.transform(QgsPointXY(*result.outlet)))
        except QgsCsException:
            self.marker.hide()
        text = tr("Catchment: {}").format(format_area(result.area_m2))
        if self.panel.snap_enabled() and moved > region.resolution:
            text += tr(" – outlet moved {:.0f} m").format(moved)
        self.panel.show_result(text + (" · " + "; ".join(notes) if notes else ""))
        message = " ".join(part for part in (text + ".", remark) if part)
        if notes:
            self._warn(message + " " + "; ".join(notes).capitalize() + ".")
        else:
            self.iface.messageBar().pushSuccess(PLUGIN_NAME, message)
        return feature

    @staticmethod
    def _from_wkb(wkb):
        geometry = QgsGeometry()
        geometry.fromWkb(wkb)
        return geometry

    def result_layer(self, epsg=None):
        """The layer the catchments go to; made on first use (and again if it was removed)."""
        layer = QgsProject.instance().mapLayer(self._result_layer_id) if self._result_layer_id else None
        if layer is not None or epsg is None:
            return layer
        uri = "MultiPolygon?crs=EPSG:%d&%s" % (epsg, RESULT_FIELDS)
        layer = QgsVectorLayer(uri, tr("Catchments"), "memory")
        layer.setCustomProperty(RESULT_LAYER_FLAG, 1)
        layer.renderer().setSymbol(QgsFillSymbol.createSimple(
            {"color": "37,99,235,70", "outline_color": "29,78,216,255", "outline_width": "0.6"}))
        QgsProject.instance().addMapLayer(layer)
        self._result_layer_id = layer.id()
        self._count = 0
        return layer

    def _add_result(self, region, geometry, result, snap_text, moved, note):
        layer = self.result_layer(region.epsg)
        region_crs = QgsCoordinateReferenceSystem.fromEpsgId(region.epsg)
        if layer.crs() != region_crs:
            geometry.transform(QgsCoordinateTransform(region_crs, layer.crs(),
                                                      QgsProject.instance().transformContext()))
        provider = layer.dataProvider()
        if not self.panel.keep_previous.isChecked():
            provider.truncate()
        self._count += 1
        feature = QgsFeature(layer.fields())
        feature.setGeometry(geometry)
        feature.setAttributes([
            self._count, round(result.area_m2 / 1e4, 2), round(result.area_m2 / 1e6, 4),
            round(result.outlet[0], 1), round(result.outlet[1], 1), snap_text, round(moved, 1),
            region.resolution, region.name, note,
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        ])
        ok, added = provider.addFeatures([feature])
        layer.updateExtents()
        layer.triggerRepaint()
        self._last_feature_id = added[0].id() if ok and added else None
        return added[0] if ok and added else None

    def zoom_to_last(self):
        layer = self.result_layer()
        if layer is None or self._last_feature_id is None:
            return
        feature = layer.getFeature(self._last_feature_id)
        if not feature.isValid() or not feature.hasGeometry():
            return
        canvas = self.iface.mapCanvas()
        box = feature.geometry().boundingBox()
        to_map = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(),
                                        QgsProject.instance().transformContext())
        try:
            box = to_map.transformBoundingBox(box)
        except QgsCsException:
            return
        box.scale(1.1)
        canvas.setExtent(box)
        canvas.refresh()
