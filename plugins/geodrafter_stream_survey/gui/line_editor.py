# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Fix the proposed centre line by hand: the line goes on the map as a temporary layer in edit mode with
QGIS' vertex tool, and a small window applies or discards the changes."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout
from qgis.core import QgsFeature, QgsGeometry, QgsLineSymbol, QgsPointXY, QgsProject, QgsVectorLayer

from .i18n import tr

CRS = "EPSG:25832"


def edit_layer(coords, name):
    """A memory line layer (EPSG:25832) holding the line, drawn so it stands out while it is edited."""
    layer = QgsVectorLayer("LineString?crs=%s" % CRS, name, "memory")
    f = QgsFeature(layer.fields())
    f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in coords]))
    layer.dataProvider().addFeatures([f])
    layer.updateExtents()
    from qgis.core import QgsSingleSymbolRenderer
    layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple(
        {"line_color": "#ff6a00", "line_width": "1.0"})))
    return layer


def line_of(layer):
    """The edited line as [(x, y)] – the longest part when it was split – or None."""
    best = None
    for f in layer.getFeatures():
        g = f.geometry()
        if g is None or g.isEmpty():
            continue
        parts = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
        for part in parts:
            coords = [(p.x(), p.y()) for p in part]
            length = sum(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(coords, coords[1:]))
            if len(coords) >= 2 and (best is None or length > best[0]):
                best = (length, coords)
    return best[1] if best else None


class CenterlineEditor(QDialog):
    """Non-modal window beside the map while the centre line is edited. ``on_apply(coords)`` gets the line."""

    def __init__(self, iface, coords, on_apply, parent=None):
        super().__init__(parent or iface.mainWindow())
        self.iface, self.on_apply = iface, on_apply
        self.setWindowTitle(tr("Fix the centre line"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Tool)
        self.setModal(False)
        v = QVBoxLayout(self)
        lab = QLabel(tr("The centre line is on the map in orange, with the vertex tool on.\n\n"
                        "• Move a vertex: click it and click the new place.\n"
                        "• Add a vertex: double-click on the line.\n"
                        "• Delete a vertex: click it and press Delete.\n\n"
                        "Apply uses the line for the stationing; then build the cross-sections again."))
        lab.setWordWrap(True)
        v.addWidget(lab)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Apply).setText(tr("Apply"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Cancel"))
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self.apply)
        buttons.rejected.connect(self.reject)
        v.addWidget(buttons)
        self.layer = edit_layer(coords, tr("Centre line – being fixed"))
        project = QgsProject.instance()
        project.addMapLayer(self.layer, False)
        project.layerTreeRoot().insertLayer(0, self.layer)
        self.iface.setActiveLayer(self.layer)
        self.layer.startEditing()
        canvas = self.iface.mapCanvas()
        canvas.setExtent(self.layer.extent().buffered(20))
        canvas.refresh()
        tool = getattr(self.iface, "actionVertexToolActiveLayer", None) or getattr(self.iface, "actionVertexTool")
        tool().trigger()
        self.finished.connect(self._cleanup)
        project.layerWillBeRemoved.connect(self._layer_removed)

    def _layer_removed(self, layer_id):
        if self.layer is not None and layer_id == self.layer.id():
            self.layer = None            # removed from the Layers panel: nothing to apply
            self.reject()

    def apply(self):
        if self.layer is None:
            self.reject()
            return
        if self.layer.isEditable():
            self.layer.commitChanges()
        coords = line_of(self.layer)
        if coords is None:
            self.layer.startEditing()
            return                                   # nothing usable: keep editing
        self.accept()
        self.on_apply(coords)

    def _cleanup(self, _result=0):
        project = QgsProject.instance()
        try:
            project.layerWillBeRemoved.disconnect(self._layer_removed)
        except TypeError:
            pass
        if self.layer is not None and project.mapLayer(self.layer.id()) is not None:
            if self.layer.isEditable():
                self.layer.rollBack()
            project.removeMapLayer(self.layer.id())
        self.layer = None
