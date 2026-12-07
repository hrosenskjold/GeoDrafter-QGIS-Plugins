# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The GeoDrafter Catchment panel: pick button, snapping, data status and the last result."""

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QProgressBar,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import Qgis, QgsApplication
from qgis.gui import QgsDockWidget, QgsMapLayerComboBox

try:  # QGIS 3.34+ and 4
    LINE_LAYERS = Qgis.LayerFilter.LineLayer
except AttributeError:  # older 3.x
    from qgis.core import QgsMapLayerProxyModel
    LINE_LAYERS = QgsMapLayerProxyModel.LineLayer

DEFAULT_TOLERANCE_M = 50.0


def _icon(name):
    return QgsApplication.getThemeIcon(name)


class CatchmentPanel(QgsDockWidget):
    """Signals what the user asks for; the plugin does the work."""

    download_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    coverage_requested = pyqtSignal()
    source_requested = pyqtSignal()
    zoom_requested = pyqtSignal()
    settings_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("GeoDrafterCatchmentPanel")
        self.setWindowTitle(self.tr("Catchment"))

        page = QWidget(self)
        outer = QVBoxLayout(page)
        self.setWidget(page)

        # Pick
        self.pick_button = QToolButton(page)
        self.pick_button.setObjectName("pick_button")
        self.pick_button.setText(self.tr("Click an outlet on the map"))
        self.pick_button.setIcon(_icon("/mActionCapturePoint.svg"))
        self.pick_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.pick_button.setCheckable(True)
        self.pick_button.setToolTip(self.tr(
            "Click where the water leaves: you get the area that drains to that point. "
            "Right click or Esc stops."))
        outer.addWidget(self.pick_button)

        # Snapping
        self.snap_box = QGroupBox(self.tr("Snap to stream"), page)
        self.snap_box.setObjectName("snap_box")
        self.snap_box.setCheckable(True)
        self.snap_box.setChecked(True)
        self.snap_box.setToolTip(self.tr(
            "On: the outlet moves to the nearest stream, so you do not have to hit the exact cell. "
            "Off: the catchment of exactly the cell you click."))
        form = QFormLayout(self.snap_box)
        self.snap_layer = QgsMapLayerComboBox(self.snap_box)
        self.snap_layer.setObjectName("snap_layer")
        self.snap_layer.setFilters(LINE_LAYERS)
        self.snap_layer.setAllowEmptyLayer(True, self.tr("Computed flow paths (no layer needed)"))
        self.snap_layer.setLayer(None)
        self.snap_layer.setToolTip(self.tr(
            "A line layer with streams (INSPIRE, GeoDanmark, your own), or the flow paths "
            "computed from the terrain model."))
        self.tolerance = QDoubleSpinBox(self.snap_box)
        self.tolerance.setObjectName("tolerance")
        self.tolerance.setRange(1.0, 2000.0)
        self.tolerance.setDecimals(0)
        self.tolerance.setSingleStep(10.0)
        self.tolerance.setSuffix(" m")
        self.tolerance.setValue(DEFAULT_TOLERANCE_M)
        self.tolerance.setToolTip(self.tr("How far from the click a stream may be"))
        form.addRow(self.tr("Snap to"), self.snap_layer)
        form.addRow(self.tr("Within"), self.tolerance)
        outer.addWidget(self.snap_box)

        self.keep_previous = QCheckBox(self.tr("Keep earlier catchments in the layer"), page)
        self.keep_previous.setObjectName("keep_previous")
        self.keep_previous.setChecked(True)
        outer.addWidget(self.keep_previous)

        # Result
        result_row = QHBoxLayout()
        self.result = QLabel(self.tr("No catchment yet"), page)
        self.result.setObjectName("result")
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.zoom_button = QToolButton(page)
        self.zoom_button.setIcon(_icon("/mActionZoomToSelected.svg"))
        self.zoom_button.setToolTip(self.tr("Zoom to the last catchment"))
        self.zoom_button.setEnabled(False)
        self.zoom_button.clicked.connect(self.zoom_requested)
        result_row.addWidget(self.result, 1)
        result_row.addWidget(self.zoom_button)
        outer.addLayout(result_row)

        # Data
        data_box = QGroupBox(self.tr("Precomputed data"), page)
        data_layout = QVBoxLayout(data_box)
        self.data_status = QLabel("", data_box)
        self.data_status.setObjectName("data_status")
        self.data_status.setWordWrap(True)
        data_layout.addWidget(self.data_status)
        self.progress = QProgressBar(data_box)
        self.progress.setRange(0, 100)
        self.progress.hide()
        data_layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.download_button = QPushButton(self.tr("Download"), data_box)
        self.download_button.setObjectName("download_button")
        self.download_button.clicked.connect(self._download_clicked)
        self.coverage_button = QPushButton(self.tr("Show coverage"), data_box)
        self.coverage_button.setToolTip(
            self.tr("Add the outline of the area with precomputed data to the map"))
        self.coverage_button.clicked.connect(self.coverage_requested)
        self.source_button = QPushButton(self.tr("Data source…"), data_box)
        self.source_button.setToolTip(self.tr("Use data from a folder or another web address"))
        self.source_button.clicked.connect(self.source_requested)
        buttons.addWidget(self.download_button)
        buttons.addWidget(self.coverage_button)
        buttons.addWidget(self.source_button)
        data_layout.addLayout(buttons)
        outer.addWidget(data_box)
        outer.addStretch(1)

        self._downloading = False
        self.snap_box.toggled.connect(self.settings_changed)
        self.snap_layer.layerChanged.connect(self.settings_changed)
        self.tolerance.valueChanged.connect(self.settings_changed)

    # -- state the plugin reads -------------------------------------------------------------

    def snap_enabled(self):
        return self.snap_box.isChecked()

    def snap_line_layer(self):
        """The chosen stream layer, or None for the computed flow paths."""
        return self.snap_layer.currentLayer()

    def tolerance_m(self):
        return float(self.tolerance.value())

    # -- state the plugin sets --------------------------------------------------------------

    def show_data_status(self, text, can_download):
        self.data_status.setText(text)
        if not self._downloading:
            self.download_button.setVisible(bool(can_download))

    def show_result(self, text, can_zoom=True):
        self.result.setText(text)
        self.zoom_button.setEnabled(bool(can_zoom))

    def set_downloading(self, on):
        self._downloading = bool(on)
        self.progress.setVisible(self._downloading)
        if on:
            self.progress.setValue(0)
            self.download_button.setText(self.tr("Cancel"))
            self.download_button.setVisible(True)
        else:
            self.download_button.setText(self.tr("Download"))

    def set_progress(self, percent):
        self.progress.setValue(int(percent))

    def _download_clicked(self):
        if self._downloading:
            self.cancel_requested.emit()
        else:
            self.download_requested.emit()
