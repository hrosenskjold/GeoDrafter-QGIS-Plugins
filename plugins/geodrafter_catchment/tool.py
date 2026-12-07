# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Map tool: click where the water leaves – the outlet of the catchment."""

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import QgsApplication, QgsPointXY
from qgis.gui import QgsMapTool, QgsVertexMarker


class OutletMarker:
    """A cross on the canvas at the outlet that was used."""

    def __init__(self, canvas):
        self._canvas = canvas
        self._item = QgsVertexMarker(canvas)
        self._item.setIconType(QgsVertexMarker.IconType.ICON_CROSS)
        self._item.setIconSize(14)
        self._item.setPenWidth(3)
        self._item.setColor(QColor(220, 38, 38))
        self._item.hide()

    def show_at(self, point):
        self._item.setCenter(point)
        self._item.show()

    def hide(self):
        self._item.hide()

    def is_shown(self):
        return self._item.isVisible()

    def remove(self):
        self._item.hide()
        scene = self._canvas.scene()
        if scene is not None:
            scene.removeItem(self._item)


class OutletTool(QgsMapTool):
    """Left click = catchment of that position, right click or Esc = done."""

    picked = pyqtSignal(QgsPointXY)
    finished = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setCursor(QgsApplication.getThemeCursor(QgsApplication.Cursor.CrossHair))

    def canvasReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(QgsPointXY(self.toMapCoordinates(event.pos())))
        elif event.button() == Qt.MouseButton.RightButton:
            self.canvas().unsetMapTool(self)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.canvas().unsetMapTool(self)
            event.accept()
        else:
            event.ignore()

    def deactivate(self):
        super().deactivate()
        self.finished.emit()
