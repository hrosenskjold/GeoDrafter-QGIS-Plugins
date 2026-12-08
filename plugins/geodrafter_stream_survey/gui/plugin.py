# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""GeoDrafter Stream Survey – plugin wiring: toolbar button, menu, dock panel and the steps."""

import os

from qgis.PyQt.QtCore import QCoreApplication, Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QFileDialog
from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsMessageLog, QgsPointXY,
    QgsProject, QgsRectangle)

try:  # Qt6 / QGIS 4
    from qgis.PyQt.QtGui import QAction
except ImportError:  # Qt5 / QGIS 3.40
    from qgis.PyQt.QtWidgets import QAction

from ..geodrafter_common import show_about
# no "Share as web map" until GeoDrafter Publish is online
from ..geodrafter_common.links import PUBLISH_AVAILABLE  # noqa: F401
from ..geodrafter_common.toolbar import MENU_NAME, add_to_toolbar, remove_actions
from . import i18n
from ..core.drawn import is_drawn
from .i18n import tr

PLUGIN_NAME = "GeoDrafter Stream Survey"
CRS = "EPSG:25832"


def line_coords(layer, prefer_selected=True, near=None):
    """Vertices (EPSG:25832) of one line feature: the selected one, else the one nearest ``near``."""
    feats = list(layer.selectedFeatures()) if prefer_selected else []
    if not feats:
        feats = list(layer.getFeatures())
    if not feats:
        raise ValueError("The line layer has no features.")
    xf = None
    target = QgsCoordinateReferenceSystem(CRS)
    if layer.crs() != target:
        xf = QgsCoordinateTransform(layer.crs(), target, QgsProject.instance().transformContext())

    def geom(f):
        g = QgsGeometry(f.geometry())
        if xf is not None:
            g.transform(xf)
        return g
    geoms = [geom(f) for f in feats]
    if near is not None and len(geoms) > 1:
        pt = QgsGeometry.fromPointXY(QgsPointXY(*near))
        geoms.sort(key=lambda g: g.distance(pt))
    g = geoms[0]
    if g.isMultipart():
        parts = g.asMultiPolyline()
        if near is not None:
            pt = QgsGeometry.fromPointXY(QgsPointXY(*near))
            parts.sort(key=lambda pl: QgsGeometry.fromPolylineXY(pl).distance(pt))
        line = parts[0]
    else:
        line = g.asPolyline()
    if g.type() != Qgis.GeometryType.Line or len(line) < 2:
        raise ValueError("The feature is not a line.")
    return [(p.x(), p.y()) for p in line]


class GeoDrafterStreamSurveyPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.actions = []
        self.action = None
        self.dock = None
        self.state = None
        self.layers = {}
        self.view = None
        self.pick_tool = None
        self.draw_tool = None
        self.popup_codes = True      # open the code pairing by itself when an import has unknown codes
        self._last_import = None
        i18n.install(self.plugin_dir)

    # -- QGIS plugin API ------------------------------------------------------------------
    def initGui(self):  # noqa: N802
        icon = QIcon(os.path.join(self.plugin_dir, "icon.svg"))
        self.action = QAction(icon, tr("Stream Survey"), self.iface.mainWindow())
        self.action.setObjectName("GeoDrafterStreamSurveyAction")
        self.action.setCheckable(True)
        self.action.setToolTip(tr("GeoDrafter Stream Survey – cross-sections from a field survey, "
                                  "extended onto terrain with a terrain model."))
        self.action.triggered.connect(self.toggle)
        about = QAction(tr("About GeoDrafter Stream Survey"), self.iface.mainWindow())
        about.triggered.connect(lambda: show_about(self.iface.mainWindow(), self.plugin_dir))
        add_to_toolbar(self.iface, self.action)
        for action in (self.action, about):
            self.iface.addPluginToMenu(MENU_NAME, action)
            self.actions.append(action)

    def unload(self):
        remove_actions(self.iface, self.actions)
        self.actions = []
        if self.pick_tool is not None:
            canvas = self.iface.mapCanvas()
            if canvas.mapTool() is self.pick_tool:
                canvas.unsetMapTool(self.pick_tool)
            self.pick_tool = None
        if self.draw_tool is not None:
            canvas = self.iface.mapCanvas()
            if canvas.mapTool() is self.draw_tool:
                canvas.unsetMapTool(self.draw_tool)
            self.draw_tool.cancel()
            canvas.scene().removeItem(self.draw_tool.band)
            self.draw_tool = None
        for attr in ("view", "dock"):
            w = getattr(self, attr)
            if w is not None:
                self.iface.removeDockWidget(w)
                w.deleteLater()
                setattr(self, attr, None)
        i18n.remove()

    # -- dock -----------------------------------------------------------------------------
    def _ensure(self):
        if self.dock is not None:
            return
        from .dock import StreamSurveyDock
        from .project import SurveyState
        from . import terrain_source as ts

        self.state = SurveyState()
        self.dock = StreamSurveyDock(self.iface.mainWindow())
        self.dock.runStep.connect(self.run_step)
        self.dock.checkClicked.connect(self.zoom_to)
        self.dock.checkSelected.connect(self.follow_check)
        self.dock.exportCodeLibrary.connect(self.export_code_library)
        self.dock.makeCodeTable.connect(self.make_code_table)
        self.dock.unknownCodes.connect(self.unknown_codes)
        self.dock.saveCheckSettings.connect(self.save_check_settings)
        self.dock.exportRequested.connect(self.export_dialog)
        self.load_check_choices()
        self.dock.saveToken.connect(self.save_token)
        self.dock.testToken.connect(self.test_token)
        self.dock.nextRequested.connect(self.next_step)
        self.dock.recommendedRequested.connect(self.recommended_settings)
        self.dock.checkFix.connect(self.fix_check)
        self.dock.checkIgnore.connect(self.ignore_check)
        self.dock.checkExclude.connect(self.exclude_points)
        self.dock.structureEdited.connect(self.edit_structure)
        self.dock.structureSelected.connect(self.show_structure)
        self.dock.fillManholeDiameters.connect(self.fill_manhole_diameters)
        self.dock.fillPipeDiameters.connect(self.fill_pipe_diameters)
        self.dock.makeMainLines.connect(self.make_main_lines)
        self.dock.editCenterline.connect(self.edit_centerline)
        self.dock.skipTerrain.connect(self.skip_terrain)
        self.dock.skipProfiles.connect(self.skip_profiles)
        self.dock.showSection.connect(self.show_view)
        self.dock.drawSections.connect(self.toggle_draw)
        self.dock.cl_upstream.toggled.connect(self.reverse_stationing)
        self.dock.visibilityChanged.connect(lambda v: self.action.setChecked(v))
        self.dock.set_token_state(bool(ts.stored_authcfg()))
        self.apply_recommended()
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

    def toggle(self, checked=True):
        self._ensure()
        self.dock.setVisible(bool(checked) or not self.dock.isVisible())
        if self.dock.isVisible():
            self.dock.raise_()

    def info(self, text, level=None):
        self.dock.message.setText(text)
        bar = self.iface.messageBar()
        if bar is not None and level is not None:
            bar.pushMessage(PLUGIN_NAME, text, level, 6)

    # -- steps ------------------------------------------------------------------------------
    def run_step(self, step):
        try:
            getattr(self, "step_" + step)()
            failed = ()
        except Exception as e:  # shown to the user, the panel stays usable
            self.info(tr("Step failed: %s") % e, Qgis.MessageLevel.Warning)
            failed = (step,)
        self.dock.set_status(self.state.done, failed, self.state.skipped_steps())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if step in self.state.done:
            self.write_and_show()
            if step in ("profiles", "terrain") and self.state.long_rows():
                self.show_view()
        return not failed

    def next_step(self):
        """Go on to the next step once the shown one has run (or was skipped)."""
        from .project import STEPS
        i = self.dock.steps.currentRow()
        if not 0 <= i < len(STEPS) - 1:
            return
        if STEPS[i] not in self.state.done:
            self.info(tr("Run this step first."))
            return
        if STEPS[i] == "profiles" and not self.state.profiles:
            # no cross-sections: nothing to extend onto terrain, so step 4 is skipped
            if "terrain" not in self.state.done:
                self.state.skip_terrain()
                self.dock.tr_summary.setText(tr("Terrain extension skipped – there are no cross-sections."))
                self.dock.set_status(self.state.done, (), self.state.skipped_steps())
            self.dock.steps.setCurrentRow(STEPS.index("structures"))
            self.info(tr("No cross-sections – the terrain extension is skipped. Locate structures and drains."))
            return
        self.dock.steps.setCurrentRow(i + 1)
        new = [c for c in self.state.checks if c.severity == "error" and c.key not in self.state.ignored]
        if new:
            self.info(tr("%d errors in the data check – go through them below (Fix or Ignore), or go on.")
                      % len(new))

    def skip_terrain(self):
        try:
            self.state.skip_terrain()
        except Exception as e:  # noqa: BLE001 – shown to the user
            self.info(tr("Step failed: %s") % e, Qgis.MessageLevel.Warning)
            return
        self.dock.tr_summary.setText(tr("Terrain extension skipped – the sections are used as measured."))
        self.info(self.dock.tr_summary.text())
        self.dock.set_status(self.state.done, (), self.state.skipped_steps())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        self.write_and_show()
        if self.view is not None and self.state.long_rows():
            self.show_view()
        self.dock.steps.setCurrentRow(4)

    def skip_profiles(self):
        """Step 3 skipped: no cross-sections from the survey; step 4 is skipped with it."""
        if "centerline" not in self.state.done:
            self.info(tr("Build the centre line and stationing first (step 2)."))
            return
        try:
            self.state.skip_profiles(self.dock.tangent_window.value())
        except Exception as e:  # noqa: BLE001 – shown to the user
            self.info(tr("Step failed: %s") % e, Qgis.MessageLevel.Warning)
            return
        n = len(self.state.profiles)
        self.dock.pr_summary.setText(
            tr("Cross-sections skipped – %d bed points and %d water level points give the long profile.")
            % (len(self.state.single_beds()), len(self.state.single_water()))
            + (" " + tr("%d drawn sections.") % n if n else ""))
        self.dock.tr_summary.setText(tr("Terrain extension skipped – there are no cross-sections."))
        self.info(self.dock.pr_summary.text())
        self.dock.set_status(self.state.done, (), self.state.skipped_steps())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        self.write_and_show()
        if self.state.long_rows():
            self.show_view()
        self.dock.steps.setCurrentRow(4)

    def apply_recommended(self):
        """Settings that depend on the survey and the machine: the terrain model from Dataforsyningen when
        a token is saved; for a VASPGPS survey the stream line it carries."""
        from . import terrain_source as ts
        d = self.dock
        if ts.stored_authcfg():
            d.src_dhm.setChecked(True)
        s = self.state.survey
        if s is not None and sum(1 for p in s.points if p.section_role == "centerline") >= 2:
            d.cl_build.setChecked(True)

    def recommended_settings(self):
        self.dock.reset_settings()
        self.apply_recommended()
        self.info(tr("All settings are back to the recommended values."))

    # -- data check review --------------------------------------------------------------------
    def fix_check(self, check):
        """Go to a finding: the map zooms there; the section opens in the profile view, or the step page
        that can fix it is shown."""
        from .dock import CHECK_HINTS
        self.zoom_to(check.x, check.y)
        page = CHECK_HINTS.get(check.kind, ("", None))[1]
        if page is not None:
            self.dock.steps.setCurrentRow(page)
            if check.kind == "no_diameter":
                self.dock.select_structure(check.x, check.y)
        else:
            self.follow_check(check)

    def _check_section(self, check):
        """The section a finding belongs to: its own, else the nearest within 30 m, or None."""
        if not self.state.profiles:
            return None
        if check.profile_id and self.state.profile(check.profile_id) is not None:
            return check.profile_id
        return self.nearest_profile(check.x, check.y, 30.0)

    def follow_check(self, check):
        """A finding chosen in the data check: the map goes there, and the cross-section window shows its
        section with the place marked (the nearest point within 2 m, else a line at its offset)."""
        self.zoom_to(check.x, check.y)
        pid = self._check_section(check)
        if pid is None:
            if self.view is not None:
                self.view.clear_finding()
            return
        self.show_view(pid)
        pr = self.state.profile(pid)
        pts = self.state.section_points(pid)
        index, best = -1, 2.0
        for i, e in enumerate(pts):
            d = ((e.x - check.x) ** 2 + (e.y - check.y) ** 2) ** 0.5
            if d <= best:
                index, best = i, d
        nx, ny = pr.normal
        offset = (check.x - pr.x) * nx + (check.y - pr.y) * ny
        self.view.show_finding(pid, check.message, index, offset, check.severity)

    def exclude_points(self, seqs, out):
        """A finding VASP cannot take: its points are left out of the VASP file (or taken in again)."""
        self.state.exclude(seqs, out)
        self.dock.set_structures(self.state.structures, self.state.excluded)
        if "check" in self.state.done:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if self.state.done:
            self.write_and_show()

    def ignore_check(self, key, ignore):
        if ignore:
            self.state.ignored.add(key)
        else:
            self.state.ignored.discard(key)
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if self.state.done:
            self.write_and_show()       # the map leaves out ignored findings

    def _import_params(self):
        """How step 1 reads the survey now: (path, kwargs for SurveyState.run_import)."""
        d = self.dock
        table = d.table_path() or None
        layer = d.survey_layer()
        if layer is not None:
            from .layer_source import layer_file, survey_from_layer
            path = layer_file(layer) or layer.name()
            return path, dict(code_table_path=table,
                              reader=lambda t, lyr=layer: survey_from_layer(lyr, code_table=t))
        path = d.file_edit.text().strip()
        if not path or not os.path.exists(path):
            raise ValueError(tr("Choose a survey file or a point layer in the project."))
        kind = d.reader_combo.currentData() or None
        opts = {}
        if kind == "field_text":
            opts["layout"] = d.text_layout()
        return path, dict(code_table_path=table, kind=kind, **opts)

    def step_import(self):
        from ..core import codefield
        from ..core.codemap import unknown_codes
        d = self.dock
        path, kw = self._import_params()
        self._last_import = (path, kw)
        s = self.state.run_import(path, code_column=d.code_field(), **kw)
        if not d.gpkg_edit.text().strip():
            base = os.path.splitext(path)[0] if os.path.exists(path) else \
                os.path.join(os.path.expanduser("~"), path)
            d.gpkg_edit.setText(base + "_stream_survey.gpkg")
        d.set_code_fields([(c, codefield.label(c)) for c in self.state.code_columns])
        types = {}
        for p in s.points:
            types[p.point_type] = types.get(p.point_type, 0) + 1
        fix = sum(1 for p in s.points if p.is_fix)
        summary = tr("%d points read (%s); %d with FIX.") % (
            len(s.points), ", ".join("%s %d" % kv for kv in sorted(types.items())), fix)
        if self.state.code_column:
            summary += " " + (tr("Codes taken from the field '%s' (chosen automatically).")
                              if self.state.code_column_auto else tr("Codes taken from the field '%s'.")) \
                % codefield.label(self.state.code_column)
        if self.state.vasp_codes:
            unsure = sum(1 for m in self.state.vasp_codes if m.suggestion.confidence != "sure")
            summary += " " + tr("%d VASP codes recognised and paired automatically (%d uncertain) – "
                                "the code button below shows them.") % (len(self.state.vasp_codes), unsure)
        d.import_summary.setText(summary)
        d.set_point_names([p.name for p in s.points])
        n_unknown = len(unknown_codes(s, self.state.code_table).rows)
        n_vasp = len(self.state.vasp_codes)
        d.unknown_button.setEnabled(n_unknown > 0 or n_vasp > 0)
        if n_unknown:
            d.unknown_button.setText(tr("Unknown codes in the file (%d)…") % n_unknown)
        elif n_vasp:
            d.unknown_button.setText(tr("Check the VASP codes (%d)…") % n_vasp)
        else:
            d.unknown_button.setText(tr("Unknown codes in the file…"))
        self.info(tr("%d points imported from %s.") % (len(s.points), os.path.basename(path)))
        if sum(1 for p in s.points if p.section_role == "centerline") >= 2:
            # a VASPGPS survey carries its own stream line (break points, bed points): use it, as VASPGPS does
            d.cl_build.setChecked(True)
        if n_unknown and self.popup_codes:
            # the code pairing opens by itself when codes are unknown (after this step has finished)
            from qgis.PyQt.QtCore import QTimer
            QTimer.singleShot(0, lambda: self.unknown_codes(popup=True))

    def step_structures(self):
        res = self.state.run_structures()
        self.dock.set_code_choices(self.state.structure_code_choices())
        self.dock.set_structures(res, self.state.excluded)
        drains = [s for s in res if s.point.point_type == "drain_outlet"]
        self.info(tr("%d structures and drains on station (%d drains).") % (len(res), len(drains)))

    def edit_structure(self, seq, what, text):
        """A value typed in step 5 (code, elevation, diameter, description): kept on the point; the table,
        the data check and the map follow at once."""
        try:
            self.state.edit_structure(seq, what, text)
        except (ValueError, KeyError) as e:
            self.info(tr("Not a valid value: %s") % e, Qgis.MessageLevel.Warning)
        self.dock.set_structures(self.state.structures, self.state.excluded)
        if "check" in self.state.done:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        self.write_and_show()

    def fill_manhole_diameters(self, mm):
        """Step 5: every manhole without a diameter gets this one."""
        if "structures" not in self.state.done:
            self.info(tr("Run this step first."))
            return
        n = self.state.fill_manhole_diameters(mm)
        self.dock.set_structures(self.state.structures, self.state.excluded)
        if "check" in self.state.done:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if n:
            self.write_and_show()
        self.info(tr("%d manholes got the diameter %d mm.") % (n, mm) if n
                  else tr("Every manhole already has a diameter."))

    def fill_pipe_diameters(self, mm, which):
        """Step 5: every chosen pipe without a diameter gets this one."""
        if "structures" not in self.state.done:
            self.info(tr("Run this step first."))
            return
        n = self.state.fill_pipe_diameters(mm, which)
        self.dock.set_structures(self.state.structures, self.state.excluded)
        if "check" in self.state.done:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if n:
            self.write_and_show()
        self.info(tr("%d pipes got the diameter %d mm.") % (n, mm) if n
                  else tr("Every chosen pipe already has a diameter."))

    def make_main_lines(self):
        """Step 5: manholes without a main line out (or in) get one made from the other."""
        if "structures" not in self.state.done:
            self.info(tr("Run this step first."))
            return
        made = self.state.make_main_lines()
        self.dock.set_structures(self.state.structures, self.state.excluded)
        if "check" in self.state.done:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        if made:
            self.write_and_show()
        self.info(tr("%d main lines made: %s.") % (len(made), ", ".join(p.name for p in made)) if made
                  else tr("Every manhole has a main line in and out."))

    def show_structure(self, seq):
        """The row chosen in step 5: the map goes there and the point is selected in the structures layer."""
        p = next((lp.point for lp in self.state.located if lp.point.seq == seq), None)
        if p is None:
            return
        self.zoom_to(p.x, p.y)
        lay = self.layers.get("structures")
        if lay is not None:
            ids = [f.id() for f in lay.getFeatures() if f["name"] == p.name and f["code"] == p.code]
            lay.selectByIds(ids)

    def step_check(self):
        found = self.state.run_check(self.dock.check_settings())
        if "structures" in self.state.done:
            self.dock.set_code_choices(self.state.structure_code_choices())
            self.dock.set_structures(self.state.structures, self.state.excluded)
        n = {k: sum(1 for c in found if c.severity == k) for k in ("error", "warning", "info")}
        self.dock.chk_summary.setText(tr("%d errors, %d warnings, %d notes.") % (
            n["error"], n["warning"], n["info"]))
        self.info(self.dock.chk_summary.text())

    EXPORT_FILTERS = {"vex": ("_vasp.vex", "VASP (*.vex)"),
                      "csv": ("_sections.csv", "CSV (*.csv)"),
                      "long_csv": ("_long_profile.csv", "CSV (*.csv)"),
                      "hecras": (".g01", "HEC-RAS geometry (*.g01)"),
                      "mike": ("_mike_xns.txt", "Text (*.txt)"),
                      "pdf": ("_profiles.pdf", "PDF (*.pdf)")}

    def export_dialog(self, kind):
        if "profiles" not in self.state.done:
            self.info(tr("Build the cross-sections first."))
            return
        # without cross-sections the VASP file still takes the stream line, pipes, drains and gauges
        if not self.state.profiles and not (kind == "long_csv" and self.state.long_rows()) and kind != "vex":
            self.info(tr("There are no cross-sections yet – draw them on the map in step 3."))
            return
        suffix, filt = self.EXPORT_FILTERS[kind]
        base = os.path.splitext(self.dock.gpkg_edit.text().strip() or self.state.path or "survey")[0]
        path, _f = QFileDialog.getSaveFileName(self.dock, tr("Export"), base + suffix, filt)
        if path:
            try:
                self.export_to(kind, path)
            except Exception as e:  # a file open in Excel, a section without heights …
                self.info(tr("Export failed: %s") % e, Qgis.MessageLevel.Warning)

    def export_to(self, kind, path):
        """Write one export; returns the path."""
        from ..core import export
        secs = self.state.section_data()
        name = self.dock.river_edit.text().strip() or os.path.splitext(os.path.basename(self.state.path))[0]
        if kind == "csv":
            text = export.sections_csv(secs)
        elif kind == "long_csv":
            text = export.long_profile_csv(secs, bed_points=self.state.single_beds(),
                                           water_points=self.state.single_water())
        elif kind == "hecras":
            text = export.hecras_geometry(secs, self.state.centerline.coords, title=name, river=name,
                                          upstream=self.state.centerline.upstream)
        elif kind == "mike":
            text = export.mike_cross_sections(secs, river=name)
        elif kind == "vex":
            from ..core import vex
            cl = self.state.centerline
            vf = vex.from_sections(secs, cl.coords, cl.station_shift, stream=name, title=name,
                                   method="Opmålt (GeoDrafter Stream Survey)",
                                   source="[GeoDrafter Stream Survey] %s" % os.path.basename(self.state.path),
                                   survey_date=self._survey_date())
            # break points, inflows, staff gauges and pipes: every single point VASP has an object for
            from ..core.geometry import locate_points
            singles = [p for p in self.state.ungrouped if vex.object_spec(p) is not None
                       and p.seq not in self.state.excluded]          # without the points left out
            with_sections, wanted = self.dock.vex_choice()
            if not with_sections:
                vf.sections = []
            vf.objects = [o for o in vex.objects_from_points(locate_points(cl, singles), cl.station_shift)
                          if wanted(o.kind)]
            # bed and water level points outside the sections: VASP's intermediate points
            if wanted(vex.INTERMEDIATE_KIND):
                vf.objects += vex.intermediate_points(locate_points(cl, self.state.intermediate_singles()),
                                                      cl.station_shift)
            # manholes: one record each, with their further inflows as pipe inflows just after it
            mh_points = [p for p in self.state.ungrouped if vex.manhole_tag(p) is not None
                         and p.seq not in self.state.excluded] if wanted(vex.MANHOLE_KIND) else []
            manholes, mh_unused = vex.manholes_from_points(locate_points(cl, mh_points), cl.station_shift)
            vf.objects += manholes
            if not vf.sections and not vf.objects:
                raise ValueError(tr("Choose what goes into the VASP file."))
            vex.write_vex(path, vf)
            self.dock.export_summary.setText(tr("%s written (%d cross-sections, %d other objects).") % (
                os.path.basename(path), len(vf.sections), len(vf.objects)))
            missing = [p.name or "?" for p in singles if vex.needs_diameter(p) and vex._diameter_cm(p) is None
                       and p.z is not None and wanted(vex.object_spec(p)[:2])]
            unused = {id(p) for p in mh_unused}
            missing += [p.name or "?" for p in mh_points if vex.needs_diameter(p) and id(p) not in unused
                        and vex._diameter_cm(p) is None]
            n_manholes = sum(1 for o in manholes if tuple(o.kind) == vex.MANHOLE_KIND)
            missing += [tr("manhole at station %.1f") % o.station for o in manholes
                        if tuple(o.kind) == vex.MANHOLE_KIND and 332 not in o.values]
            no_bottom = [tr("manhole at station %.1f") % o.station for o in manholes
                         if tuple(o.kind) == vex.MANHOLE_KIND and 340 not in o.values]
            if no_bottom:
                self.info(tr("%d manholes have no bottom (%s) – VASP will not import the file. Measure the "
                             "bottom, or correct the codes in step 5, and export again.")
                          % (len(no_bottom), ", ".join(no_bottom)), Qgis.MessageLevel.Warning)
            if mh_unused:
                self.info(tr("%d manholes written; %d manhole points have no place in VASP's manhole record "
                             "and are left out: %s") % (
                                 n_manholes, len(mh_unused), ", ".join(p.name or "?" for p in mh_unused)))
            if missing:
                self.info(tr("%d pipes in the VASP file have no diameter (%s) – VASP will not import the "
                             "file. Type the diameters in step 5 and export again.")
                          % (len(missing), ", ".join(missing)), Qgis.MessageLevel.Warning)
            self.state.done.add("export")
            self.dock.set_status(self.state.done, (), self.state.skipped_steps())
            return path
        elif kind == "pdf":
            from .pdf_export import write_sheets
            n = write_sheets(path, secs, name, self.state.water_level,
                             self.state.extension_settings.transition,
                             self.state.long_rows())
            self.dock.export_summary.setText(tr("%s written (%d pages).") % (os.path.basename(path), n))
            return path
        else:
            raise ValueError(kind)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        self.dock.export_summary.setText(tr("%s written.") % os.path.basename(path))
        self.state.done.add("export")
        self.dock.set_status(self.state.done, (), self.state.skipped_steps())
        return path

    def _survey_date(self):
        """The day of the survey from the first point time (ISO date at the start), else None."""
        import datetime
        for p in self.state.survey.points if self.state.survey else []:
            try:
                return datetime.date.fromisoformat((p.time_start or "")[:10])
            except ValueError:
                continue
        return None

    def _check_dir(self):
        from .codemap_dialog import user_table_dir
        d = os.path.join(os.path.dirname(user_table_dir()), "checksettings")
        os.makedirs(d, exist_ok=True)
        return d

    def load_check_choices(self, select=None):
        from ..core.checks import CheckSettings, load_settings
        choices = [("GeoDrafter standard", CheckSettings())]
        d = self._check_dir()
        for fn in sorted(os.listdir(d)):
            if fn.endswith((".yaml", ".yml")):
                try:
                    s = load_settings(os.path.join(d, fn))
                    choices.append((s.name, s))
                except Exception as err:  # noqa: BLE001 – a broken user file must not hide the others
                    QgsMessageLog.logMessage("Check settings %s skipped: %s" % (fn, err),
                                             "GeoDrafter Stream Survey", Qgis.MessageLevel.Warning)
        self.dock.set_check_choices(choices, select)

    def save_check_settings(self, name):
        from ..core.checks import save_settings
        from ..core.codemap import slug
        name = (name or "").strip()
        if not name:
            self.info(tr("Give the limits a name, e.g. the municipality."))
            return
        s = self.dock.check_settings(name)
        save_settings(s, os.path.join(self._check_dir(), slug(name) + ".yaml"))
        self.load_check_choices(select=name)
        self.info(tr("Limits saved as %s.") % name)

    def _point_xy(self, name):
        for p in self.state.survey.points:
            if p.name == name:
                return (p.x, p.y)
        return None

    def step_centerline(self):
        d = self.dock
        coords = features = None
        source = ""
        failed = ""
        edited, self._edited_line = getattr(self, "_edited_line", None), None
        keep_source, self._keep_source = getattr(self, "_keep_source", None), None
        if edited is None:         # a fixed line keeps the date and attribution of the line it came from
            self.state.line_fetched = self.state.line_attribution = ""
        if edited is not None:
            coords = edited
            source = keep_source or tr("%s, fixed by hand") % getattr(self, "_line_source", "")
        elif d.cl_inspire.isChecked():
            from . import inspire
            try:
                features, source, fetched = inspire.fetch(self.state.survey.points)
                self.state.line_fetched, self.state.line_attribution = fetched, inspire.ATTRIBUTION
            except Exception as e:
                features = None
                failed = str(e)
        elif d.cl_layer.isChecked():
            layer = d.cl_layer_combo.currentLayer()
            if layer is None:
                raise ValueError(tr("Choose a line layer."))
            pts = self.state.survey.points
            near = (sum(p.x for p in pts) / len(pts), sum(p.y for p in pts) / len(pts))
            coords = line_coords(layer, bool(d.cl_selected_only.currentData()), near)
            source = layer.name()
        sp = d.station_point.currentData() or ""
        up = d.upstream_combo.currentData() or ""
        cl = self.state.run_centerline(
            coords, upstream_point=self._point_xy(up) if up else None,
            station_point=self._point_xy(sp) if sp else None, station_value=d.station_value.value(),
            grouping=d.grouping_combo.currentData(), max_gap=d.max_gap.value(),
            min_points=d.min_points.value(), features=features, source=source,
            max_distance=d.cl_max_dist.value(), stations_upstream=d.cl_upstream.isChecked())
        if edited is None:
            self._line_source = self.state.notes_source or cl.source
        if failed:
            from .project import Check
            p0 = self.state.survey.points[0]
            self.state.checks_by_step.setdefault("centerline", []).append(Check(
                "warning", "centerline_source",
                "INSPIRE line not available (%s) – the centre line is built from the bed points." % failed,
                p0.x, p0.y))
        d.cl_summary.setText(tr("Centre line %.1f m, station %.2f – %.2f. %s") % (
            cl.length, cl.station_shift, cl.station_shift + cl.length,
            " ".join([tr("Source: %s.") % (self.state.notes_source or cl.source)] + self.state.notes)))
        self.info(d.cl_summary.text())

    def edit_centerline(self):
        """Put the proposed centre line on the map for editing; Apply uses it for the stationing."""
        from .line_editor import CenterlineEditor
        if self.state.centerline is None:
            self.info(tr("Build the centre line first."))
            return
        if getattr(self, "_editor", None) is not None and self._editor.isVisible():
            self._editor.raise_()
            return
        self._editor = CenterlineEditor(self.iface, self.state.centerline.coords, self.apply_edited_centerline)
        self._editor.show()

    def reverse_stationing(self, upstream):
        """Turn the stationing round on the line in use (also a line fixed by hand); the cross-sections
        are built again when they had been built."""
        if "centerline" not in self.state.done:
            return                  # used when the stationing is built
        had_sections = "profiles" in self.state.done
        self._edited_line = list(self.state.centerline.coords)
        self._keep_source = self.state.centerline.source
        if self.run_step("centerline") and had_sections:
            self.run_step("profiles")
        self.info(tr("The stationing now grows upstream.") if upstream
                  else tr("The stationing now grows downstream."))

    def apply_edited_centerline(self, coords):
        """The fixed line gets new stationing; the cross-sections are built again on it when they had been
        built (the terrain extension and later steps run again by hand – they fetch data)."""
        had_sections = "profiles" in self.state.done
        self._edited_line = coords
        if not self.run_step("centerline"):
            return
        if had_sections and self.run_step("profiles"):
            self.info(tr("The fixed centre line is used and the cross-sections are built again on it. Run the "
                         "terrain extension again."))
        else:
            self.info(tr("The fixed centre line is used. Build the cross-sections again (Next)."))

    def step_profiles(self):
        d = self.dock
        profs = self.state.run_profiles(d.grouping_combo.currentData(), max_gap=d.max_gap.value(),
                                        min_points=d.min_points.value(),
                                        tangent_window=d.tangent_window.value(),
                                        water_in_section=d.water_in_section.isChecked())
        if any(c.kind == "bed_only" for c in self.state.checks_by_step.get("profiles", [])):
            d.pr_summary.setText(tr("Only bed and water level points – no cross-sections are built from the "
                                    "survey. %d bed points and %d water level points give the centre line and "
                                    "the long profile. Draw cross-sections on the map to read them from the "
                                    "terrain model.") % (len(self.state.single_beds()),
                                                         len(self.state.single_water()))
                                 + (" " + tr("%d drawn sections.") % len(profs) if profs else ""))
        elif profs:
            spacing = [b.station - a.station for a, b in zip(profs, profs[1:])]
            d.pr_summary.setText(tr("%d cross-sections, station %.1f – %.1f, largest spacing %.1f m; "
                                    "%d single points (structures, drains …).") % (
                len(profs), profs[0].station, profs[-1].station, max(spacing) if spacing else 0.0,
                len(self.state.located)))
        else:
            d.pr_summary.setText(tr("No cross-sections found."))
        self.info(d.pr_summary.text())

    def _terrain_layer(self):
        from . import terrain_source as ts
        d = self.dock
        if d.src_file.isChecked():
            path = d.dem_file_edit.text().strip()
            if not path or not os.path.exists(path):
                raise ValueError(tr("Choose a terrain model file."))
            layer = ts.file_layer(path)
        else:
            layer = d.raster_combo.currentLayer()
            if layer is None:
                raise ValueError(tr("Choose a raster layer."))
        if not layer.isValid():
            raise ValueError(tr("The terrain model could not be opened: %s") % layer.error().summary())
        return layer

    def _terrain_source(self):
        """The terrain model chosen in step 4: (source with for_extent/for_profile, version text)."""
        from . import terrain_source as ts
        d = self.dock
        if d.src_dhm.isChecked():
            cfg = ts.stored_authcfg()
            if not cfg:
                raise ValueError(tr("Save your Dataforsyningen token first."))
            rt = ts.WcsTerrain(cfg)       # fetched section by section, not through a QGIS WCS layer
        else:
            rt = ts.RasterTerrain(self._terrain_layer(), QgsCoordinateReferenceSystem(CRS))
        return rt, d.dhm_version.text().strip() or rt.version

    def step_terrain(self):
        from ..core.terrain import ExtensionSettings
        d = self.dock
        rt, version = self._terrain_source()
        st = ExtensionSettings(length=d.ext_length.value(), step=d.ext_step.value(),
                               tolerance=d.ext_tol.value(),
                               transition=d.ext_transition.value(), warn_limit=d.ext_warn.value(),
                               error_limit=d.ext_error.value(),
                               thin_tolerance=d.ext_thin.value(), control_points=d.ext_controls.currentData(),
                               dhm_version=version)
        # the drawn sections are read from the terrain model already
        exts = [e for e in self.state.run_terrain(rt.for_profile, st) if not is_drawn(e.profile)]
        n = {"ok": 0, "review": 0, "error": 0}
        for e in exts:
            n[e.status] += 1
        d.tr_summary.setText(tr("%d sections extended: %d OK, %d to review, %d errors.") % (
            len(exts), n["ok"], n["review"], n["error"]))
        self.info(d.tr_summary.text())

    # -- output -----------------------------------------------------------------------------
    def write_and_show(self):
        from .layers import build_layers, load_geopackage, unload_geopackage, write_geopackage
        self.dock.set_drawn([(pr.id, pr.station) for pr in self.state.profiles if is_drawn(pr)])
        path = self.dock.gpkg_edit.text().strip()
        if not path:
            return
        layers = build_layers(self.state)
        self.layers = {}
        unload_geopackage(path)          # the layers on the map hold the file open
        errors = write_geopackage(layers, path)
        if errors:
            self.info(tr("Could not write the GeoPackage: %s") %
                      "; ".join(errors), Qgis.MessageLevel.Critical)
        if os.path.exists(path):
            self.layers = load_geopackage(path)

    # -- profile view (block 10) ------------------------------------------------------------
    def _ensure_view(self):
        if self.view is not None:
            return
        from .profile_view import ProfileView
        self.view = ProfileView(self.iface.mainWindow())
        self.view.profileChanged.connect(self.show_profile)
        self.view.pointMoved.connect(self.on_point_moved)
        self.view.codeChanged.connect(self.on_code_changed)
        self.view.dhmRemoved.connect(self.on_dhm_removed)
        self.view.drawnDeleted.connect(self.delete_drawn)
        self.view.pick_button.toggled.connect(self.toggle_pick)
        self.iface.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.view)

    def show_view(self, pid=None):
        self._ensure_view()
        table = self.state.code_table
        codes = [(e.code, e.description) for e in table.entries] if table is not None else []
        self.view.set_profiles([p.id for p in self.state.profiles], codes, self.state.drawn_ids())
        self.view.set_long_profile(self.state.long_rows())
        self.view.show()
        self.view.raise_()
        if not self.state.profiles:       # bed points only: the long profile until sections are drawn
            self.view.tabs.setCurrentWidget(self.view.long)
            return
        if pid is not None and self.view.tabs.currentWidget() is self.view.long:
            self.view.tabs.setCurrentIndex(0)
        self.view.select(pid or self.view.current() or self.state.profiles[0].id)

    def show_profile(self, pid):
        pr = self.state.profile(pid)
        if pr is None or self.view is None:
            return
        ext = self.state.extended_profile(pid)
        self.view.show_profile(pid, pr.station, self.state.section_points(pid), self.state.water_level(pid),
                               ext.status if ext is not None else "",
                               self.state.extension_settings.transition)
        lay = self.layers.get("profiles")
        if lay is not None:
            try:
                ids = [f.id() for f in lay.getFeatures() if f["profile_id"] == pid]
                lay.blockSignals(True)
                lay.selectByIds(ids)
            finally:
                lay.blockSignals(False)

    def _after_edit(self, pid):
        if "check" in self.state.done:       # a fixed finding disappears from the list at once
            self.state.run_check(self.dock.check_settings())
        self.write_and_show()
        self.view.set_long_profile(self.state.long_rows())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        self.show_profile(pid)

    def on_point_moved(self, pid, index, offset, z):
        self.state.move_point(pid, index, offset, z)
        self._after_edit(pid)

    def on_code_changed(self, pid, index, code):
        self.state.set_point_code(pid, index, code)
        self._after_edit(pid)

    def on_dhm_removed(self, pid, side):
        self.state.remove_dhm(pid, side)
        self._after_edit(pid)

    # -- cross-sections drawn on the map ------------------------------------------------------
    def toggle_draw(self, on):
        """The map tool for drawing cross-sections: each line is read from the terrain model of step 4."""
        from .draw_tool import DrawSectionTool
        canvas = self.iface.mapCanvas()
        if not on:
            if self.draw_tool is not None and canvas.mapTool() is self.draw_tool:
                canvas.unsetMapTool(self.draw_tool)
            return
        if "centerline" not in self.state.done:
            self.info(tr("Build the centre line and stationing first (step 2)."))
            self.dock.draw_button.setChecked(False)
            return
        if self.draw_tool is None:
            self.draw_tool = DrawSectionTool(canvas)
            self.draw_tool.lineDrawn.connect(self.on_line_drawn)
            self.draw_tool.deactivated.connect(lambda: self.dock.draw_button.setChecked(False))
        canvas.setMapTool(self.draw_tool)
        self.info(tr("Click the start and the end of the section line across the stream (right-click or Esc "
                     "cancels)."))

    def on_line_drawn(self, start, end):
        from ..core.drawn import sample_line
        d = self.dock
        canvas = self.iface.mapCanvas()
        xf = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem(CRS),
                                    QgsProject.instance().transformContext())
        a, b = xf.transform(start), xf.transform(end)
        a, b = (a.x(), a.y()), (b.x(), b.y())
        if ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 < 1.0:
            self.info(tr("The line is shorter than 1 m – click the start and then the end of the section."))
            return
        try:
            if "profiles" not in self.state.done and not self.run_step("profiles"):
                return
            try:
                rt, version = self._terrain_source()
            except ValueError as e:
                raise ValueError(tr("%s The drawn sections are read from the terrain model chosen in step 4.")
                                 % e)
            f = rt.for_extent(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
            samples = sample_line(a, b, f if f is not None else (lambda x, y: None), d.ext_step.value())
            if not any(z is not None for _x, _y, z in samples):
                raise ValueError(tr("The terrain model has no values along the line."))
            pr = self.state.add_drawn(a, b, samples, version, d.draw_snap.value(), d.ext_thin.value())
        except Exception as e:  # noqa: BLE001 – shown to the user, the tool stays on
            self.info(tr("The section could not be drawn: %s") % e, Qgis.MessageLevel.Warning)
            return
        self._sections_changed()
        self._flash_section(pr.id)
        n = sum(1 for pp in pr.points if pp.point.point_type == "bed")
        self.info(tr("Section %s drawn at station %.1f (%d bed points on the line). Draw the next one, or "
                     "click the button again to stop.") % (pr.id, pr.station, n))
        self.show_view(pr.id)

    def _flash_section(self, pid):
        """Blink the new section's line on the map, so it is plain where it went."""
        pr, pts = self.state.profile(pid), self.state.section_points(pid)
        if pr is None or not pts:
            return
        nx, ny = pr.normal
        line = QgsGeometry.fromPolylineXY([QgsPointXY(pr.x + e.offset * nx, pr.y + e.offset * ny)
                                           for e in (pts[0], pts[-1])])
        try:
            self.iface.mapCanvas().flashGeometries([line], QgsCoordinateReferenceSystem(CRS))
        except (AttributeError, TypeError):
            pass

    def delete_drawn(self, pid):
        self.state.delete_drawn(pid)
        self._sections_changed()
        self.info(tr("Drawn section %s deleted.") % pid)
        if self.state.long_rows():
            self.show_view()

    def _sections_changed(self):
        """A section was drawn or deleted: steps 5–6 follow when they had run, then the map and the panel."""
        had_check = "check" in self.state.done
        if "structures" in self.state.done:
            self.state.run_structures()
            self.dock.set_structures(self.state.structures, self.state.excluded)
        if had_check:
            self.state.run_check(self.dock.check_settings())
        self.dock.set_status(self.state.done, (), self.state.skipped_steps())
        self.dock.set_checks(self.state.checks, self.state.ignored)
        self.write_and_show()

    def nearest_profile(self, x, y, tolerance):
        """The section whose line passes nearest (x, y) in EPSG:25832, within ``tolerance`` metres."""
        best, bd = None, tolerance
        for pr in self.state.profiles:
            pts = self.state.section_points(pr.id)
            (ax, ay), (bx, by) = pr.line()
            if pts:
                nx, ny = pr.normal
                ax, ay = pr.x + pts[0].offset * nx, pr.y + pts[0].offset * ny
                bx, by = pr.x + pts[-1].offset * nx, pr.y + pts[-1].offset * ny
            g = QgsGeometry.fromPolylineXY([QgsPointXY(ax, ay), QgsPointXY(bx, by)])
            d = g.distance(QgsGeometry.fromPointXY(QgsPointXY(x, y)))
            if d <= bd:
                best, bd = pr.id, d
        return best

    def toggle_pick(self, on):
        from qgis.gui import QgsMapToolEmitPoint
        canvas = self.iface.mapCanvas()
        if on:
            if self.pick_tool is None:
                self.pick_tool = QgsMapToolEmitPoint(canvas)
                self.pick_tool.canvasClicked.connect(self.on_map_click)
            canvas.setMapTool(self.pick_tool)
        elif self.pick_tool is not None and canvas.mapTool() is self.pick_tool:
            canvas.unsetMapTool(self.pick_tool)

    def on_map_click(self, point, _button=None):
        canvas = self.iface.mapCanvas()
        xf = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), QgsCoordinateReferenceSystem(CRS),
                                    QgsProject.instance().transformContext())
        p = xf.transform(point)
        tol = max(canvas.mapUnitsPerPixel() * 8, 1.0)
        pid = self.nearest_profile(p.x(), p.y(), tol)
        if pid:
            self.show_view(pid)

    def zoom_to(self, x, y):
        canvas = self.iface.mapCanvas()
        xf = QgsCoordinateTransform(QgsCoordinateReferenceSystem(CRS), canvas.mapSettings().destinationCrs(),
                                    QgsProject.instance().transformContext())
        r = xf.transformBoundingBox(QgsRectangle(x - 25, y - 25, x + 25, y + 25))
        canvas.setExtent(r)
        canvas.refresh()

    def make_code_table(self):
        from .codemap_dialog import CodeMapDialog
        dlg = CodeMapDialog(self.dock)
        dlg.open_list()
        if dlg.mapped and dlg.exec():
            self._table_saved(dlg.saved_path)

    def _pairing(self):
        """[MappedCode] to review for the current import: the VASP codes paired automatically and the
        codes the table does not know (with the number of points)."""
        from ..core.codemap import map_codes, unknown_codes
        mapped = list(self.state.vasp_codes)
        mapped += map_codes(unknown_codes(self.state.survey, self.state.code_table))
        return mapped

    def _pairing_for_field(self, key):
        """Re-read the survey with the codes from field ``key`` and return the new pairing."""
        path, kw = self._last_import
        self.state.run_import(path, code_column=key, **kw)
        return self._pairing()

    def unknown_codes(self, popup=False):
        """The code pairing ("code generator"): every code of the survey that needs a decision, with a
        suggested point type, the reason and the number of points; the field holding the codes can be
        changed. Saving makes a code table and imports the survey again with it."""
        from ..core import codefield
        from .codemap_dialog import CodeMapDialog
        if self.state.survey is None or self.state.code_table is None:
            return
        base = self.state.base_code_table or self.state.code_table
        fields = [(c, codefield.label(c)) for c in self.state.code_columns]
        current = self.state.code_column or codefield.CODE
        intro = tr("Some codes in the survey are not in the code table '%s'. Check the suggested point "
                   "types, change the ones that are wrong and save – the survey is then imported again with "
                   "the new code table.") % base.name if popup else ""
        dlg = CodeMapDialog(self.dock, self._pairing(), name="%s (+)" % base.name, base_table=base,
                            extend=True, fields=fields if getattr(self, "_last_import", None) else None,
                            field=current, on_field=self._pairing_for_field, intro=intro)
        if dlg.exec():
            self._table_saved(dlg.saved_path, reimport=True, field=dlg.field)

    def _table_saved(self, path, reimport=False, field=None):
        if not path:
            return
        self.dock.refresh_tables(select=path)
        if reimport and getattr(self, "_last_import", None):
            if field:
                self.dock.set_code_fields(self._code_field_items(), select=field)
            self.run_step("import")
            self.info(tr("Code table saved: %s – the survey was imported again with it.")
                      % os.path.basename(path))
            return
        self.info(tr("Code table saved: %s – import the file again to use it.") % os.path.basename(path))

    def _code_field_items(self):
        from ..core import codefield
        return [(c, codefield.label(c)) for c in (self.state.code_columns or [])]

    def export_code_library(self):
        from ..core import codes
        table = self.state.code_table or codes.standard_table()
        path, _f = QFileDialog.getSaveFileName(self.dock, tr("Code library for Emlid Flow 360"),
                                               "geodrafter_stream_codes.csv", "CSV (*.csv)")
        if path:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(codes.emlid_library_csv(table))
            self.info(tr("Saved %s – import it in Emlid Flow 360 under Code libraries.") %
                      os.path.basename(path))

    def save_token(self, token):
        from . import terrain_source as ts
        if not (token or "").strip():
            self.dock.set_token_state(bool(ts.stored_authcfg()), tr("Type or paste the token first."), False)
            return
        try:
            ts.save_token(token, ts.setting("wcs_header", ts.DEFAULT_HEADER), ts.stored_authcfg() or None)
        except Exception as e:
            self.dock.set_token_state(bool(ts.stored_authcfg()), tr("Not saved: %s") % e, False)
            return
        self.dock.src_dhm.setChecked(True)
        self.test_token(saved=True)

    def test_token(self, saved=False):
        """Fetch a small piece of the terrain model with the saved token and say what Dataforsyningen answered."""
        from . import terrain_source as ts
        cfg = ts.stored_authcfg()
        if not cfg:
            self.dock.set_token_state(False, tr("No token saved yet."), False)
            return
        self.dock.token_status.setText(tr("Testing the token at Dataforsyningen…"))
        QCoreApplication.processEvents()
        ok, why = ts.test_token(cfg)
        first = tr("✔ Token saved in the QGIS password manager.") + " " if saved else ""
        if ok:
            text = first + tr("Dataforsyningen accepts it – the terrain model can be used.")
        else:
            text = first + tr("But Dataforsyningen did not deliver terrain data: %s") % why if saved \
                else tr("Dataforsyningen did not deliver terrain data: %s") % why
        self.dock.set_token_state(True, text, ok)
