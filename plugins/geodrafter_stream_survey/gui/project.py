# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The state of one survey and the steps that change it (no widgets here).

Steps (as in the dock panel): 1 import, 2 centre line and station, 3 sections,
4 terrain extension, 5 structures and drains, 6 data check, 7 long profile
and export. Each step can be run again; later steps are reset when an earlier
one changes. Steps 5–7 come in later versions (blocks 11–12).
"""

from dataclasses import dataclass, field
from typing import List, Optional

from ..core import codes
from ..core.checks import (
    Check, CheckSettings, check_manholes, check_pipe_diameters, locate_structures, run_checks)
from ..core.geometry import (
    CENTER_TOL, DEFAULT_PROFILE_ATTRIBUTES, Centerline, bed_only, build_profiles, vasp_section_point,
    centerline_from_points, group_profiles, locate_points, orient_downstream, stream_points)
from ..core.centerline_source import bed_distance, watercourse_centerline
from ..core.drawn import DrawnLine, drawn_section, is_drawn
from ..core.centerline_source import fit_to_bed as fit_to_bed_line
from ..core.readers import read_survey
from ..core.terrain import ExtensionSettings, extend_profile

STEPS = ("import", "centerline", "profiles", "terrain", "structures", "check", "export")

# point types that are never part of a cross-section on their own
STRUCTURE_TYPES = ("pipe_invert", "pipe_top", "bridge_deck", "weir_crest", "drain_outlet", "staff_gauge",
                   "manhole")


BANK_FROM_MARKER = "Type (before bank top)"   # extra key: the type a start/end point had before


def vasp_bank_tops(profile):
    """A VASP section without an edge mark on a side: its start or end point on that side is the bank
    top (VASPGPS lays the section line from start to end when edge marks are missing). The point's own
    type is kept in ``extra`` and restored by ``undo_vasp_bank_top`` when the sections are built again."""
    for left in (True, False):
        side = [pp for pp in profile.points if (pp.offset < 0) == left and abs(pp.offset) > 1e-9]
        if any(pp.point.point_type == "bank_top" for pp in side):
            continue
        ends = [pp for pp in side if getattr(pp.point, "section_role", "") in ("section_start", "section_end")
                and pp.point.z is not None]
        if ends:
            p = max(ends, key=lambda pp: abs(pp.offset)).point
            p.extra[BANK_FROM_MARKER] = p.point_type
            p.point_type = "bank_top"


def undo_vasp_bank_top(point):
    t = point.extra.pop(BANK_FROM_MARKER, None)
    if t is not None:
        point.point_type = t


BED_HINT_DISTANCE = 1.0      # [m] a point this close under a water level point is a depth measurement


BED_AUTO_SHARE = 0.8         # a code is taken as the bed when this share of its points lie under the water level


def bed_code_candidates(points):
    """A survey without bed points where points of another code lie right under the water level points (a
    ditch measured as water level + 'other point'): [(code, the points under a water level, all its points)]
    for codes with two or more such points, most first."""
    if any(p.point_type == "bed" for p in points):
        return []
    water = [p for p in points if p.point_type == "water_level" and p.z is not None]
    under, every = {}, {}
    for p in points:
        if p.point_type != "other" or p.z is None or not p.code:
            continue
        every.setdefault(p.code, []).append(p)
        if any(((p.x - w.x) ** 2 + (p.y - w.y) ** 2) ** 0.5 <= BED_HINT_DISTANCE and p.z < w.z for w in water):
            under.setdefault(p.code, []).append(p)
    return [(code, ps, every[code]) for code, ps in sorted(under.items(), key=lambda kv: -len(kv[1]))
            if len(ps) >= 2]


def bed_code_hints(points):
    """A note per code that may be the bed (bed_code_candidates), to pair it with Bed."""
    return [Check("info", "bed_code", "%d points with the code %s lie right under a water level point – if they "
                  "are the bed, pair the code %s with Bed (the code button in step 1); then they give the bed in "
                  "the long profile and the drawn sections." % (len(ps), code, code), ps[0].x, ps[0].y,
                  seqs=tuple(p.seq for p in ps))
            for code, ps, _all in bed_code_candidates(points)]


def take_bed_codes(points, keep=lambda code: False):
    """Codes whose points nearly all lie right under a water level point are the bed: their points become bed
    points (unless ``keep(code)``: the user's own code table says what the code is). Returns [(code, n)]."""
    out = []
    for code, ps, every in bed_code_candidates(points):
        if keep(code) or len(ps) < BED_AUTO_SHARE * len(every):
            continue
        for p in every:
            p.point_type = "bed"
        out.append((code, len(every)))
    return out


def marker_checks(profiles, ungrouped):
    """Notes on sections measured with start/end codes (VASPGPS), where a forgotten code joins or splits
    sections: no end code, two mid-stream points, section points outside any section."""
    out = []
    for pr in profiles:
        roles = [getattr(pp.point, "section_role", "") for pp in pr.points]
        if "section_start" not in roles:
            continue
        if "section_end" not in roles:
            out.append(Check("warning", "no_end_code", "Section %s has no end code – the next start code "
                             "or the end of the file closed it." % pr.id, pr.x, pr.y, pr.id))
        if roles.count("section_mid") > 1:
            n = roles.count("section_mid")
            out.append(Check("warning", "two_mid_points", "Section %s has %d mid-stream points – a start or "
                             "end code may be missing, so two sections became one." % (pr.id, n),
                             pr.x, pr.y, pr.id))
    # a water level measured between sections is VASP's intermediate water level (the same code serves
    # both; VASPGPS tells them apart by where they are measured), not a section point that went astray
    stray = [p for p in ungrouped if p.point_type in ("knick", "bank_top", "bed")
             and getattr(p, "section_role", "") not in ("centerline", "kill") and vasp_section_point(p)]
    if not (profiles and stray and any(getattr(pp.point, "section_role", "") for pr in profiles
                                       for pp in pr.points)):
        return out
    runs = [[stray[0]]]
    for p in stray[1:]:                       # one note per run of consecutive points
        if p.seq == runs[-1][-1].seq + 1:
            runs[-1].append(p)
        else:
            runs.append([p])
    for run in runs:
        a, b = run[0], run[-1]
        names = a.name if a is b else "%s–%s" % (a.name, b.name)
        out.append(Check("warning", "outside_section", "Point%s %s (%d section point%s) lie%s outside a "
                         "section – after an end code or before a start code – and are not used."
                         % ("" if a is b else "s", names, len(run), "" if a is b else "s",
                            "s" if a is b else ""), a.x, a.y))
    return out


@dataclass
class SurveyState:
    path: str = ""
    code_table: object = None
    vasp_codes: list = field(default_factory=list)   # VASP codes paired automatically on import
    base_code_table: object = None                   # the chosen table before the VASP codes were added
    code_column: object = None                       # field the codes were taken from (None = Code)
    code_column_auto: bool = False                   # True when the plugin chose that field itself
    code_columns: list = field(default_factory=list)  # fields that could hold the codes
    survey: object = None
    groups: dict = field(default_factory=dict)
    ungrouped: list = field(default_factory=list)
    centerline: Optional[Centerline] = None
    profiles: list = field(default_factory=list)
    located: list = field(default_factory=list)
    extended: list = field(default_factory=list)
    extension_settings: ExtensionSettings = field(default_factory=ExtensionSettings)
    notes: List[str] = field(default_factory=list)
    notes_source: str = ""
    line_fetched: str = ""          # date the national line was fetched (kept in the GeoPackage)
    line_attribution: str = ""
    line_fit: object = None
    done: set = field(default_factory=set)
    checks_by_step: dict = field(default_factory=dict)
    structures: list = field(default_factory=list)
    check_settings: CheckSettings = field(default_factory=CheckSettings)
    ignored: set = field(default_factory=set)        # keys of findings the user chose to ignore
    water_in_section: bool = False                   # water level points part of the section's shape
    terrain_skipped: bool = False                    # step 4 skipped: the sections stay as measured
    profiles_skipped: bool = False                   # step 3 skipped: no cross-sections from the survey
    bridge_decks: dict = field(default_factory=dict)  # profile id -> the bridge deck points measured in it
    excluded: set = field(default_factory=set)       # seqs of single points the user left out of the VASP file
    drawn: list = field(default_factory=list)        # DrawnLine: sections drawn on the map, from the terrain model

    @property
    def checks(self):
        out = []
        for s in STEPS:
            out.extend(self.checks_by_step.get(s, []))
        return out

    def _reset_from(self, step):
        i = STEPS.index(step)
        for s in STEPS[i:]:
            self.done.discard(s)
            self.checks_by_step.pop(s, None)
        if i <= STEPS.index("centerline"):
            self.centerline = None
        if i <= STEPS.index("profiles"):
            self.profiles, self.located, self.groups, self.ungrouped = [], [], {}, []
            self.bridge_decks = {}
            self.profiles_skipped = False
            for p in (self.survey.points if self.survey is not None else []):
                undo_vasp_bank_top(p)
                p.__dict__.pop("bridge_of", None)
        if i <= STEPS.index("terrain"):
            # drawn sections are built with the sections (step 3) and keep their terrain-model points
            self.extended = [e for e in self.extended
                             if i > STEPS.index("profiles") and is_drawn(e.profile)]
            self.terrain_skipped = False
        if i <= STEPS.index("structures"):
            self.structures = []

    # -- step 1 -----------------------------------------------------------------------
    def run_import(self, path, code_table_path=None, kind=None, auto_vasp=True, reader=None,
                   code_column="auto", **options):
        """Step 1. ``reader(code_table) -> Survey`` replaces the file readers (a layer in the project).

        ``code_column``: the field that holds the codes – "auto" (the field the code table and the VASP
        codes know best), "" / "code" (the code column) or a field name."""
        from ..core import codefield
        self._reset_from("import")
        if path != self.path:          # ignored findings and drawn sections stay when the same survey is imported again
            self.ignored = set()
            self.excluded = set()
            self.drawn = []
        self.code_table = codes.load_table(code_table_path) if code_table_path else codes.standard_table()
        if reader is None:
            def reader(table):
                return read_survey(path, code_table=table, kind=kind, **options)
        self.survey = reader(self.code_table)
        self.path = path
        self.vasp_codes = []
        self.base_code_table = self.code_table
        self.code_columns = codefield.candidate_columns(self.survey)
        if code_column not in ("auto", "", None, codefield.CODE) and code_column not in self.code_columns:
            code_column = "auto"      # chosen for an earlier file that this one does not have
        if code_column == "auto":
            self.code_column, _share = codefield.best_column(self.survey, self.code_table)
            self.code_column_auto = self.code_column is not None
        else:
            self.code_column, self.code_column_auto = (code_column or None), False
        if self.code_column and self.code_column != codefield.CODE:
            codefield.use_column(self.survey, self.code_column)
            self.survey.apply_code_table(self.code_table)
        if auto_vasp and self.survey.points:
            from ..core.codemap import with_vasp_codes
            found = with_vasp_codes(self.survey, self.code_table)
            if found:
                self.code_table, self.vasp_codes = found
                self.survey.apply_code_table(self.code_table)
        first = self.survey.points[0] if self.survey.points else None
        self.checks_by_step["import"] = [
            Check("warning", "reader", w, first.x if first else 0.0, first.y if first else 0.0)
            for w in self.survey.warnings]
        # a ditch measured as water level + "other point" right under it: those points are the bed
        own = self.base_code_table if code_table_path else None
        self.bed_codes_auto = take_bed_codes(self.survey.points,
                                             keep=lambda c: own is not None and own.lookup(c) is not None)
        taken = {c for c, _n in self.bed_codes_auto}
        if taken & {m.row.code for m in self.vasp_codes}:
            # … also in the code pairing, so the code button shows it and saving the table keeps it
            import dataclasses
            from ..core.codemap import extend_table
            for m in self.vasp_codes:
                if m.row.code in taken:
                    m.suggestion = dataclasses.replace(m.suggestion, point_type="bed", confidence="unsure",
                                                       reason="lies right under the water level (%s)"
                                                       % m.suggestion.reason)
                    m.point_type = "bed"
            name = self.code_table.name
            self.code_table = extend_table(self.base_code_table, self.vasp_codes)
            self.code_table.name = name
            self.survey.apply_code_table(self.code_table)
        for code, n in self.bed_codes_auto:
            p = next(p for p in self.survey.points if p.code == code)
            self.checks_by_step["import"].append(Check(
                "info", "bed_code_auto", "The %d points with the code %s lie right under the water level points "
                "and are taken as the bed. If they are not, pair the code with another type (the code button in "
                "step 1)." % (n, code), p.x, p.y))
        if not self.survey.points:
            raise ValueError("No points could be read from the file.")
        self.done.add("import")
        return self.survey

    # -- step 2 -----------------------------------------------------------------------
    def run_centerline(self, coords=None, upstream_point=None, station_point=None, station_value=0.0,
                       grouping="auto", pattern=None, max_gap=15.0, min_points=3, features=None,
                       source="", fit_to_bed=False, max_distance=5.0, stations_upstream=False):
        """The centre line from (in this order of preference):

        features – watercourse features (``WatercourseFeature``, e.g. INSPIRE from Dataforsyningen):
                   the best-fitting watercourse is picked, joined and cut to the survey;
        coords   – the user's own line (list of (x, y) in EPSG:25832);
        neither  – built from the lowest bed point of every section.
        ``source`` describes the line (kept in the GeoPackage). With ``fit_to_bed`` the line is moved
        through the surveyed bed points. Bed points further than ``max_distance`` from the line give a
        warning, because stationing and section direction may then be wrong.
        """
        self._need("import")
        self._reset_from("centerline")
        self.notes_source = ""
        pts = [p for p in self.survey.points]
        groups, ungrouped = group_profiles(pts, grouping, pattern, max_gap,
                                           min_points, self.profile_attributes())
        built = None
        try:
            built = centerline_from_points(groups, ungrouped)
        except Exception:
            built = None
        section_bed = list(built.coords) if built is not None else []
        # bed points; break points only when there are none (VASP's ordinary section points are typed as
        # break points and lie all across the section)
        bed_pts = [p for p in pts if p.point_type == "bed"]
        if len(bed_pts) < 2:
            bed_pts = [p for p in pts if p.point_type in ("bed", "knick")]
        if len(bed_pts) < 2:          # no bed points: the water level points (or pipes) lie in the stream too
            bed_pts = stream_points(pts)[1]
        bed_xy = [(p.x, p.y) for p in bed_pts] or section_bed
        checks = []
        cl = None
        if features is not None:
            line, info = watercourse_centerline(features, bed_xy, [(p.x, p.y) for p in pts])
            if line and len(line) >= 2:
                cl = Centerline(line, source=source or "watercourse")
                self.notes_source = "%s (%s, %d of %d parts%s)" % (
                    source or "watercourse", info["key"].split(":", 1)[-1], info["used"], info["parts"],
                    ", %d gap(s) bridged" % len(info["gaps"]) if info["gaps"] else "")
            else:
                checks.append(Check("warning", "centerline_source",
                                    "No watercourse line found near the survey – the centre line is built "
                                    "from the bed points.", pts[0].x, pts[0].y))
        elif coords:
            cl = Centerline(coords, source=source or "layer")
        if cl is None:
            if built is None:
                raise ValueError("Too few bed or water level points to build a centre line – choose a line, "
                                 "or pair the code of the bed points with Bed in step 1.")
            cl = built
        elif fit_to_bed and len(section_bed) >= 2:
            cl = fit_to_bed_line(cl, section_bed)
        cl, why = orient_downstream(cl, pts, upstream_point)
        if stations_upstream:      # the stationing grows upstream; flow, sections and sides stay as they are
            cl = cl.reversed()
        if station_point is not None:
            cl.bind_station(station_point[0], station_point[1], station_value)
        else:
            cl.station_shift = float(station_value)
        self.centerline = cl
        self.notes = ["Flow direction " + why] + (["Stationing grows upstream."] if stations_upstream else [])
        if cl is not built and bed_xy:
            fit = bed_distance(cl, bed_xy)
            self.line_fit = fit
            self.notes.append("Bed points from the line: median %.1f m, max %.1f m." %
                              (fit.median, fit.maximum))
            if fit.maximum > max_distance:
                far = max(bed_xy, key=lambda xy: cl.locate(*xy).distance)
                name = next((p.name for p in bed_pts if (p.x, p.y) == far and p.name), "")
                msg = ("Bed points up to %.1f m from the centre line%s (median %.1f m, limit %.1f m) – "
                       "stationing and section direction may be wrong; consider fitting the line to the "
                       "bed points." % (fit.maximum, " (point %s)" % name if name else "", fit.median,
                                        max_distance))
                checks.append(Check("warning", "centerline_distance", msg, far[0], far[1],
                                    value=fit.maximum))
        else:
            self.line_fit = None
        self.checks_by_step["centerline"] = checks
        self.done.add("centerline")
        return cl

    # -- step 3 -----------------------------------------------------------------------
    def run_profiles(self, grouping="auto", pattern=None, max_gap=15.0, min_points=3, tangent_window=5.0,
                     water_in_section=False):
        """Step 3. ``water_in_section``: water level points are part of the section's shape (not only its
        water level)."""
        self._need("centerline")
        self._reset_from("profiles")
        self.water_in_section = bool(water_in_section)
        pts = [p for p in self.survey.points]
        groups, ungrouped = group_profiles(pts, grouping, pattern, max_gap,
                                           min_points, self.profile_attributes())
        # structures and drains stay single points even when their name groups them with a section; a bridge
        # deck measured in a section makes it a bridge (VASP: the section outlines the opening)
        decks = {}
        for gid in list(groups):
            singles = [p for p in groups[gid] if p.point_type in STRUCTURE_TYPES]
            deck = [p for p in singles if p.point_type == "bridge_deck" and p.z is not None]
            if deck:
                decks[gid] = deck
            if singles:
                groups[gid] = [p for p in groups[gid] if p.point_type not in STRUCTURE_TYPES]
                ungrouped.extend(singles)
            if len(groups[gid]) < min_points:
                ungrouped.extend(groups.pop(gid))
        ungrouped.sort(key=lambda p: p.seq)
        self.groups, self.ungrouped = groups, ungrouped
        self.profiles = build_profiles(self.centerline, groups, tangent_window)
        surveyed = len(self.profiles)
        self.bridge_decks = {}
        for pr in self.profiles:
            vasp_bank_tops(pr)
            if pr.id in decks:
                self.bridge_decks[pr.id] = decks[pr.id]
                for p in decks[pr.id]:
                    p.bridge_of = pr.id
        # structures and drains on station (pipes, inflows, bridges, weirs, gauges) – not the other single
        # points (stream-line points, intermediate bed and water levels, notes)
        self.located = locate_points(self.centerline, [p for p in ungrouped if p.point_type in STRUCTURE_TYPES])
        checks = []
        for pr in self.profiles:
            types = {pp.point.point_type for pp in pr.points}
            if "bank_top" not in types:
                checks.append(Check("warning", "no_bank_top", "Section %s has no bank top." % pr.id,
                                    pr.x, pr.y, pr.id))
        checks += marker_checks(self.profiles, ungrouped)
        checks += self._build_drawn()
        x0, y0 = self.centerline.coords[0]
        if not surveyed and bed_only(pts):
            checks.append(Check("info", "bed_only", "Only bed and water level points – no cross-sections are "
                                "built from the survey. They give the centre line and the long profile; draw "
                                "cross-sections on the map to read them from the terrain model.", x0, y0))
            checks += bed_code_hints(pts)
        elif not surveyed and grouping == "none":
            checks.append(Check("info", "no_sections", "No cross-sections are built from the survey (skipped). "
                                "Structures, drains and the long profile are made all the same; cross-sections "
                                "can be drawn on the map.", x0, y0))
        elif not self.profiles:
            checks.append(Check("error", "no_profiles", "No cross-sections found – check the grouping.", x0, y0))
        self.checks_by_step["profiles"] = checks
        self.done.add("profiles")
        return self.profiles

    # -- step 4 -----------------------------------------------------------------------
    def run_terrain(self, terrain_for_profile, settings=None):
        """terrain_for_profile(profile, length) -> terrain(x, y) (see terrain_source.RasterTerrain)."""
        self._need("profiles")
        if not any(not is_drawn(pr) for pr in self.profiles):
            raise ValueError("There are no surveyed cross-sections to extend – skip this step.")
        self._reset_from("terrain")
        st = (settings or self.extension_settings).validate()
        self.extension_settings = st
        checks = []
        for pr in self.profiles:
            if is_drawn(pr):          # read from the terrain model already
                continue
            ext = extend_profile(pr, terrain_for_profile(pr, st.length), st)
            self.extended.append(ext)
            for side, res in ext.sides.items():
                if res.status in ("error", "no_data", "shifted", "from_outer_point"):
                    sev = "warning" if res.status in ("shifted", "from_outer_point") else "error"
                    nx, ny = pr.normal
                    off = res.join_offset or 0.0
                    checks.append(Check(sev, "terrain_" + res.status, "Section %s: %s" % (pr.id, res.message),
                                        pr.x + off * nx, pr.y + off * ny, pr.id, res.dz))
            for c in ext.controls:
                if c.deviation is not None:
                    checks.append(Check("info", "control",
                                        "Section %s: control point %s differs %.2f m from the terrain model."
                                        % (pr.id, c.point.name, c.deviation),
                                        c.point.x, c.point.y, pr.id, c.deviation))
        self.checks_by_step["terrain"] = checks
        self.done.add("terrain")
        return self.extended

    def skip_terrain(self):
        """Step 4 skipped: the sections are used as measured."""
        self._need("profiles")
        self._reset_from("terrain")
        self.terrain_skipped = True
        self.done.add("terrain")

    def skip_profiles(self, tangent_window=5.0):
        """Step 3 skipped (a survey without cross-sections): every point is a single point – structures and
        drains are still located, the bed and water level points give the long profile – and step 4, with
        nothing to extend, is skipped too. Sections drawn on the map are kept."""
        self.run_profiles("none", tangent_window=tangent_window, water_in_section=self.water_in_section)
        self.profiles_skipped = True
        self.skip_terrain()

    def skipped_steps(self):
        out = {"terrain"} if self.terrain_skipped else set()
        if self.profiles_skipped and not self.profiles:     # drawing a section un-skips it
            out.add("profiles")
        return out

    def profile_attributes(self):
        """Code attribute names that carry the section number: the code table's, then the defaults."""
        first = getattr(self.code_table, "profile_attribute", "") or ""
        return tuple([first] if first else []) + tuple(a for a in DEFAULT_PROFILE_ATTRIBUTES if a != first)

    def _need(self, step):
        if step not in self.done:
            raise RuntimeError("Run step '%s' first." % step)

    # -- step 5 -----------------------------------------------------------------------
    def run_structures(self):
        """Structures and drains on station, with bed and water level interpolated from the sections."""
        self._need("profiles")
        self._reset_from("structures")
        self.structures = locate_structures(self.located, self.profiles, self.section_points,
                                            [(s, z) for _n, s, z in self.single_beds()],
                                            [(s, z) for _n, s, z in self.single_water()])
        self._structure_checks()
        self.done.add("structures")
        return self.structures

    def _structure_checks(self):
        """Pipes and manholes as VASP needs them – without the points left out of the VASP file, which get a
        note each instead (to take them in again)."""
        kept = self.vasp_located()
        left = [lp.point for lp in self.located if lp.point.seq in self.excluded]
        self.checks_by_step["structures"] = (
            check_pipe_diameters([lp.point for lp in kept]) + check_manholes(kept)
            + [Check("info", "left_out",
                     "Point %s (code %s) is left out of the VASP file." % (p.name or "?", p.code or "?"),
                     p.x, p.y, seqs=(p.seq,)) for p in left])

    def vasp_located(self):
        """The located single points that go into the VASP file (not the ones the user left out)."""
        return [lp for lp in self.located if lp.point.seq not in self.excluded]

    def exclude(self, seqs, out=True):
        """Leave points out of the VASP file (``out``), or take them in again."""
        if out:
            self.excluded |= set(seqs)
        else:
            self.excluded -= set(seqs)
        if "structures" in self.done:
            self._structure_checks()

    def fill_manhole_diameters(self, mm):
        """Give every manhole without a diameter this one [mm], at its cover (else its bottom); returns how
        many manholes got it."""
        from ..core.vex import manhole_diameter_cm, manhole_groups, manhole_tag
        n = 0
        for g in manhole_groups(self.vasp_located()):
            ends = [lp.point for lp in g if manhole_tag(lp.point) in (400, 401)]
            if ends and not any(manhole_diameter_cm(p) for p in ends):
                target = next((p for p in ends if manhole_tag(p) == 400), ends[0])
                target.set_attribute("Diameter_mm", "%g" % mm)
                n += 1
        if n and "structures" in self.done:
            self._structure_checks()
        return n

    def structure_code_choices(self):
        """The codes to choose from for a structure in step 5: [(code, VASP tag or None, point type,
        description)] – the structure codes of this survey, then (for a survey with VASP codes) the VASP codes
        it does not use yet, else the structure codes of the code table."""
        from ..core import vasp
        # inflows, staff gauges, stream-line break points, pipes and pipe bridges, manholes
        tags = set(range(200, 206)) | {220, 240, 241} | set(range(300, 308)) | set(range(400, 412))
        out, codes_seen, tags_seen = [], set(), set()
        for p in sorted(self.survey.points if self.survey is not None else [], key=lambda p: p.code):
            tag = vasp.tag_for_code(p.code)
            structure = tag in tags if tag is not None else p.point_type in STRUCTURE_TYPES
            if p.code and structure and p.code not in codes_seen:
                codes_seen.add(p.code)
                tags_seen.add(tag)
                out.append((p.code, tag, p.point_type, ""))
        if any(t is not None for t in tags_seen):
            for tag in sorted(vasp.NAMES):
                if tag in tags and tag not in tags_seen and tag in vasp.TAGS:
                    out.append((max(vasp.NAMES[tag], key=len), tag, vasp.TAGS[tag][0], ""))
        else:
            for e in getattr(self.code_table, "entries", []):
                if e.point_type in STRUCTURE_TYPES and e.code not in codes_seen:
                    out.append((e.code, None, e.point_type, e.description))
        return sorted(out, key=lambda c: (c[1] is None, c[1] or 0, c[0]))

    def make_main_lines(self):
        """Every manhole in the VASP file without a main line out (or in) gets one made from the other: the
        same invert and diameter, its description saying it is made. Returns the points made."""
        from ..core import vasp, vex
        from ..core.geometry import locate_points
        from ..core.model import SurveyPoint
        kept = self.vasp_located()
        roles = vex.vasp_roles(kept)
        seq = max(p.seq for p in self.survey.points) + 1
        made = []
        for g in vex.manhole_groups(kept):
            anchor = next((lp for lp in g if vex.manhole_tag(lp.point) in (400, 401)), None)
            tags = {vex.manhole_tag(lp.point) for lp in g}
            main_in = next((lp for lp in g if roles.get(lp.point.seq) == "main_in"), None)
            main_out = next((lp for lp in g if roles.get(lp.point.seq) == "main_out"), None)
            if anchor is None:
                continue
            for src, tag, have, need in ((main_in, 407, "ind", "ud"), (main_out, 404, "ud", "ind")):
                if src is None or tag in tags:
                    continue
                p = src.point
                same = next((lp.point.code for lp in self.located if vex.manhole_tag(lp.point) == tag), "")
                d = vex._diameter_cm(p)
                q = SurveyPoint(seq, "%s-auto" % p.name, p.x, p.y, p.z, code=same or vasp.NAMES[tag][0],
                                description="Autogenereret: samme rørbund og diameter som hovedledning %s (%s)"
                                % (have, p.name),
                                extra={vex.AUTO: p.name, **({"Diameter_mm": "%g" % (d * 10)} if d else {})})
                q.point_type, q.code_known = (self.code_table or codes.standard_table()).classify(q.code)
                if not q.code_known:
                    q.point_type, q.code_known = vasp.classify(q.code)[0], True
                q.manhole_of = anchor.point.seq
                seq += 1
                tags.add(tag)
                made.append(q)
        if made:
            self.survey.points.extend(made)
            self.ungrouped.extend(made)
            new = locate_points(self.centerline, made)
            self.located.extend(new)
            if "structures" in self.done:
                self.structures = sorted(self.structures + locate_structures(
                    new, self.profiles, self.section_points, [(s, z) for _n, s, z in self.single_beds()],
                    [(s, z) for _n, s, z in self.single_water()]),
                                         key=lambda s: s.located.station)
                self._structure_checks()
        return made

    def fill_pipe_diameters(self, mm, which="all"):
        """Give every pipe in the VASP file without a diameter this one [mm]: "culverts" (pipe/culvert inlets
        and outlets), "manhole" (the pipes and drains of manholes) or "all" (also pipe inflows); returns how
        many pipes got it."""
        from ..core.vex import MANHOLE_PIPE_TAGS, _diameter_cm, manhole_tag, needs_diameter, object_spec
        n = 0
        for lp in self.vasp_located():
            p = lp.point
            if not needs_diameter(p) or _diameter_cm(p) is not None:
                continue
            spec = object_spec(p)
            culvert = spec is not None and spec[0] == 2
            in_manhole = manhole_tag(p) in MANHOLE_PIPE_TAGS
            if which == "all" or (which == "culverts" and culvert) or (which == "manhole" and in_manhole):
                p.set_attribute("Diameter_mm", "%g" % mm)
                n += 1
        if n and "structures" in self.done:
            self._structure_checks()
        return n

    def edit_structure(self, seq, what, text):
        """A value typed in step 5 for a single point: "diameter" [mm] (kept as the code attribute
        Diameter_mm, which the VASP file takes it from; empty: none), "code" (the type follows from the code
        table or the VASP code), "z" [m] or "description"."""
        p = next((lp.point for lp in self.located if lp.point.seq == seq), None)
        if p is None:
            raise KeyError(seq)
        text = (text or "").strip()
        if what == "diameter":
            text = text.replace(",", ".")
            if text:
                v = float(text)
                if v <= 0:
                    raise ValueError("The diameter must be more than 0 mm.")
                text = "%g" % v
            p.set_attribute("Diameter_mm", text)
        elif what == "z":
            p.extra.setdefault("edited_from", "%.3f %.3f %s" % (p.x, p.y, "" if p.z is None else "%.3f" % p.z))
            p.z = float(text.replace(",", ".")) if text else None
        elif what == "description":
            p.description = text
        elif what == "code":
            from ..core import vasp
            table = self.code_table or codes.standard_table()
            p.code = text
            p.point_type, p.code_known = table.classify(text, p.description)
            v = vasp.classify(text) if not p.code_known else None
            if v is not None:
                p.point_type, p.code_known = v[0], True
        else:
            raise ValueError(what)
        if "structures" in self.done:
            self._structure_checks()

    # -- sections drawn on the map --------------------------------------------------------
    def _build_drawn(self):
        """The drawn sections on the current centre line, with the surveyed single points on their lines;
        added to the sections (sorted by station). Returns findings for lines that cannot be used."""
        out = []
        for line in self.drawn:
            try:
                pr, ext = drawn_section(self.centerline, line, self.ungrouped)
            except ValueError as e:
                x, y = (line.a[0] + line.b[0]) / 2.0, (line.a[1] + line.b[1]) / 2.0
                out.append(Check("warning", "drawn_unused", "Drawn section %s is not used: %s" % (line.id, e),
                                 x, y, line.id))
                continue
            self.profiles = [p for p in self.profiles if p.id != pr.id] + [pr]
            self.extended = [e for e in self.extended if e.profile.id != pr.id] + [ext]
        self.profiles.sort(key=lambda pr: pr.station)
        return out

    def add_drawn(self, a, b, samples, dhm_version="", snap=2.0, thin_tolerance=0.02):
        """A section drawn from a to b (EPSG:25832) with its terrain-model samples [(x, y, z)]; returns the
        new Profile. The caller runs steps 5–6 again when they had run."""
        self._need("profiles")
        n = 1 + max([int(d.id[1:]) for d in self.drawn if d.id[1:].isdigit()] + [0])
        line = DrawnLine("D%d" % n, tuple(a), tuple(b), list(samples), dhm_version, snap, thin_tolerance)
        pr, _ext = drawn_section(self.centerline, line, self.ungrouped)     # raises when it cannot be used
        self.drawn.append(line)
        self._build_drawn()
        self.checks_by_step["profiles"] = [c for c in self.checks_by_step.get("profiles", [])
                                           if c.kind != "no_profiles"]
        return pr

    def delete_drawn(self, pid):
        self.drawn = [d for d in self.drawn if d.id != pid]
        self.profiles = [p for p in self.profiles if p.id != pid]
        self.extended = [e for e in self.extended if e.profile.id != pid]
        for step in STEPS:
            if step in self.checks_by_step:
                self.checks_by_step[step] = [c for c in self.checks_by_step[step] if c.profile_id != pid]

    def drawn_ids(self):
        return [pr.id for pr in self.profiles if is_drawn(pr)]

    def single_beds(self):
        """Bed points outside every section, on station: [(name, station, z)] – the long profile of a survey
        of bed points only, and VASP's intermediate bed points."""
        if self.centerline is None or "profiles" not in self.done:
            return []
        used = {pp.point.seq for pr in self.profiles for pp in pr.points}
        return [(p.name or "#%d" % (p.seq + 1), self.centerline.locate(p.x, p.y).station, p.z)
                for p in self.ungrouped if p.point_type == "bed" and p.z is not None and p.seq not in used]

    def single_water(self):
        """Water level points outside every section, on station: [(name, station, z)] for the long profile."""
        if self.centerline is None or "profiles" not in self.done:
            return []
        used = {pp.point.seq for pr in self.profiles for pp in pr.points}
        return [(p.name or "#%d" % (p.seq + 1), self.centerline.locate(p.x, p.y).station, p.z)
                for p in self.ungrouped if p.point_type == "water_level" and p.z is not None and p.seq not in used]

    def intermediate_singles(self):
        """Bed and water level points outside every section, without the ones left out: VASP's intermediate
        points (core.vex.intermediate_points)."""
        if "profiles" not in self.done:
            return []
        used = {pp.point.seq for pr in self.profiles for pp in pr.points}
        return [p for p in self.ungrouped if p.point_type in ("bed", "water_level") and p.z is not None
                and p.seq not in used and p.seq not in self.excluded
                and getattr(p, "section_role", "") != "kill"]

    def long_rows(self):
        """The long profile: the sections and the single bed and water level points, in station order."""
        from ..core.export import long_profile
        return long_profile(self.section_data(), self.single_beds(), self.single_water())

    # -- step 6 -----------------------------------------------------------------------
    def run_check(self, settings=None):
        """All data check rules with the given (municipality) limits."""
        self._need("profiles")
        if "structures" not in self.done:
            self.run_structures()
        self.check_settings = settings or self.check_settings
        self.checks_by_step.pop("check", None)
        found = run_checks(self.survey.points, self.profiles, self.section_points, self.extended,
                           self.structures, self.check_settings)
        # the rules replace the quick checks of steps 3–4 (same findings, now with the set limits)
        for step in ("profiles", "terrain"):
            self.checks_by_step[step] = [c for c in self.checks_by_step.get(step, [])
                                         if c.kind not in ("no_bank_top", "terrain_error", "terrain_shifted",
                                                           "terrain_from_outer_point")]
        self.checks_by_step["check"] = found
        self.done.add("check")
        return found

    # -- edits from the profile view (block 10) -------------------------------------------
    def extended_profile(self, pid):
        for e in self.extended:
            if e.profile.id == pid:
                return e
        return None

    def section_points(self, pid):
        """The points shown for a section: the terrain-extended ones when step 4 has run, else the
        measured ones (as ExtPoint), left → right."""
        ext = self.extended_profile(pid)
        if ext is not None:
            pts = ext.points
        else:
            pr = self.profile(pid)
            if pr is None:
                return []
            from ..core.terrain import ExtPoint
            pts = [ExtPoint(pp.offset, pp.point.z, pp.point.x, pp.point.y, "measured", pp.point.point_type,
                            pp.point) for pp in pr.points]
        for e in pts:      # water level points give the water level; in the shape only when chosen so
            e.in_line = self.water_in_section or e.point_type != "water_level"
        return pts

    def _ensure_extended(self, pid):
        """Edits work on ExtPoints: make a terrain-less ExtendedProfile when step 4 has not run."""
        ext = self.extended_profile(pid)
        if ext is None:
            from ..core.terrain import ExtendedProfile
            pr = self.profile(pid)
            if pr is None:
                raise KeyError(pid)
            ext = ExtendedProfile(pr, self.section_points(pid))
            self.extended.append(ext)
        return ext

    def move_point(self, pid, index, offset, z):
        """Move a section point in the profile view (new offset along the section line and elevation).
        A measured point keeps a note of its original position in ``extra``."""
        ext = self._ensure_extended(pid)
        e = ext.points[index]
        pr = ext.profile
        nx, ny = pr.normal
        if e.point is not None:
            p = e.point
            p.extra.setdefault("edited_from", "%.3f %.3f %s" %
                               (p.x, p.y, "" if p.z is None else "%.3f" % p.z))
            p.x, p.y, p.z = pr.x + offset * nx, pr.y + offset * ny, z
            for pp in pr.points:      # the section keeps the new position when step 4 runs again
                if pp.point is p:
                    pp.offset, pp.along = offset, 0.0
                    pp.side = "center" if abs(offset) <= CENTER_TOL else ("right" if offset > 0 else "left")
            pr.points.sort(key=lambda pp: (pp.offset, pp.point.seq))
        e.offset, e.z = offset, z
        e.x, e.y = pr.x + offset * nx, pr.y + offset * ny
        ext.points.sort(key=lambda q: q.offset)
        return ext

    def set_point_code(self, pid, index, code):
        """New survey code for a measured point; its type follows from the code table."""
        ext = self._ensure_extended(pid)
        e = ext.points[index]
        if e.point is None:
            raise ValueError("Only measured points have a code.")
        table = self.code_table or codes.standard_table()
        e.point.code = code
        e.point.extra.pop(BANK_FROM_MARKER, None)
        e.point.point_type, e.point.code_known = table.classify(code)
        e.point_type = e.point.point_type
        return e

    def remove_dhm(self, pid, side):
        """Drop the terrain-model part of one side ("left"/"right") of a section."""
        ext = self._ensure_extended(pid)
        left = side == "left"
        ext.points = [e for e in ext.points if e.source == "measured" or (e.offset < 0) != left]
        res = ext.sides.get(side)
        if res is not None:
            res.status = "removed"
            res.message = "Terrain-model part removed by the user."
        self.checks_by_step["terrain"] = [c for c in self.checks_by_step.get("terrain", [])
                                          if not (c.profile_id == pid and c.kind.startswith("terrain_")
                                                  and ((c.x - ext.profile.x) * ext.profile.normal[0]
                                                       + (c.y - ext.profile.y) * ext.profile.normal[1] < 0)
                                                  == left)]
        return ext

    def section_data(self):
        """The sections as ``core.export.SectionData`` (for the long profile and the exports)."""
        from ..core.export import SectionData
        out = []
        for pr in self.profiles:
            ext = self.extended_profile(pr.id)
            nx, ny = pr.normal
            deck = [((p.x - pr.x) * nx + (p.y - pr.y) * ny, p.z) for p in self.bridge_decks.get(pr.id, [])]
            out.append(SectionData(pr.id, pr.station, pr.x, pr.y, pr.normal, self.section_points(pr.id),
                                   ext.status if ext is not None else "", deck))
        return out

    def water_level(self, pid):
        """(z, left offset, right offset) of the water surface in a section, or None."""
        ws = [e for e in self.section_points(pid) if e.point_type == "water_level" and e.z is not None]
        if not ws:
            return None
        return (sum(e.z for e in ws) / len(ws), min(e.offset for e in ws), max(e.offset for e in ws))

    def profile(self, pid):
        for pr in self.profiles:
            if pr.id == pid:
                return pr
        return None
