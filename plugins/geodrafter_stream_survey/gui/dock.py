# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The dock panel: the seven steps with status, the settings of the selected step, data check below."""

import os

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QRadioButton, QSpinBox, QSplitter,
    QStackedWidget, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .i18n import tr

STEP_TITLES = (
    "Import survey", "Centre line and station", "Cross-sections", "Terrain extension",
    "Structures and drains", "Data check", "Long profile and export")

READERS = (("", "Automatic"), ("emlid_csv", "Emlid Flow CSV"), ("csv", "Other CSV"),
           ("field_text", "Text file, columns by position"), ("shapefile", "Shapefile (.shp/.zip)"),
           ("dxf", "DXF"))
EXPORTS = (("vex", "VASP file (.vex)…"), ("csv", "Section points as CSV…"), ("long_csv", "Long profile as CSV…"),
           ("hecras", "HEC-RAS geometry (.g01)…"), ("mike", "MIKE cross-sections (.txt)…"),
           ("pdf", "PDF profile sheets…"))
# what can go into the VASP file: key -> label; the keys are the object kinds of core.vex
VEX_PARTS = (("sections", "Cross-sections"),
             ("1/1", "Intermediate points (bed and water level) and break points"), ("1/6", "Pipe inflows"),
             ("1/7", "Ditch inflows"), ("1/13", "Staff gauges"), ("2", "Pipes and culverts"),
             ("3/5", "Manholes"))
STRUCTURE_COLUMNS = ("Name", "Code", "Type", "In VASP", "Station", "Offset", "Elevation", "Diameter [mm]",
                     "Description", "Bed", "Water level", "Above bed", "Below water")
DIAMETER_COLUMN = STRUCTURE_COLUMNS.index("Diameter [mm]")
VASP_COLUMN = STRUCTURE_COLUMNS.index("In VASP")
# the columns that can be typed in step 5 -> what they change (SurveyState.edit_structure)
STRUCTURE_EDITS = {STRUCTURE_COLUMNS.index("Code"): "code", STRUCTURE_COLUMNS.index("Elevation"): "z",
                   DIAMETER_COLUMN: "diameter", STRUCTURE_COLUMNS.index("Description"): "description"}
# what a single point becomes in the VASP file (core.vex.vasp_roles)
VASP_ROLE_LABELS = {
    "cover": "Manhole: cover", "bottom": "Manhole: bottom", "water": "Manhole: water level",
    "main_in": "Manhole: main line in", "main_out": "Manhole: main line out",
    "in_terrain": "Manhole: terrain at the main line in", "out_terrain": "Manhole: terrain at the main line out",
    "drain": "Manhole: drain inflow", "again": "Manhole: measured again (not used)",
    "excluded": "Left out by you", "unused": "Left out (no place in the manhole)",
    "no_manhole": "Left out (no manhole cover or bottom nearby)",
    "1/1": "Break point of the stream line", "1/6": "Pipe inflow", "1/7": "Ditch inflow",
    "1/13": "Staff gauge", "2/2": "Pipe/culvert inlet", "2/3": "Pipe/culvert outlet",
    "bridge_deck": "Bridge: top of the deck in its section",
    "": "Not in the VASP file"}


def vasp_role_label(key):
    return tr(VASP_ROLE_LABELS.get(key, key))


# what a VASP code is, for the code choice in step 5
TAG_LABELS = {
    200: "Pipe inflow, left (invert)", 201: "Pipe inflow, right (invert)", 202: "Ditch inflow, right",
    203: "Ditch inflow, left", 204: "Staff gauge, left", 205: "Staff gauge, right",
    209: "Intermediate point at the stream centre", 210: "Intermediate water level",
    220: "Break point of the stream line", 221: "Intermediate bed point", 231: "Other point, left",
    232: "Other point, right", 233: "Other point", 234: "Fixed (hard) bed", 235: "Bank top, left",
    236: "Bank top, right", 240: "Pipe inflow, left (top of pipe)", 241: "Pipe inflow, right (top of pipe)",
    300: "Culvert inlet (invert)", 301: "Culvert inlet (top of pipe)", 302: "Culvert outlet (invert)",
    303: "Culvert outlet (top of pipe)", 304: "Culvert, sediment level", 305: "Culvert, water level",
    306: "Culvert, terrain", 307: "Pipe bridge, top of the deck",
    400: "Manhole: cover", 401: "Manhole: bottom", 402: "Manhole: sediment level",
    403: "Manhole: terrain at the main line in", 404: "Manhole: main line in (invert)",
    405: "Manhole: sediment at the main line in", 406: "Manhole: terrain at the main line out",
    407: "Manhole: main line out (invert)", 408: "Manhole: sediment at the main line out",
    409: "Manhole: water level", 410: "Manhole: drain inflow, left", 411: "Manhole: drain inflow, right"}


class _CodeDelegate(QStyledItemDelegate):
    """The code cell in step 5: a list of the codes a structure can get, or a code typed in."""

    def __init__(self, dock):
        super().__init__(dock.st_table)
        self.dock = dock

    def createEditor(self, parent, _option, _index):  # noqa: N802 (Qt API name)
        cb = QComboBox(parent)
        cb.setEditable(True)
        for code, label in self.dock._code_choices:
            cb.addItem(label, code)
        cb.view().setMinimumWidth(cb.view().sizeHintForColumn(0) + 24)
        return cb

    def setEditorData(self, editor, index):  # noqa: N802
        code = index.data() or ""
        i = editor.findData(code)
        if i >= 0:
            editor.setCurrentIndex(i)
        else:
            editor.setEditText(code)

    def setModelData(self, editor, model, index):  # noqa: N802
        i, text = editor.currentIndex(), editor.currentText().strip()
        code = editor.itemData(i) if i >= 0 and editor.itemText(i) == text else text
        if code != (index.data() or ""):
            model.setData(index, code)


GROUPING = (("auto", "Automatic"), ("attribute", "Section number in the code attribute (Profil)"),
            ("name", "Section number in the point name (P12-03)"),
            ("description", "Section number in the description"),
            ("markers", "Start and end codes (VASP: profile start … profile end)"),
            ("order", "Survey order and distance"),
            ("none", "No cross-sections – bed points only (draw sections on the map)"))

# How to fix each kind of finding, and the step whose page helps (None: the profile view or the map)
_CODES = "A start or end code is missing or wrong in the survey file. Look at the points in the profile view, " \
         "correct the code there or in the survey file and import again – or ignore it if the section is right."
_TERRAIN = "The terrain model and the survey differ at the bank top. Check the bank top code; in the profile " \
           "view you can remove the terrain-model part of a side if it is wrong (vegetation, a new ditch)."
CHECK_HINTS = {
    "no_bank_top": ("Give the bank top its code in the profile view (Fix), or untick 'Every section needs a "
                    "bank top' in step 6 if bank tops are not coded in your surveys.", None),
    "no_water_level": ("Give the water level its code in the profile view (Fix), or untick 'Every section "
                       "needs a water level' in step 6 if water levels are only measured in some sections.",
                       None),
    "no_end_code": (_CODES, None), "two_mid_points": (_CODES, None), "outside_section": (_CODES, None),
    "far_from_line": ("The point lies off the section line. Move it in the profile view, or check that it "
                      "belongs to this section. The limit is set in step 6.", None),
    "not_fix": ("The GNSS solution was not FIX. Check the point and measure it again, or accept it (Ignore).",
                None),
    "rms": ("The elevation accuracy is poor. Check the point and measure it again, or accept it (Ignore).",
            None),
    "spacing": ("Long distance between two sections – a section may be missing. Ignore it if it was "
                "planned so.", None),
    "bed_above_water": ("The bed lies above the water level – usually a wrong code or a wrong water level. "
                        "Check the codes in the profile view.", None),
    "dhm_jump": (_TERRAIN, None), "terrain_error": (_TERRAIN, None), "terrain_shifted": (_TERRAIN, None),
    "terrain_from_outer_point": ("There is no bank top on this side, so the terrain model joins the outermost "
                                 "measured point. Check that it lies on the bank.", None),
    "terrain_no_data": ("The terrain model has no value here. Check the token or the terrain model in "
                        "step 4.", 3),
    "centerline_distance": ("The centre line does not follow the surveyed bed. In step 2, fix the line by "
                            "hand (Fix the line…), or build the line from the survey.", 1),
    "centerline_source": ("The national line could not be used. Build the line from the survey or choose "
                          "your own line in step 2.", 1),
    "no_profiles": ("No cross-sections were found. Check the grouping in step 3.", 2),
    "bed_only": ("The survey has bed points only. Draw a cross-section across the stream in step 3 (Draw a "
                 "cross-section on the map) – it is read from the terrain model, with the bed points on the "
                 "line.", 2),
    "bed_code": ("The bed seems to be measured with another code. Open the code button in step 1 (Check the "
                 "VASP codes / Unknown codes), give that code the type Bed and save – the survey is imported "
                 "again with it.", 0),
    "bed_code_auto": ("For information: these points are taken as the bed. If they are not, open the code button "
                      "in step 1, give the code another type and save.", 0),
    "no_sections": ("For information: step 3 was skipped. Draw cross-sections on the map in step 3 if you need "
                    "some.", 2),
    "drawn_unused": ("The drawn line does not cross the centre line. Delete it in the cross-section panel and "
                     "draw it again across the stream.", None),
    "drain_below_bed": ("For information: the drain lies below the bed. Check its code if it is unexpected.",
                        None),
    "drain_submerged": ("For information: the drain lies below the water level.", None),
    "manhole_no_bottom": ("The manhole has no bottom (code BRONDBUND). Measure it, or check in step 5 whether "
                          "its points became two manholes (a second cover starts a new one); correct the code "
                          "there.", 4),
    "manhole_no_cover": ("The manhole has no cover (code BRONDDEKSEL). Check its points in step 5.", 4),
    "manhole_no_diameter": ("The manhole has no diameter, and VASP will not import the file without it. Type it "
                            "in the column 'Diameter [mm]' at its cover or bottom in step 5, or write it in the "
                            "description ('Ø100 cm').", 4),
    "manhole_no_outlet": ("The manhole has no main line out (code BRONDRORUDLOB), and VASP needs its invert. "
                          "Measure it, make it from the main line in ('Make it from the other one' in step 5), "
                          "correct a code in step 5, or leave the manhole out of VASP.", 4),
    "manhole_no_inlet": ("The manhole has no main line in (code BRONDRORINDLOB), and VASP needs its invert. "
                         "Measure it, make it from the main line out ('Make it from the other one' in step 5), "
                         "correct a code in step 5, or leave the manhole out of VASP.", 4),
    "manhole_auto": ("For information: this main line was made by the plugin from the other one (same invert "
                     "and diameter). Change it in step 5 if you know better.", 4),
    "manhole_unused": ("VASP's manhole has room for one main line in and out and one terrain point at each; "
                       "this point is left out. Correct its code in step 5 if it is something else.", 4),
    "manhole_no_manhole": ("The point lies more than 15 m from a manhole cover or bottom measured with it, so "
                           "it belongs to no manhole. Check its code in step 5.", 4),
    "left_out": ("You left this point out of the VASP file because VASP could not take it. 'Take into VASP "
                 "again' puts it back.", 4),
    "no_diameter": ("The pipe has no diameter, and VASP will not import the file without it. Type the diameter "
                    "in the column 'Diameter [mm]' in step 5 (Fix). A diameter at the start of the description "
                    "(',4' or '0,4' in metres, or '400 mm') or in the attribute Diameter_mm is used by itself.",
                    4),
    "control": ("For information: a surveyed terrain point compared with the terrain model.", None),
    "cs_name": ("The survey file is not in ETRS89 / UTM 32N with DVR90 heights. Export it again in the right "
                "coordinate system.", 0),
    "reader": ("A note from reading the survey file. Check the file and the format in step 1.", 0),
}


def _layer_filter(kind):
    try:
        from qgis.core import Qgis
        return {"line": Qgis.LayerFilter.LineLayer, "raster": Qgis.LayerFilter.RasterLayer,
                "point": Qgis.LayerFilter.PointLayer}[kind]
    except AttributeError:  # older QGIS
        from qgis.core import QgsMapLayerProxyModel
        return {"line": QgsMapLayerProxyModel.LineLayer, "raster": QgsMapLayerProxyModel.RasterLayer,
                "point": QgsMapLayerProxyModel.PointLayer}[kind]


def _spin(lo, hi, value, step=0.1, decimals=2, suffix=" m"):
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setValue(value)
    s.setSuffix(suffix)
    return s


class StreamSurveyDock(QDockWidget):
    runStep = pyqtSignal(str)            # step key
    checkClicked = pyqtSignal(float, float)
    exportCodeLibrary = pyqtSignal()
    makeCodeTable = pyqtSignal()
    saveCheckSettings = pyqtSignal(str)
    exportRequested = pyqtSignal(str)
    unknownCodes = pyqtSignal()
    saveToken = pyqtSignal(str)
    testToken = pyqtSignal()
    nextRequested = pyqtSignal()
    recommendedRequested = pyqtSignal()
    checkFix = pyqtSignal(object)        # the Check to fix
    checkSelected = pyqtSignal(object)   # the Check chosen in the list (map and cross-section follow)
    checkIgnore = pyqtSignal(str, bool)  # key, ignore
    checkExclude = pyqtSignal(object, bool)  # point seqs, leave out of the VASP file (False: take in again)
    structureEdited = pyqtSignal(int, str, str)  # point seq, what (code, z, diameter, description), text
    structureSelected = pyqtSignal(int)          # point seq of the row chosen in step 5
    fillManholeDiameters = pyqtSignal(int)       # [mm] for every manhole without a diameter
    fillPipeDiameters = pyqtSignal(int, str)     # [mm], which pipes ("culverts", "manhole", "all")
    makeMainLines = pyqtSignal()                 # manholes without a main line out (in): make it from the other
    editCenterline = pyqtSignal()
    skipTerrain = pyqtSignal()
    drawSections = pyqtSignal(bool)              # the map tool for drawing cross-sections on / off
    skipProfiles = pyqtSignal()
    showSection = pyqtSignal(str)                # a drawn section clicked in step 3: show it in the profile view

    def __init__(self, parent=None):
        super().__init__(tr("GeoDrafter Stream Survey"), parent)
        self.setObjectName("GeoDrafterStreamSurveyDock")
        self._done = set()
        body = QWidget()
        lay = QVBoxLayout(body)

        out = QHBoxLayout()
        out.addWidget(QLabel(tr("Result file (GeoPackage):")))
        self.gpkg_edit = QLineEdit()
        self.gpkg_edit.setPlaceholderText(tr("the results are saved here (next to the survey file)"))
        self.gpkg_edit.setToolTip(tr(
            "The results – points, centre line, cross-sections, structures and checks – are saved in this "
            "GeoPackage and shown on the map from it. It is not a temporary file: it stays on disk, and is "
            "overwritten each time a step is run. Use one file per survey. The survey file itself is not "
            "changed."))
        out.addWidget(self.gpkg_edit, 1)
        b = QPushButton("…")
        b.setMaximumWidth(28)
        b.clicked.connect(self._browse_gpkg)
        out.addWidget(b)
        lay.addLayout(out)

        split = QSplitter(Qt.Orientation.Vertical)
        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        tl = QHBoxLayout()
        self.steps = QListWidget()
        self.steps.setMaximumWidth(190)
        for i, t in enumerate(STEP_TITLES):
            QListWidgetItem("%d  %s" % (i + 1, tr(t)), self.steps)
        tl.addWidget(self.steps)
        self.pages = QStackedWidget()
        for build in (self._page_import, self._page_centerline, self._page_profiles, self._page_terrain):
            self.pages.addWidget(build())
        self.pages.addWidget(self._page_structures())
        self.pages.addWidget(self._page_check())
        self.pages.addWidget(self._page_export())
        tl.addWidget(self.pages, 1)
        tv.addLayout(tl, 1)
        nav = QHBoxLayout()
        rec = QPushButton(tr("Recommended settings"))
        rec.setToolTip(tr("Puts every setting back to the recommended value for this survey."))
        rec.clicked.connect(self.recommendedRequested.emit)
        nav.addWidget(rec)
        nav.addStretch(1)
        self.next_button = QPushButton(tr("Next ▶"))
        self.next_button.setToolTip(tr("Goes on to the next step. It is greyed out until this step has run (or was skipped)."))
        self.next_button.setDefault(True)
        self.next_button.clicked.connect(self.nextRequested.emit)
        nav.addWidget(self.next_button)
        tv.addLayout(nav)
        self.steps.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.steps.currentRowChanged.connect(self._step_changed)
        self.steps.setCurrentRow(0)
        split.addWidget(top)
        split.addWidget(self._check_panel())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        lay.addWidget(self.message)
        self.setWidget(body)
        self.set_status(set())
        self._defaults = self._settings_snapshot()

    # -- pages ------------------------------------------------------------------------
    def _advanced(self, form):
        """A folded 'Advanced' part at the end of a page; returns its form layout. The settings in it keep
        their recommended values until the user opens it."""
        from qgis.PyQt.QtWidgets import QToolButton
        button = QToolButton()
        button.setText(tr("Advanced"))
        button.setCheckable(True)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setArrowType(Qt.ArrowType.RightArrow)
        button.setAutoRaise(True)
        box = QWidget()
        inner = QFormLayout(box)
        inner.setContentsMargins(12, 0, 0, 0)
        box.setVisible(False)

        def toggle(on):
            box.setVisible(on)
            button.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        button.toggled.connect(toggle)
        form.addRow(button)
        form.addRow(box)
        self._advanced_buttons = getattr(self, "_advanced_buttons", []) + [button]
        return inner

    @staticmethod
    def _wrap(layout):
        """A row layout as one widget, so the whole row can be greyed out."""
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        return w

    @staticmethod
    def _enable_rows(form, widgets, on):
        for w in widgets:
            w.setEnabled(on)
            label = form.labelForField(w)
            if label is not None:
                label.setEnabled(on)

    def _run_button(self, step, text):
        b = QPushButton(tr(text))
        b.setObjectName("run_" + step)
        b.clicked.connect(lambda _c=False, s=step: self.runStep.emit(s))
        return b

    def _page_import(self):
        from qgis.gui import QgsMapLayerComboBox
        from .layer_source import DropLineEdit
        w = QWidget()
        f = QFormLayout(w)
        row = QHBoxLayout()
        self.file_edit = DropLineEdit()
        self.file_edit.setPlaceholderText(tr("Choose or drop a file – or drop a layer from the Layers panel"))
        self.file_edit.setToolTip(tr("The survey as it comes from the instrument: the measured points with "
                                     "their codes (e.g. an Emlid Flow export). It is only read, never changed."))
        self.file_edit.textChanged.connect(self._file_typed)
        row.addWidget(self.file_edit, 1)
        b = QPushButton("…")
        b.setMaximumWidth(28)
        b.clicked.connect(self._browse_file)
        row.addWidget(b)
        f.addRow(tr("Survey file:"), row)
        self.layer_combo = QgsMapLayerComboBox()
        self.layer_combo.setFilters(_layer_filter("point"))
        self.layer_combo.setAllowEmptyLayer(True)
        self.layer_combo.setLayer(None)
        self.layer_combo.setToolTip(tr("A point layer already in the project, e.g. an Emlid export you "
                                       "have opened, a CSV or a GeoPackage layer. It is used instead of the "
                                       "file."))
        self.layer_combo.layerChanged.connect(self._layer_chosen)
        self.file_edit.layerDropped.connect(self._layer_dropped)
        f.addRow(tr("Or a layer in the project:"), self.layer_combo)
        row2 = QHBoxLayout()
        self.table_combo = QComboBox()
        self.table_combo.setToolTip(tr("Translates the survey codes to point types."))
        row2.addWidget(self.table_combo, 1)
        b2 = QPushButton("…")
        b2.setMaximumWidth(28)
        b2.setToolTip(tr("Open a code table file (.yaml)"))
        b2.clicked.connect(self._browse_table)
        row2.addWidget(b2)
        f.addRow(tr("Code table:"), row2)
        self.refresh_tables()
        self.unknown_button = QPushButton(tr("Unknown codes in the file…"))
        self.unknown_button.setEnabled(False)
        self.unknown_button.clicked.connect(self.unknownCodes.emit)
        f.addRow(self.unknown_button)
        adv = self._advanced(f)
        self.reader_combo = QComboBox()
        for key, label in READERS:
            self.reader_combo.addItem(tr(label), key)
        adv.addRow(tr("Format:"), self.reader_combo)
        self.layout_edit = QLineEdit("name x y z code")
        self.layout_edit.setToolTip(tr("Columns of a text file, in order: name, x, y, z, code, description, "
                                       "or - to skip a column."))
        adv.addRow(tr("Text columns:"), self.layout_edit)
        self.code_field_combo = QComboBox()
        self.code_field_combo.addItem(tr("Automatic (the field whose codes are recognised)"), "auto")
        self.code_field_combo.setToolTip(tr("The field that holds the survey codes. Emlid's 'Code' may only "
                                            "hold a number from the code library, while 'Code description' "
                                            "holds the code itself (e.g. 13 / 13PROFILPKT)."))
        adv.addRow(tr("Code field:"), self.code_field_combo)
        make = QPushButton(tr("Make a code table from a code list…"))
        make.setToolTip(tr("Any code list (municipality appendix, surveyor's list, Emlid code library, "
                           "spreadsheet): point types are suggested, you review and save."))
        make.clicked.connect(self.makeCodeTable.emit)
        adv.addRow(make)
        lib = QPushButton(tr("Export code library for Emlid Flow…"))
        lib.clicked.connect(self.exportCodeLibrary.emit)
        adv.addRow(lib)

        def reader_chosen(_i=0):
            self._enable_rows(adv, [self.layout_edit], self.reader_combo.currentData() == "field_text")
        self.reader_combo.currentIndexChanged.connect(reader_chosen)
        reader_chosen()
        f.addRow(self._run_button("import", "Import"))
        self.import_summary = QLabel("")
        self.import_summary.setWordWrap(True)
        f.addRow(self.import_summary)
        return w

    def _page_centerline(self):
        from qgis.gui import QgsMapLayerComboBox
        w = QWidget()
        f = QFormLayout(w)
        self.cl_inspire = QRadioButton(tr("Watercourse from INSPIRE Hydrography (Dataforsyningen, no token)"))
        self.cl_layer = QRadioButton(tr("Own line layer (e.g. regulation line or a line you drew)"))
        self.cl_build = QRadioButton(tr("Build from the survey (lowest bed point of each section; VASP: "
                                        "section mid points and break points)"))
        self.cl_inspire.setChecked(True)
        g = QButtonGroup(w)
        for r in (self.cl_inspire, self.cl_layer, self.cl_build):
            g.addButton(r)
            f.addRow(r)
        self.cl_layer_combo = QgsMapLayerComboBox()
        self.cl_layer_combo.setFilters(_layer_filter("line"))
        f.addRow(tr("Line layer:"), self.cl_layer_combo)
        self.cl_selected_only = QComboBox()
        self.cl_selected_only.addItem(tr("Selected feature (or the first)"), True)
        self.cl_selected_only.addItem(tr("Nearest feature to the survey"), False)
        f.addRow(tr("Feature:"), self.cl_selected_only)
        self.station_value = _spin(-100000, 1000000, 0.0, 1.0, 2)
        f.addRow(tr("Station:"), self.station_value)
        self.station_point = QComboBox()
        self.station_point.setToolTip(tr("The fixed point the station value refers to."))
        self.station_point.addItem(tr("Start of the centre line"), "")
        f.addRow(tr("at point:"), self.station_point)
        self.cl_upstream = QCheckBox(tr("Station grows upstream (turn the line round)"))
        self.cl_upstream.setToolTip(tr("Off: the station grows downstream. On: it grows upstream. Left and right "
                                       "are still looking downstream. Changing it turns the stationing at once."))
        f.addRow(self.cl_upstream)
        adv = self._advanced(f)
        self.cl_max_dist = _spin(0.5, 100, 5.0, 0.5, 1)
        self.cl_max_dist.setToolTip(tr("Bed points further from the line give a warning in the data check."))
        adv.addRow(tr("Warn when bed points are further than:"), self.cl_max_dist)
        self.upstream_combo = QComboBox()
        self.upstream_combo.addItem(tr("From the fall of the bed"), "")
        self.upstream_combo.setToolTip(tr("Flow direction: from the fall of the bed, or the end of the line "
                                          "nearest a point you know is upstream."))
        adv.addRow(tr("Upstream point:"), self.upstream_combo)

        def source_chosen(*_a):
            self._enable_rows(f, [self.cl_layer_combo, self.cl_selected_only], self.cl_layer.isChecked())
        for r in (self.cl_inspire, self.cl_layer, self.cl_build):
            r.toggled.connect(source_chosen)
        source_chosen()
        f.addRow(self._run_button("centerline", "Build stationing"))
        self.cl_edit = QPushButton(tr("Fix the line…"))
        self.cl_edit.setToolTip(tr("Puts the proposed centre line on the map with the vertex tool, so you can "
                                   "move, add or delete vertices before the stationing is used."))
        self.cl_edit.setEnabled(False)
        self.cl_edit.clicked.connect(self.editCenterline.emit)
        f.addRow(self.cl_edit)
        self.cl_summary = QLabel("")
        self.cl_summary.setWordWrap(True)
        f.addRow(self.cl_summary)
        return w

    def _page_profiles(self):
        w = QWidget()
        f = QFormLayout(w)
        self.grouping_combo = QComboBox()
        for key, label in GROUPING:
            self.grouping_combo.addItem(tr(label), key)
        f.addRow(tr("Group points by:"), self.grouping_combo)
        self.water_in_section = QCheckBox(tr("Water level points are part of the section's shape"))
        self.water_in_section.setToolTip(tr("Off: water level points give the section's water level only. On: they "
                                            "are also points of the section line (station/elevation) in the "
                                            "drawing and the exports."))
        self.water_in_section.setChecked(False)
        f.addRow(self.water_in_section)
        adv = self._advanced(f)
        self.max_gap = _spin(1, 500, 15.0, 1.0, 1)
        self.max_gap.setToolTip(tr("Survey order: a new section starts after a jump longer than this."))
        adv.addRow(tr("Max. jump within a section:"), self.max_gap)
        self.min_points = QSpinBox()
        self.min_points.setRange(2, 50)
        self.min_points.setValue(3)
        adv.addRow(tr("Min. points per section:"), self.min_points)
        self.tangent_window = _spin(0, 50, 5.0, 0.5, 1)
        self.tangent_window.setToolTip(tr("The section line is perpendicular to the centre line over ± this "
                                          "distance, so sections in a bend follow the bisector."))
        adv.addRow(tr("Direction over ±:"), self.tangent_window)
        self.draw_snap = _spin(0.1, 20, 2.0, 0.5, 1)
        self.draw_snap.setToolTip(tr("Surveyed points (bed, water level …) this close to a drawn section line "
                                     "go into the section as measured points."))
        adv.addRow(tr("Drawn section takes points within:"), self.draw_snap)
        self.grouping_combo.currentIndexChanged.connect(
            lambda _i: self._enable_rows(adv, [self.max_gap], self.grouping_combo.currentData() in ("auto",
                                                                                                    "order")))
        f.addRow(self._run_button("profiles", "Build cross-sections"))
        skip = QPushButton(tr("Skip – no cross-sections"))
        skip.setToolTip(tr("For a survey without cross-sections (e.g. bed points along a ditch): every point "
                           "stays a single point, the terrain extension is skipped as well, and you go on to "
                           "structures, data check and export. Sections can still be drawn on the map."))
        skip.clicked.connect(self.skipProfiles.emit)
        f.addRow(skip)
        self.draw_button = QPushButton(tr("Draw a cross-section on the map"))
        self.draw_button.setCheckable(True)
        self.draw_button.setToolTip(tr("Click the start and the end of a section line across the stream. The "
                                       "section is read from the terrain model chosen in step 4, with the "
                                       "surveyed bed points on the line. Right-click or Esc cancels a line."))
        self.draw_button.toggled.connect(self.drawSections.emit)
        f.addRow(self.draw_button)
        self.drawn_label = QLabel("")
        self.drawn_label.setWordWrap(True)
        self.drawn_label.setToolTip(tr("Click a section to show it in the profile view."))
        self.drawn_label.linkActivated.connect(self.showSection.emit)
        self.drawn_label.hide()
        f.addRow(self.drawn_label)
        self.pr_summary = QLabel("")
        self.pr_summary.setWordWrap(True)
        f.addRow(self.pr_summary)
        return w

    def _page_terrain(self):
        from qgis.gui import QgsMapLayerComboBox
        w = QWidget()
        f = QFormLayout(w)
        self.src_dhm = QRadioButton(tr("Danmarks Højdemodel (Dataforsyningen, your token)"))
        self.src_layer = QRadioButton(tr("Raster layer in the project"))
        self.src_file = QRadioButton(tr("Local terrain model file (GeoTIFF/VRT)"))
        self.src_layer.setChecked(True)
        g = QButtonGroup(w)
        for r in (self.src_dhm, self.src_layer, self.src_file):
            g.addButton(r)
            f.addRow(r)
        tok = QHBoxLayout()
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText(tr("token from dataforsyningen.dk"))
        tok.addWidget(self.token_edit, 1)
        save = QPushButton(tr("Save"))
        save.setToolTip(tr("Stores the token in the QGIS password manager; it is sent as a header, "
                           "never saved in the project."))
        save.clicked.connect(lambda: self.saveToken.emit(self.token_edit.text()))
        self.token_edit.returnPressed.connect(save.click)
        tok.addWidget(save)
        test = QPushButton(tr("Test"))
        test.setToolTip(tr("Fetches a small piece of the terrain model with the saved token."))
        test.clicked.connect(self.testToken.emit)
        tok.addWidget(test)
        self.token_row = self._wrap(tok)
        f.addRow(tr("Token:"), self.token_row)
        self.token_status = QLabel("")
        self.token_status.setWordWrap(True)
        f.addRow(self.token_status)
        self.raster_combo = QgsMapLayerComboBox()
        self.raster_combo.setFilters(_layer_filter("raster"))
        self.raster_combo.setAllowEmptyLayer(True)
        f.addRow(tr("Raster layer:"), self.raster_combo)
        row = QHBoxLayout()
        self.dem_file_edit = QLineEdit()
        row.addWidget(self.dem_file_edit, 1)
        b = QPushButton("…")
        b.setMaximumWidth(28)
        b.clicked.connect(self._browse_dem)
        row.addWidget(b)
        self.dem_file_row = self._wrap(row)
        f.addRow(tr("File:"), self.dem_file_row)
        self.ext_length = _spin(5, 50, 10.0, 1.0, 1)
        f.addRow(tr("Extension beyond bank top:"), self.ext_length)
        adv = self._advanced(f)
        self.dhm_version = QLineEdit()
        self.dhm_version.setPlaceholderText(tr("e.g. DHM/Terræn 0.4 m, 2023"))
        adv.addRow(tr("Terrain model version:"), self.dhm_version)
        self.ext_step = _spin(0.1, 5, 0.4, 0.1, 1)
        self.ext_step.setToolTip(tr("Distance between the points read from the terrain model. "
                                    "0.4 m matches the grid of DHM/Terræn."))
        adv.addRow(tr("Point spacing in the terrain part:"), self.ext_step)
        self.ext_tol = _spin(0, 0.5, 0.10, 0.01, 2)
        adv.addRow(tr("Join directly up to:"), self.ext_tol)
        self.ext_transition = _spin(0, 20, 3.0, 0.5, 1)
        adv.addRow(tr("Transition zone:"), self.ext_transition)
        self.ext_warn = _spin(0.05, 5, 0.50, 0.05, 2)
        self.ext_warn.setToolTip(tr("A larger difference between the bank top and the terrain model gives a "
                                    "warning. The section is extended all the same."))
        adv.addRow(tr("Warning above:"), self.ext_warn)
        self.ext_error = _spin(0.05, 10, 1.00, 0.05, 2)
        self.ext_error.setToolTip(tr("A larger difference gives an error (check the code, vegetation or a new "
                                     "ditch). The section is extended all the same."))
        adv.addRow(tr("Error above:"), self.ext_error)
        self.ext_thin = _spin(0, 0.5, 0.02, 0.01, 3)
        adv.addRow(tr("Thinning tolerance:"), self.ext_thin)
        self.ext_controls = QComboBox()
        self.ext_controls.addItem(tr("Check against the terrain model"), "check")
        self.ext_controls.addItem(tr("Keep in the section, extend beyond them"), "keep")
        adv.addRow(tr("Terrain points beyond bank top:"), self.ext_controls)

        def source_chosen(*_a):
            self._enable_rows(f, [self.token_row], self.src_dhm.isChecked())
            self.token_status.setEnabled(self.src_dhm.isChecked())
            self._enable_rows(f, [self.raster_combo], self.src_layer.isChecked())
            self._enable_rows(f, [self.dem_file_row], self.src_file.isChecked())
        for r in (self.src_dhm, self.src_layer, self.src_file):
            r.toggled.connect(source_chosen)
        source_chosen()
        f.addRow(self._run_button("terrain", "Extend sections"))
        skip = QPushButton(tr("Skip – no terrain extension"))
        skip.setToolTip(tr("Goes on with the sections as measured, without extending them onto terrain."))
        skip.clicked.connect(self.skipTerrain.emit)
        f.addRow(skip)
        self.tr_summary = QLabel("")
        self.tr_summary.setWordWrap(True)
        f.addRow(self.tr_summary)
        return w

    def _page_structures(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._run_button("structures", "Locate structures and drains"))
        self.st_table = QTableWidget(0, len(STRUCTURE_COLUMNS))
        self.st_table.setHorizontalHeaderLabels([tr(c) for c in STRUCTURE_COLUMNS])
        triggers = QTableWidget.EditTrigger
        self.st_table.setEditTriggers(triggers.DoubleClicked | triggers.EditKeyPressed | triggers.AnyKeyPressed)
        self.st_table.currentCellChanged.connect(self._structure_current)
        self._code_choices = []
        self.st_table.setItemDelegateForColumn(STRUCTURE_COLUMNS.index("Code"), _CodeDelegate(self))
        self.st_table.itemChanged.connect(self._structure_edited)
        v.addWidget(self.st_table, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Manholes without a diameter:")))
        self.manhole_diameter = QSpinBox()
        self.manhole_diameter.setRange(100, 5000)
        self.manhole_diameter.setSingleStep(100)
        self.manhole_diameter.setValue(1000)
        self.manhole_diameter.setSuffix(" mm")
        row.addWidget(self.manhole_diameter)
        fill = QPushButton(tr("Set diameter"))
        fill.setToolTip(tr("Gives every manhole that has no diameter this one (at its cover). Manholes with a "
                           "diameter keep theirs; each can be changed in the table afterwards."))
        fill.clicked.connect(lambda: self.fillManholeDiameters.emit(self.manhole_diameter.value()))
        row.addWidget(fill)
        row.addStretch(1)
        v.addLayout(row)
        row = QHBoxLayout()
        self.pipe_kind = QComboBox()
        for key, label in (("culverts", "Culverts without a diameter:"),
                           ("manhole", "Manhole pipes and drains without a diameter:"),
                           ("all", "All pipes without a diameter:")):
            self.pipe_kind.addItem(tr(label), key)
        row.addWidget(self.pipe_kind)
        self.pipe_diameter = QSpinBox()
        self.pipe_diameter.setRange(20, 5000)
        self.pipe_diameter.setSingleStep(50)
        self.pipe_diameter.setValue(500)
        self.pipe_diameter.setSuffix(" mm")
        row.addWidget(self.pipe_diameter)
        fill = QPushButton(tr("Set diameter"))
        fill.setToolTip(tr("Gives every chosen pipe that has no diameter this one. Pipes with a diameter keep "
                           "theirs; each can be changed in the table afterwards."))
        fill.clicked.connect(lambda: self.fillPipeDiameters.emit(self.pipe_diameter.value(),
                                                                 self.pipe_kind.currentData()))
        row.addWidget(fill)
        row.addStretch(1)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Manholes without a main line out or in:")))
        make = QPushButton(tr("Make it from the other one"))
        make.setToolTip(tr("Every manhole without a main line out gets one with the invert and diameter of its "
                           "main line in (and the other way round). The new point is marked as made "
                           "('-auto', 'Autogenereret' in its description and in VASP's note); it can be "
                           "changed in the table."))
        make.clicked.connect(self.makeMainLines.emit)
        row.addWidget(make)
        row.addStretch(1)
        v.addLayout(row)
        note = QLabel(tr("Bed and water level are interpolated between the neighbouring sections. The map "
                         "follows the chosen row. Code, elevation, diameter and description can be typed "
                         "(double-click); pipes need a diameter for VASP."))
        note.setWordWrap(True)
        v.addWidget(note)
        return w

    def set_code_choices(self, choices):
        """The codes offered in step 5: [(code, VASP tag, point type, description)] (SurveyState)."""
        from .codemap_dialog import TYPE_LABELS
        self._code_choices = [
            (code, "%s – %s" % (
                code, tr(TAG_LABELS[tag]) if tag in TAG_LABELS else desc or tr(TYPE_LABELS.get(typ, typ))))
            for code, tag, typ, desc in choices]

    def set_structures(self, results, excluded=()):
        from ..core.vex import _diameter_cm, manhole_diameter_cm, manhole_tag, needs_diameter, vasp_roles
        from .codemap_dialog import TYPE_LABELS
        roles = vasp_roles([s.located for s in results if s.point.seq not in excluded])
        roles.update((seq, "excluded") for seq in excluded)
        row, col = self.st_table.currentRow(), self.st_table.currentColumn()
        self.st_table.blockSignals(True)
        self.st_table.setRowCount(len(results))
        self._structures = results

        def fmt(v, n=2):
            return "" if v is None else ("%." + str(n) + "f") % v
        for r, s in enumerate(results):
            p = s.point
            need = needs_diameter(p)
            own = manhole_tag(p) in (400, 401)          # the manhole's own diameter
            pipe = need or own or p.point_type in ("pipe_invert", "pipe_top", "drain_outlet")
            d = manhole_diameter_cm(p) if own else _diameter_cm(p)
            vals = (p.name, p.code, tr(TYPE_LABELS.get(p.point_type, p.point_type)),
                    vasp_role_label(roles.get(p.seq, "")), fmt(s.located.station, 1), fmt(s.located.offset),
                    fmt(p.z, 3), "" if d is None else "%g" % (d * 10), p.description, fmt(s.bed_z, 3),
                    fmt(s.water_z, 3), fmt(s.above_bed), fmt(s.below_water))
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c not in STRUCTURE_EDITS or (c == DIAMETER_COLUMN and not pipe):
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                elif d is None and need:      # VASP will not import the file without it
                    it.setBackground(QBrush(QColor("#f5c6c0")))
                    it.setToolTip(tr("VASP needs the diameter of this pipe."))
                if c == VASP_COLUMN and roles.get(p.seq, "") in ("", "unused", "no_manhole", "excluded", "again"):
                    it.setForeground(QBrush(QColor("#8a939b")))     # not in the VASP file
                self.st_table.setItem(r, c, it)
        if 0 <= row < len(results):           # the same row stays chosen after an edit
            self.st_table.setCurrentCell(row, max(col, 0))
        self.st_table.blockSignals(False)

    def _structure_current(self, row, _col, prev_row, _prev_col):
        structures = getattr(self, "_structures", [])
        if row != prev_row and 0 <= row < len(structures):
            self.structureSelected.emit(structures[row].point.seq)

    def _structure_edited(self, item):
        what = STRUCTURE_EDITS.get(item.column())
        if what is not None:
            s = getattr(self, "_structures", [])[item.row()]
            self.structureEdited.emit(s.point.seq, what, item.text())

    def select_structure(self, x, y):
        """Select the structure at (x, y) in step 5 and start typing its diameter."""
        for r, s in enumerate(getattr(self, "_structures", [])):
            if abs(s.point.x - x) < 1e-6 and abs(s.point.y - y) < 1e-6:
                self.st_table.setCurrentCell(r, DIAMETER_COLUMN)
                self.st_table.editItem(self.st_table.item(r, DIAMETER_COLUMN))
                return

    def _page_check(self):
        w = QWidget()
        f = QFormLayout(w)
        row = QHBoxLayout()
        self.chk_combo = QComboBox()
        self.chk_combo.setToolTip(tr("Limits saved per municipality."))
        row.addWidget(self.chk_combo, 1)
        f.addRow(tr("Limits:"), row)
        self.chk_fix = QCheckBox(tr("GNSS points must be FIX"))
        self.chk_fix.setChecked(True)
        f.addRow(self.chk_fix)
        self.chk_ws = QCheckBox(tr("Every section needs a water level"))
        self.chk_ws.setChecked(True)
        f.addRow(self.chk_ws)
        self.chk_banks = QCheckBox(tr("Every section needs a bank top on both sides"))
        self.chk_banks.setChecked(True)
        f.addRow(self.chk_banks)
        adv = self._advanced(f)
        self.chk_spacing = _spin(10, 1000, 120.0, 10, 0)
        adv.addRow(tr("Max. distance between sections:"), self.chk_spacing)
        self.chk_along = _spin(0.05, 20, 1.0, 0.1, 2)
        adv.addRow(tr("Max. distance from the section line:"), self.chk_along)
        self.chk_rms = _spin(0.001, 0.5, 0.03, 0.005, 3)
        adv.addRow(tr("Max. elevation RMS:"), self.chk_rms)
        self.chk_dhm = _spin(0.01, 5, 0.50, 0.01, 2)
        adv.addRow(tr("Max. terrain model jump at bank top:"), self.chk_dhm)
        self.chk_bed_ws = _spin(0, 1, 0.0, 0.01, 2)
        adv.addRow(tr("Bed may lie above water level by:"), self.chk_bed_ws)
        save = QHBoxLayout()
        self.chk_name = QLineEdit()
        self.chk_name.setPlaceholderText(tr("e.g. Aabenraa Kommune"))
        save.addWidget(self.chk_name, 1)
        b = QPushButton(tr("Save limits"))
        b.clicked.connect(lambda: self.saveCheckSettings.emit(self.chk_name.text()))
        save.addWidget(b)
        f.addRow(tr("Save as:"), save)
        f.addRow(self._run_button("check", "Run data check"))
        self.chk_summary = QLabel("")
        self.chk_summary.setWordWrap(True)
        f.addRow(self.chk_summary)
        self.chk_combo.currentIndexChanged.connect(self._check_settings_chosen)
        self._check_choices = []
        return w

    def set_check_choices(self, choices, select=None):
        """choices: [(name, CheckSettings)]"""
        self._check_choices = list(choices)
        self.chk_combo.blockSignals(True)
        self.chk_combo.clear()
        for name, _s in self._check_choices:
            self.chk_combo.addItem(name)
        self.chk_combo.blockSignals(False)
        names = [n for n, _s in self._check_choices]
        idx = names.index(select) if select in names else 0
        self.chk_combo.setCurrentIndex(idx)
        self._check_settings_chosen(idx)

    def _check_settings_chosen(self, i):
        if not (0 <= i < len(self._check_choices)):
            return
        s = self._check_choices[i][1]
        self.chk_spacing.setValue(s.max_spacing)
        self.chk_along.setValue(s.max_along)
        self.chk_rms.setValue(s.max_rms_z)
        self.chk_dhm.setValue(s.max_dhm_jump)
        self.chk_bed_ws.setValue(s.bed_above_water_tol)
        self.chk_fix.setChecked(s.require_fix)
        self.chk_ws.setChecked(s.require_water_level)
        self.chk_banks.setChecked(s.require_bank_tops)

    def check_settings(self, name=None):
        from ..core.checks import CheckSettings
        return CheckSettings(
            name=name or self.chk_combo.currentText() or "GeoDrafter standard",
            max_spacing=self.chk_spacing.value(), max_along=self.chk_along.value(),
            max_rms_z=self.chk_rms.value(), require_fix=self.chk_fix.isChecked(),
            bed_above_water_tol=self.chk_bed_ws.value(), max_dhm_jump=self.chk_dhm.value(),
            require_water_level=self.chk_ws.isChecked(), require_bank_tops=self.chk_banks.isChecked())

    def _page_export(self):
        w = QWidget()
        f = QFormLayout(w)
        lab = QLabel(tr("The long profile is shown in the cross-section panel (tab Long profile)."))
        lab.setWordWrap(True)
        f.addRow(lab)
        self.river_edit = QLineEdit()
        self.river_edit.setPlaceholderText(tr("stream name (for VASP, HEC-RAS and MIKE)"))
        f.addRow(tr("Stream:"), self.river_edit)
        box = QGroupBox(tr("In the VASP file"))
        bl = QVBoxLayout(box)
        self.vex_parts = {}
        for key, label in VEX_PARTS:
            cb = QCheckBox(tr(label))
            cb.setChecked(True)
            bl.addWidget(cb)
            self.vex_parts[key] = cb
        f.addRow(box)
        for kind, label in EXPORTS:
            b = QPushButton(tr(label))
            b.setObjectName("export_" + kind)
            b.clicked.connect(lambda _c=False, k=kind: self.exportRequested.emit(k))
            f.addRow(b)
        self.export_summary = QLabel("")
        self.export_summary.setWordWrap(True)
        f.addRow(self.export_summary)
        return w

    def _page_later(self):
        w = QWidget()
        v = QVBoxLayout(w)
        lab = QLabel(tr("Comes in a later version."))
        lab.setWordWrap(True)
        v.addWidget(lab)
        v.addStretch(1)
        return w

    # -- token -------------------------------------------------------------------------
    def set_token_state(self, saved, text=None, ok=None):
        """The token itself is never shown again; the field says that one is saved."""
        self.token_edit.clear()
        self.token_edit.setPlaceholderText(tr("●●●●●●●● saved – type a new token to replace it") if saved
                                           else tr("token from dataforsyningen.dk"))
        if text is None:
            text = tr("✔ Token saved in the QGIS password manager.") if saved else tr("No token saved yet.")
        if ok is None:
            ok = True if saved else None
        self.token_status.setStyleSheet("color: %s" % {True: "#2e8b3e", False: "#c0392b"}.get(ok, "#1f2933"))
        self.token_status.setText(text)

    # -- recommended settings and the Next button -------------------------------------
    def _settings_widgets(self):
        """The settings that 'Recommended settings' puts back (not files, layers, code tables or points)."""
        skip = {self.table_combo, self.code_field_combo, self.station_point, self.upstream_combo, self.chk_combo}
        out = []
        for i in range(self.pages.count()):
            for cls in (QDoubleSpinBox, QSpinBox, QCheckBox, QRadioButton, QComboBox):
                out += [w for w in self.pages.widget(i).findChildren(cls) if w not in skip
                        and type(w) is cls]
        return out

    def _settings_snapshot(self):
        snap = []
        for w in self._settings_widgets():
            if isinstance(w, (QDoubleSpinBox, QSpinBox)):
                snap.append((w, w.value()))
            elif isinstance(w, (QCheckBox, QRadioButton)):
                snap.append((w, w.isChecked()))
            else:
                snap.append((w, w.currentIndex()))
        return snap

    def reset_settings(self):
        for w, v in self._defaults:
            if isinstance(w, (QDoubleSpinBox, QSpinBox)):
                w.setValue(v)
            elif isinstance(w, (QCheckBox, QRadioButton)):
                if v or isinstance(w, QCheckBox):
                    w.setChecked(v)
            else:
                w.setCurrentIndex(v)
        if self.chk_combo.count():
            self.chk_combo.setCurrentIndex(0)
            self._check_settings_chosen(0)

    def _step_changed(self, _row=0):
        """Next is greyed out until the step on the page has run (or was skipped); hidden on the last page."""
        from ..gui.project import STEPS
        row = self.steps.currentRow()
        self.next_button.setVisible(0 <= row < self.steps.count() - 1)
        self.next_button.setEnabled(0 <= row < len(STEPS) and STEPS[row] in self._done)

    # -- data check review ------------------------------------------------------------
    def _check_panel(self):
        chk = QGroupBox(tr("Data check"))
        v = QVBoxLayout(chk)
        head = QHBoxLayout()
        self.check_counts = QLabel("")
        head.addWidget(self.check_counts, 1)
        self.show_ignored = QCheckBox(tr("Show ignored"))
        self.show_ignored.toggled.connect(lambda _on: self.set_checks(self._all_checks, self._ignored))
        head.addWidget(self.show_ignored)
        v.addLayout(head)
        self.check_list = QListWidget()
        self.check_list.currentRowChanged.connect(self._check_selected)
        self.check_list.itemDoubleClicked.connect(lambda _it: self._check_action("fix"))
        v.addWidget(self.check_list, 1)
        self.check_hint = QLabel("")
        self.check_hint.setWordWrap(True)
        self.check_hint.setStyleSheet("color: #3d4852")
        v.addWidget(self.check_hint)
        row = QHBoxLayout()
        self.rev_prev = QPushButton("◀")
        self.rev_prev.setToolTip(tr("Previous finding"))
        self.rev_prev.setMaximumWidth(32)
        self.rev_prev.clicked.connect(lambda: self._check_move(-1))
        self.rev_next = QPushButton("▶")
        self.rev_next.setToolTip(tr("Next finding"))
        self.rev_next.setMaximumWidth(32)
        self.rev_next.clicked.connect(lambda: self._check_move(1))
        self.rev_fix = QPushButton(tr("Fix…"))
        self.rev_fix.setToolTip(tr("Goes to the place and opens the section in the profile view (or the step "
                                   "that can fix it)."))
        self.rev_fix.clicked.connect(lambda: self._check_action("fix"))
        self.rev_ignore = QPushButton(tr("Ignore"))
        self.rev_ignore.setToolTip(tr("Accept the finding: it is hidden from the list and the map and stays "
                                      "ignored when the steps run again."))
        self.rev_ignore.clicked.connect(lambda: self._check_action("ignore"))
        for b in (self.rev_prev, self.rev_next):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(self.rev_fix)
        row.addWidget(self.rev_ignore)
        v.addLayout(row)
        self._all_checks, self._ignored, self._shown = [], set(), []
        self._check_selected(-1)
        return chk

    def set_checks(self, checks, ignored=None):
        """All findings; the ignored ones (keys) are hidden unless 'Show ignored' is ticked."""
        self._all_checks = list(checks)
        self._ignored = set(ignored or ())
        key = self._current_check().key if self._current_check() is not None else None
        active = [c for c in self._all_checks if c.key not in self._ignored]
        hidden = [c for c in self._all_checks if c.key in self._ignored]
        self._shown = active + (hidden if self.show_ignored.isChecked() else [])
        n = {s: sum(1 for c in active if c.severity == s) for s in ("error", "warning", "info")}
        blocking = sum(1 for c in active if c.blocks_vasp)
        self.check_counts.setText(tr("%d errors, %d warnings, %d notes") % (n["error"], n["warning"], n["info"])
                                  + (tr(" – %d stop the VASP import") % blocking if blocking else "")
                                  + (tr(" – %d ignored") % len(hidden) if hidden else ""))
        self.check_list.blockSignals(True)
        self.check_list.clear()
        colors = {"error": "#c0392b", "warning": "#b9770e", "info": "#5d6d7e"}
        for c in self._shown:
            off = c.key in self._ignored
            it = QListWidgetItem("%s  %s%s" % ({"error": "✖", "warning": "!", "info": "·"}.get(c.severity, ""),
                                               c.message, tr("  (ignored)") if off else ""))
            it.setForeground(QBrush(QColor("#a0a8b0" if off else colors.get(c.severity, "#1f2933"))))
            self.check_list.addItem(it)
        if not self._shown:
            self.check_list.addItem(tr("No remarks."))
        keys = [c.key for c in self._shown]
        self.check_list.setCurrentRow(keys.index(key) if key in keys else -1)
        self.check_list.blockSignals(False)
        self._check_selected(self.check_list.currentRow(), zoom=False)

    def _current_check(self):
        i = self.check_list.currentRow() if hasattr(self, "check_list") else -1
        shown = getattr(self, "_shown", [])
        return shown[i] if 0 <= i < len(shown) else None

    def _check_selected(self, _row, zoom=True):
        c = self._current_check()
        for b in (self.rev_fix, self.rev_ignore):
            b.setEnabled(c is not None)
        self.rev_prev.setEnabled(bool(self._shown))
        self.rev_next.setEnabled(bool(self._shown))
        if c is None:
            self.check_hint.setText(tr("Choose a finding to see how to fix it; ◀ ▶ go through them."))
            return
        off = c.key in self._ignored
        if c.kind == "left_out":
            self.rev_ignore.setText(tr("Take into VASP again"))
        elif c.blocks_vasp and c.seqs:
            self.rev_ignore.setText(tr("Leave out of VASP"))
        else:
            self.rev_ignore.setText(tr("Include again") if off else tr("Ignore"))
        hint = CHECK_HINTS.get(c.kind, CHECK_HINTS.get(c.kind.split("_")[0], ("", None)))[0]
        self.check_hint.setText(tr(hint) if hint else "")
        if zoom:
            self.checkSelected.emit(c)

    def _check_move(self, step):
        n = len(self._shown)
        if not n:
            return
        i = self.check_list.currentRow()
        self.check_list.setCurrentRow((i + step) % n if i >= 0 else (0 if step > 0 else n - 1))

    def _check_action(self, what):
        c = self._current_check()
        if c is None:
            return
        if what == "fix":
            self.checkFix.emit(c)
        else:
            row = self.check_list.currentRow()
            if c.kind == "left_out" or (c.blocks_vasp and c.seqs):   # VASP cannot take it: leave the points out
                self.checkExclude.emit(list(c.seqs), c.kind != "left_out")
            else:
                self.checkIgnore.emit(c.key, c.key not in self._ignored)
            if self._shown:      # on to the next finding
                self.check_list.setCurrentRow(min(row, len(self._shown) - 1))

    def vex_choice(self):
        """(cross-sections wanted, a test kind -> bool for the other objects) chosen for the VASP file."""
        on = {k for k, cb in self.vex_parts.items() if cb.isChecked()}

        def wanted(kind):
            return "%d/%d" % kind in on or ("%d" % kind[0] in on and kind[0] == 2)
        return "sections" in on, wanted

    # -- helpers ----------------------------------------------------------------------
    def code_field(self):
        return self.code_field_combo.currentData() or "auto"

    def set_code_fields(self, fields, select=None):
        """Fill the code-field choice after an import: Automatic + [(key, label)]."""
        cur = select if select is not None else self.code_field()
        self.code_field_combo.blockSignals(True)
        self.code_field_combo.clear()
        self.code_field_combo.addItem(tr("Automatic (the field whose codes are recognised)"), "auto")
        for key, label in fields:
            self.code_field_combo.addItem(label, key)
        i = self.code_field_combo.findData(cur)
        self.code_field_combo.setCurrentIndex(i if i >= 0 else 0)
        self.code_field_combo.blockSignals(False)

    def survey_layer(self):
        """The chosen project point layer, or None (then the file is used)."""
        return self.layer_combo.currentLayer() if hasattr(self, "layer_combo") else None

    def _file_typed(self, text):
        if text.strip() and self.survey_layer() is not None:
            self.layer_combo.setLayer(None)
            self.file_edit.setPlaceholderText(
                tr("Choose or drop a file – or drop a layer from the Layers panel"))

    def _layer_dropped(self, layer_id):
        from qgis.core import QgsProject
        from .layer_source import is_point_layer
        layer = QgsProject.instance().mapLayer(layer_id)
        if is_point_layer(layer):
            self.layer_combo.setLayer(layer)

    def _layer_chosen(self, layer):
        if layer is None:
            return
        from .layer_source import layer_file
        path = layer_file(layer)
        self.file_edit.setText("")
        self.file_edit.setPlaceholderText(tr("Layer: %s") % layer.name())
        if not self.gpkg_edit.text():
            base = os.path.splitext(path)[0] if path else os.path.join(os.path.expanduser("~"), layer.name())
            self.gpkg_edit.setText(base + "_stream_survey.gpkg")

    def _browse_file(self):
        start = os.path.dirname(self.file_edit.text())
        filt = tr("Survey files (*.csv *.txt *.shp *.zip *.dxf);;All files (*)")
        path, _f = QFileDialog.getOpenFileName(self, tr("Survey file"), start, filt)
        if path:
            self.layer_combo.setLayer(None)
            self.file_edit.setText(path)
            if not self.gpkg_edit.text():
                self.gpkg_edit.setText(os.path.splitext(path)[0] + "_stream_survey.gpkg")

    def _browse_table(self):
        path, _f = QFileDialog.getOpenFileName(self, tr("Code table"), "", tr("Code tables (*.yaml *.yml)"))
        if path:
            self.refresh_tables(select=path, extra=path)

    def refresh_tables(self, select=None, extra=None):
        """Code tables to choose from: the standard ones, the user's saved ones, and a chosen file."""
        from ..core import codes
        from .codemap_dialog import saved_tables
        cur = select or self.table_path()
        self.table_combo.clear()
        self.table_combo.addItem(tr("GeoDrafter standard"), codes.STANDARD_TABLE)
        self.table_combo.addItem(tr("GeoDrafter standard (English)"), codes.STANDARD_TABLE_EN)
        self.table_combo.addItem(tr("VASP codes (VASPGPS)"), codes.VASP_TABLE)
        paths = [codes.STANDARD_TABLE, codes.STANDARD_TABLE_EN, codes.VASP_TABLE]
        for name, path in saved_tables():
            self.table_combo.addItem(name, path)
            paths.append(path)
        for p in (extra, cur):
            if p and p not in paths:
                self.table_combo.addItem(os.path.basename(p), p)
                paths.append(p)
        if cur in paths:
            self.table_combo.setCurrentIndex(paths.index(cur))

    def table_path(self):
        return self.table_combo.currentData() if hasattr(self, "table_combo") else None

    def _browse_dem(self):
        path, _f = QFileDialog.getOpenFileName(self, tr("Terrain model"), "",
                                               tr("Rasters (*.tif *.tiff *.vrt *.asc);;All files (*)"))
        if path:
            self.dem_file_edit.setText(path)
            self.src_file.setChecked(True)

    def _browse_gpkg(self):
        path, _f = QFileDialog.getSaveFileName(self, tr("Survey GeoPackage"), self.gpkg_edit.text(),
                                               "GeoPackage (*.gpkg)")
        if path:
            self.gpkg_edit.setText(path if path.lower().endswith(".gpkg") else path + ".gpkg")

    def text_layout(self):
        keys = []
        for k in self.layout_edit.text().replace(",", " ").split():
            keys.append(None if k in ("-", "_", "skip") else k.strip().lower())
        return keys

    def set_drawn(self, sections):
        """The sections drawn on the map, [(id, station)], as links under the draw button."""
        if not sections:
            self.drawn_label.hide()
            return
        links = ", ".join("<a href=\"%s\">%s</a> (st. %.0f)" % (pid, pid, st) for pid, st in sections)
        self.drawn_label.setText("<b>%s</b> %s" % (tr("Drawn sections:"), links))
        self.drawn_label.show()

    def set_status(self, done, failed=(), skipped=()):
        from ..gui.project import STEPS
        self._done = set(done)
        for i, key in enumerate(STEPS):
            item = self.steps.item(i)
            item.setText("%d  %s%s" % (i + 1, tr(STEP_TITLES[i]), tr(" – skipped") if key in skipped else ""))
            if key in failed:
                item.setForeground(QBrush(QColor("#c0392b")))
            elif key in done:
                item.setForeground(QBrush(QColor("#2e8b3e")))
            else:
                item.setForeground(QBrush(QColor("#6b7785" if i >= 6 else "#1f2933")))
        self.cl_edit.setEnabled("centerline" in done)
        self._step_changed()

    def set_point_names(self, names):
        for combo, first in ((self.station_point, tr("Start of the centre line")),
                             (self.upstream_combo, tr("From the fall of the bed"))):
            combo.clear()
            combo.addItem(first, "")
            for n in names:
                combo.addItem(n, n)
