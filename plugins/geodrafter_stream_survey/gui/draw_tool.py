# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Map tool for drawing a cross-section: click its start, click its end. Right-click or Esc cancels the line
being drawn; the tool stays on for the next section."""

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import Qgis
from qgis.gui import QgsMapTool, QgsRubberBand


class DrawSectionTool(QgsMapTool):
    lineDrawn = pyqtSignal(object, object)     # start, end (QgsPointXY in the canvas CRS)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.start = None
        self.band = QgsRubberBand(canvas, Qgis.GeometryType.Line)
        self.band.setColor(QColor("#ff6a00"))
        self.band.setWidth(2)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _show(self, end):
        self.band.reset(Qgis.GeometryType.Line)
        self.band.addPoint(self.start, False)
        self.band.addPoint(end, True)

    def cancel(self):
        self.start = None
        self.band.reset(Qgis.GeometryType.Line)

    def canvasMoveEvent(self, event):  # noqa: N802 (Qt API name)
        if self.start is not None:
            self._show(event.mapPoint())

    def canvasReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.mapPoint()
        if self.start is None:
            self.start = pt
            self._show(pt)
            return
        start = self.start
        self.cancel()
        self.lineDrawn.emit(start, pt)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()

    def deactivate(self):
        self.cancel()
        super().deactivate()
