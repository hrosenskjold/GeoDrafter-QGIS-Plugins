# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Stream geometry: centre line, stationing and cross-sections (pure Python).

Conventions (as in the municipal specifications):

* The centre line runs **downstream**; station grows downstream, in metres,
  with station 0 (or any value) bound to a chosen fixed point.
* Offsets are signed across the stream: **right is positive, left negative,
  looking downstream**.
* A cross-section line is perpendicular to the centre line at the section's
  station. The centre line direction there is the chord from ``station − w`` to
  ``station + w`` (``w`` = ``tangent_window``, default 5 m), so a section in a
  bend gets the bisector direction instead of jumping between two segments.

Each surveyed point of a section gets the section's station, its signed offset
along the section line and its distance from the section line (positive
downstream), which the data check uses for "point far from the section line".
"""

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from .model import SurveyPoint

DEFAULT_TANGENT_WINDOW = 5.0
DEFAULT_NAME_PATTERN = r"^(?P<profile>.*?\d+)[-_./ ](?P<point>\d+)$"   # P12-03, 12.3, P7_10
DEFAULT_DESCRIPTION_PATTERN = r"(?i)\b(?:p|profil|profile|tv)\s*\.?\s*(?P<profile>\d+)\b"
DEFAULT_PROFILE_ATTRIBUTES = ("Profil", "Profile")
SECTION_TYPES = ("bed", "bank_top", "bank_toe", "water_level", "terrain", "knick")


def _attr_profile(p, names):
    for n in names:
        v = p.attribute(n) if n else ""
        if v:
            try:
                f = float(v.replace(",", "."))
                return str(int(f)) if f == int(f) else v
            except ValueError:
                return v
    return ""


CENTER_TOL = 0.005


class GeometryError(ValueError):
    pass


def _dist(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


@dataclass
class Location:
    station: float        # including the station binding
    offset: float         # signed, right of downstream positive
    x: float              # foot point on the centre line
    y: float
    segment: int
    distance: float       # absolute distance to the centre line


class Centerline:
    """A polyline in survey coordinates, oriented downstream – or upstream with ``upstream`` (the
    stationing then grows upstream). The station follows the line; directions and offsets are always
    taken looking downstream, so sections, sides and left/right keep their meaning."""

    def __init__(self, coords: Sequence[Tuple[float, float]], station_shift=0.0, source="", upstream=False):
        pts = []
        for c in coords:
            c = (float(c[0]), float(c[1]))
            if not pts or _dist(pts[-1], c) > 1e-9:
                pts.append(c)
        if len(pts) < 2:
            raise GeometryError("A centre line needs at least two distinct vertices")
        self.coords = pts
        self.cum = [0.0]
        for a, b in zip(pts, pts[1:]):
            self.cum.append(self.cum[-1] + _dist(a, b))
        self.station_shift = float(station_shift)
        self.source = source
        self.upstream = bool(upstream)

    # -- basic --------------------------------------------------------------------
    @property
    def length(self):
        return self.cum[-1]

    def reversed(self):
        """The same line drawn the other way (stationing runs the other way, flow stays)."""
        return Centerline(list(reversed(self.coords)), self.station_shift, self.source, not self.upstream)

    def bind_station(self, x, y, station=0.0):
        """Set the stationing so the point on the line nearest (x, y) has ``station``."""
        loc = self.locate(x, y, raw=True)
        self.station_shift = float(station) - loc.station
        return self

    def raw(self, station):
        return station - self.station_shift

    def point_at(self, station):
        """(x, y) at a station (clamped to the line)."""
        s = min(max(self.raw(station), 0.0), self.length)
        i = self._segment_at(s)
        a, b = self.coords[i], self.coords[i + 1]
        seg = self.cum[i + 1] - self.cum[i]
        t = 0.0 if seg == 0 else (s - self.cum[i]) / seg
        return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))

    def _segment_at(self, s):
        for i in range(len(self.coords) - 1):
            if s <= self.cum[i + 1]:
                return i
        return len(self.coords) - 2

    def tangent_at(self, station, window=DEFAULT_TANGENT_WINDOW):
        """Unit downstream direction at a station (chord over ±window)."""
        t = self._line_direction(station, window)
        return (-t[0], -t[1]) if self.upstream else t

    def _line_direction(self, station, window):
        s = self.raw(station)
        if window and window > 0:
            lo, hi = max(s - window, 0.0), min(s + window, self.length)
            a, b = self.point_at(lo + self.station_shift), self.point_at(hi + self.station_shift)
            d = _dist(a, b)
            if d > 1e-9:
                return ((b[0] - a[0]) / d, (b[1] - a[1]) / d)
        i = self._segment_at(min(max(s, 0.0), self.length))
        a, b = self.coords[i], self.coords[i + 1]
        d = _dist(a, b)
        return ((b[0] - a[0]) / d, (b[1] - a[1]) / d)

    @staticmethod
    def right_normal(tangent):
        """Unit vector to the right of a downstream direction."""
        return (tangent[1], -tangent[0])

    def locate(self, x, y, raw=False):
        """Nearest point on the line: station, signed offset (right +), foot point."""
        best = None
        for i, (a, b) in enumerate(zip(self.coords, self.coords[1:])):
            dx, dy = b[0] - a[0], b[1] - a[1]
            seg2 = dx * dx + dy * dy
            t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / seg2))
            fx, fy = a[0] + t * dx, a[1] + t * dy
            d = math.hypot(x - fx, y - fy)
            if best is None or d < best[0] - 1e-12:
                seg = math.sqrt(seg2)
                # side from the segment's own direction (right = negative cross product)
                cross = dx * (y - a[1]) - dy * (x - a[0])
                best = (d, i, fx, fy, self.cum[i] + t * seg, -math.copysign(d, cross) if d > 0 else 0.0)
        d, i, fx, fy, s, off = best
        if self.upstream:       # offsets are right of downstream also when the line runs upstream
            off = -off
        return Location(s + (0.0 if raw else self.station_shift), off, fx, fy, i, d)

    def intersect(self, p, direction):
        """Raw stations where the infinite line through p with ``direction`` crosses the centre line."""
        out = []
        ux, uy = direction
        for i, (a, b) in enumerate(zip(self.coords, self.coords[1:])):
            vx, vy = b[0] - a[0], b[1] - a[1]
            den = ux * vy - uy * vx
            if abs(den) < 1e-12:
                continue
            wx, wy = a[0] - p[0], a[1] - p[1]
            t_seg = (wx * uy - wy * ux) / den      # along segment, 0..1
            if -1e-9 <= t_seg <= 1 + 1e-9:
                s = self.cum[i] + max(0.0, min(1.0, t_seg)) * math.hypot(vx, vy)
                if not out or abs(out[-1] - s) > 1e-6:
                    out.append(s)
        return out


# -- orientation and building -------------------------------------------------------

def _bed_like(p):
    return p.point_type in ("bed", "knick") and p.z is not None


def stream_points(points):
    """The points that lie in the stream, for a centre line without sections: (what they are, [points]) –
    the bed (and knick) points, else the water level points, else VASP's stream-line points (pipes,
    manholes). A ditch surveyed as water level plus a point coded 'other' has no bed points, but its water
    level points lie in the stream all the same."""
    for what, test in (("bed points", _bed_like),
                       ("water level points", lambda p: p.point_type == "water_level" and p.z is not None),
                       ("stream-line points", lambda p: getattr(p, "section_role", "") == "centerline")):
        found = [p for p in points if test(p)]
        if len(found) >= 2:
            return what, found
    return "", []


def bed_trend(centerline, points):
    """Least-squares fall of bed elevations per metre of station (positive = falls downstream); the water
    level points decide when there are no bed points."""
    data = [(centerline.locate(p.x, p.y, raw=True).station, p.z) for p in points if _bed_like(p)]
    if len(data) < 2:
        data = [(centerline.locate(p.x, p.y, raw=True).station, p.z) for p in points
                if p.point_type == "water_level" and p.z is not None]
    if len(data) < 2:
        return None
    n = len(data)
    ms = sum(d[0] for d in data) / n
    mz = sum(d[1] for d in data) / n
    sxx = sum((d[0] - ms) ** 2 for d in data)
    if sxx < 1e-9:
        return None
    return -sum((d[0] - ms) * (d[1] - mz) for d in data) / sxx


def _downstream(centerline):
    """The line drawn the other way, as a line that runs downstream."""
    return Centerline(list(reversed(centerline.coords)), centerline.station_shift, centerline.source)


def orient_downstream(centerline, points=None, upstream_point=None):
    """The centre line pointing downstream.

    ``upstream_point`` (x, y) wins when given: the line's end nearest it is the
    start. Otherwise the bed (and knick) elevations decide: the bed must fall
    along the line. Returns (centerline, reason).
    """
    if upstream_point is not None:
        a, b = centerline.coords[0], centerline.coords[-1]
        if _dist(upstream_point, b) < _dist(upstream_point, a):
            return _downstream(centerline), "reversed: upstream point is nearer the end"
        return centerline, "kept: upstream point is nearer the start"
    fall = bed_trend(centerline, points or [])
    if fall is None:
        return centerline, "kept: too few bed points to tell the flow direction"
    if fall < 0:
        return _downstream(centerline), "reversed: bed rises along the line (%.2f ‰)" % (-fall * 1000)
    return centerline, "kept: bed falls along the line (%.2f ‰)" % (fall * 1000)


def centerline_from_points(groups, ungrouped=()):
    """Build a centre line from the surveyed sections.

    One vertex per section in survey order: the lowest bed point, else the lowest
    knick point, else the middle between the outermost bank tops. With no
    sections, the bed/knick points in survey order are used. For a VASPGPS survey
    the section mid points and the stream-line points (break points, bed points,
    pipes, manholes) are joined, as VASPGPS does; the stream-line points are put
    where they lie along the line through the sections (a crew often measures
    them after the sections around a bridge, so survey order would zig-zag).
    """
    verts = []
    vasp_style = any(marker_axis(pts) is not None for pts in groups.values())
    for pts in groups.values():
        v = marker_midpoint(pts) if vasp_style and marker_axis(pts) is not None else _section_vertex(pts)
        if v is not None:
            verts.append((min(p.seq for p in pts), v))
    verts.sort()
    coords = [v for _s, v in verts]
    if len(coords) >= 3:
        # a survey made in several stretches or on several days is not in stream order: then the
        # vertices are chained by nearest neighbour, which gives the shorter (non zig-zag) line
        chained = _chain(coords)
        if _length(chained) < 0.8 * _length(coords):
            coords = chained
    if vasp_style:   # VASPGPS: break points, bed points, pipes and manholes join the stream line too
        extra = [p for p in sorted(ungrouped, key=lambda p: p.seq)
                 if getattr(p, "section_role", "") == "centerline"]
        if len(coords) >= 2:
            keyed = [(_along_polyline(coords, c), i, c) for i, c in enumerate(coords)]
            keyed += [(_along_polyline(coords, (p.x, p.y)), len(coords) + i, (p.x, p.y))
                      for i, p in enumerate(extra)]
            coords = [c for _a, _i, c in sorted(keyed)]
        else:
            coords += [(p.x, p.y) for p in extra]
    if len(coords) < 2:
        # no sections (a survey of bed points only): the points in the stream (see stream_points), chained
        # like the sections when the survey order zig-zags
        what, pts = stream_points(sorted(list(ungrouped) + [q for g in groups.values() for q in g],
                                         key=lambda p: p.seq))
        coords = [(p.x, p.y) for p in pts]
        if len(coords) >= 3:
            chained = _chain(coords)
            if _length(chained) < 0.8 * _length(coords):
                coords = chained
        return Centerline(coords, source="surveyed %s" % (what or "bed points"))
    return Centerline(coords, source="surveyed sections")


def _length(coords):
    return sum(_dist(a, b) for a, b in zip(coords, coords[1:]))


def _along_polyline(coords, xy):
    """Distance along ``coords`` of the nearest point to ``xy``; before the start and after the end the
    first and last segments are extended (negative / beyond the length)."""
    best, at, cum = None, 0.0, 0.0
    last = len(coords) - 2
    for i, (a, b) in enumerate(zip(coords, coords[1:])):
        dx, dy = b[0] - a[0], b[1] - a[1]
        seg = math.hypot(dx, dy)
        t = ((xy[0] - a[0]) * dx + (xy[1] - a[1]) * dy) / (seg * seg) if seg > 0 else 0.0
        tc = min(max(t, 0.0), 1.0)
        d = _dist((a[0] + tc * dx, a[1] + tc * dy), xy)
        if best is None or d < best:
            tt = t if (i == 0 and t < 0) or (i == last and t > 1) else tc
            best, at = d, cum + tt * seg
        cum += seg
    return at


def _chain(coords):
    """Vertices ordered by nearest neighbour, starting at the one farthest from their centre."""
    cx = sum(c[0] for c in coords) / len(coords)
    cy = sum(c[1] for c in coords) / len(coords)
    rest = list(coords)
    cur = max(rest, key=lambda c: _dist(c, (cx, cy)))
    rest.remove(cur)
    out = [cur]
    while rest:
        cur = min(rest, key=lambda c: _dist(c, out[-1]))
        rest.remove(cur)
        out.append(cur)
    return out


def _section_vertex(pts):
    for kind in ("bed", "knick"):
        cand = [p for p in pts if p.point_type == kind and p.z is not None]
        if cand:
            p = min(cand, key=lambda q: (q.z, q.seq))
            return (p.x, p.y)
    banks = [p for p in pts if p.point_type == "bank_top"]
    if len(banks) >= 2:
        a, b = max(((p, q) for p in banks for q in banks), key=lambda pq: _dist((pq[0].x, pq[0].y),
                                                                                (pq[1].x, pq[1].y)))
        return ((a.x + b.x) / 2.0, (a.y + b.y) / 2.0)
    return None


# -- grouping into cross-sections -------------------------------------------------------

# VASPGPS surveys: the codes say where a section starts and ends, the geometry says which points belong
# to it. Crews often measure the bank points of several sections first and the bed later (bridges), or
# finish one section inside the next, so survey order alone joins the wrong points.
MARKER_GAP = 4.0          # a longer jump between consecutive points ends a run
MARKER_TOLERANCE = 1.0    # a run joins a section when it lies this close to the section line …
MARKER_WIDENING = 0.03    # … plus this much per metre beyond the section's ends …
MARKER_REACH = 40.0       # … and within this distance of the section's points
MARKER_MIN_SPREAD = 2.0   # a run without a mid-stream point is a section of its own only this long
MARKER_MIN_LINE = 1.5     # a run must be this long to have a line other runs can join


def _role(p):
    return getattr(p, "section_role", "")


def vasp_section_point(p):
    """In a VASPGPS survey only section codes (VASP tags 100–199) make sections; intermediate points
    (2xx: bed points, fixed bed, gauges, inflows …), pipes and manholes are elements of their own, also
    when they are measured inside a section. Codes that are no VASP codes count as section points."""
    from . import vasp
    tag = vasp.tag_for_code(p.code)
    return tag is None or 100 <= tag < 200


def _spread(pts):
    return max((_dist((a.x, a.y), (b.x, b.y)) for a in pts for b in pts), default=0.0)


def _split_mids(run):
    """A run with several mid-stream points is several sections: cut at the longest step between them."""
    mids = [i for i, p in enumerate(run) if _role(p) == "section_mid"]
    if len(mids) < 2:
        return [run]
    k = max(range(mids[0] + 1, mids[1] + 1),
            key=lambda i: _dist((run[i - 1].x, run[i - 1].y), (run[i].x, run[i].y)))
    return _split_mids(run[:k]) + _split_mids(run[k:])


def _split_turn(run, min_part=3, min_length=1.5, offset=0.4):
    """A run that crosses the stream and comes back on a parallel line (two sections in one go, e.g. both
    faces of a bridge) is cut where it turns."""
    if len(run) < 2 * min_part:
        return [run]
    c, u = _principal_axis(run)
    if u is None:
        return [run]
    t = [(p.x - c[0]) * u[0] + (p.y - c[1]) * u[1] for p in run]
    for k in (max(range(len(t)), key=t.__getitem__), min(range(len(t)), key=t.__getitem__)):
        a, b = run[:k + 1], run[k + 1:]
        if len(a) < min_part or len(b) < min_part or _spread(a) < min_length or _spread(b) < min_length:
            continue
        ca, ua = _principal_axis(a)
        if ua is not None and sum(abs((p.x - ca[0]) * ua[1] - (p.y - ca[1]) * ua[0]) for p in b) / len(b) > offset:
            return [a] + _split_turn(b)
    return [run]


def _marker_runs(pts):
    """Section points in survey order cut into runs: a start code begins a run, an end code closes it, a
    long jump cuts it; KILL drops the section being measured – everything since its start code, also the
    runs a long jump has cut off it. Returns (runs, dropped points)."""
    runs, cur, dropped = [], [], []
    open_from = None          # index in runs of the first run of the section being measured (start code seen)
    for p in pts:
        role = _role(p)
        if role == "kill":
            if open_from is not None:
                dropped += [q for r in runs[open_from:] for q in r]
                del runs[open_from:]
            dropped += cur + [p]
            cur = []
            open_from = None
            continue
        if role == "centerline" or p.point_type not in SECTION_TYPES or not vasp_section_point(p):
            continue
        if cur and (role == "section_start" or _dist((cur[-1].x, cur[-1].y), (p.x, p.y)) > MARKER_GAP):
            runs.append(cur)
            cur = []
        if role == "section_start":
            open_from = len(runs)
        cur.append(p)
        if role == "section_end":
            runs.append(cur)
            cur = []
            open_from = None
    if cur:
        runs.append(cur)
    return [piece for r in runs for part in _split_mids(r) for piece in _split_turn(part)], dropped


class _MarkerSection:
    def __init__(self, pts):
        self.pts = list(pts)
        self.refit()

    def refit(self):
        self.c, self.u = _principal_axis(self.pts)
        self.mid = any(_role(p) == "section_mid" for p in self.pts)
        self.spread = _spread(self.pts)
        if self.u is not None:
            al = [self.along(p) for p in self.pts]
            self.lo, self.hi = min(al), max(al)

    def along(self, p):
        return (p.x - self.c[0]) * self.u[0] + (p.y - self.c[1]) * self.u[1]

    def fit(self, run):
        """How far the run lies from the section line, relative to the allowed distance (≤ 1 joins)."""
        if self.u is None or min(_dist((p.x, p.y), (q.x, q.y)) for p in run for q in self.pts) > MARKER_REACH:
            return None
        worst = 0.0
        for p in run:
            a = self.along(p)
            lateral = abs((p.x - self.c[0]) * self.u[1] - (p.y - self.c[1]) * self.u[0])
            worst = max(worst, lateral / (MARKER_TOLERANCE + MARKER_WIDENING * max(0.0, self.lo - a, a - self.hi)))
        return worst


def _group_markers(pts, min_points):
    """VASPGPS sections: the runs are joined pairwise, best fit first, while one lies on the other's line
    (a section has at most one mid-stream point; only a run long enough to have a line takes others).
    Joined runs with a mid-stream point, or long enough, are the sections."""
    runs, dropped = _marker_runs(pts)
    clusters = [_MarkerSection(r) for r in runs]

    def score(a, b):
        if a.mid and b.mid:
            return None
        fits = [host.fit(guest.pts) for host, guest in ((a, b), (b, a)) if host.spread >= MARKER_MIN_LINE]
        fits = [f for f in fits if f is not None and f <= 1.0]
        return min(fits) if fits else None

    scores = {}
    for i, a in enumerate(clusters):
        for b in clusters[i + 1:]:
            f = score(a, b)
            if f is not None:
                scores[(id(a), id(b))] = (f, a, b)
    while scores:
        _f, a, b = min(scores.values(), key=lambda v: v[0])
        a.pts.extend(b.pts)
        a.refit()
        clusters.remove(b)
        scores = {k: v for k, v in scores.items() if v[1] not in (a, b) and v[2] not in (a, b)}
        for c in clusters:
            if c is not a:
                f = score(a, c)
                if f is not None:
                    scores[(id(a), id(c))] = (f, a, c)
    sections = [c for c in clusters if len(c.pts) >= min_points and (c.mid or c.spread >= MARKER_MIN_SPREAD)]
    groups = {}
    for s in sorted(sections, key=lambda s: min(p.seq for p in s.pts)):
        groups["%d" % (len(groups) + 1)] = sorted(s.pts, key=lambda p: p.seq)
    taken = {id(p) for s in sections for p in s.pts} | {id(p) for p in dropped}
    return groups, [p for p in pts if id(p) not in taken]


BED_ONLY_TYPES = ("bed", "water_level")


def bed_only(points):
    """True when the survey's section points are only bed and water level points (a ditch surveyed along
    its bed): nothing measures across the stream, so there are no cross-sections to build."""
    types = {p.point_type for p in points if p.point_type in SECTION_TYPES}
    return bool(types) and types <= set(BED_ONLY_TYPES)


def group_profiles(points: List[SurveyPoint], method="auto", pattern=None, max_gap=15.0, min_points=3,
                   attributes=DEFAULT_PROFILE_ATTRIBUTES):
    """Group points into cross-sections.

    method:
      "attribute"   – section number from a code attribute of the export (``attributes``,
                      default "Profil"/"Profile", as in the Emlid code library)
      "name"        – section id from the point name (default pattern: "P12-03" → "P12")
      "description" – section id from the description ("P12", "Profil 12" → "12")
      "markers"     – by start/end codes and geometry (VASP: start and end codes bound a
                      section, the points on its line across the stream belong to it, also
                      when they were measured out of order)
      "none"        – no sections: every point is a single point (a survey of bed points only;
                      sections can be drawn on the map, see ``drawn.py``)
      "auto"        – "attribute" when most section points carry it, else "markers" when the
                      survey has start and end codes, else "none" when the section points are
                      only bed and water level points, else "name" when
                      most names match, else by survey order: a new
                      section starts where the jump to the next point exceeds
                      ``max_gap`` metres.
    Points of types that are never part of a section on their own (structures,
    drains) stay in a section when they belong to it by name. Groups with fewer
    than ``min_points`` points are returned as ungrouped, and so are groups by
    survey order with only bed and water level points (bed points along the
    stream, not a section across it).
    Returns (groups {id: [points in survey order]}, ungrouped [points]).
    """
    pts = sorted(points, key=lambda p: p.seq)
    attributes = [a for a in (attributes or ()) if a]
    if method == "auto":
        section_pts = [p for p in pts if p.point_type in SECTION_TYPES] or pts
        with_attr = sum(1 for p in section_pts if _attr_profile(p, attributes))
        rx = re.compile(pattern or DEFAULT_NAME_PATTERN)
        matched = sum(1 for p in pts if rx.match(p.name or ""))
        starts = sum(1 for p in pts if getattr(p, "section_role", "") == "section_start")
        ends = sum(1 for p in pts if getattr(p, "section_role", "") == "section_end")
        if attributes and section_pts and with_attr >= 0.6 * len(section_pts):
            method = "attribute"
        elif starts >= 1 and ends >= 1:
            method = "markers"
        elif bed_only(pts):
            method = "none"
        else:
            method = "name" if pts and matched >= 0.6 * len(pts) else "order"
    groups: Dict[str, List[SurveyPoint]] = {}
    ungrouped: List[SurveyPoint] = []
    if method == "attribute":
        for p in pts:
            v = _attr_profile(p, attributes)
            if v:
                groups.setdefault(v, []).append(p)
            else:
                ungrouped.append(p)
    elif method in ("name", "description"):
        default = DEFAULT_NAME_PATTERN if method == "name" else DEFAULT_DESCRIPTION_PATTERN
        rx = re.compile(pattern or default)
        for p in pts:
            m = rx.match(p.name or "") if method == "name" else rx.search(p.description or "")
            if m:
                groups.setdefault(m.group("profile"), []).append(p)
            else:
                ungrouped.append(p)
    elif method == "markers":
        # VASPGPS: start and end codes bound a section, gauges, inflows and other single points are
        # separate elements, KILL cancels the run being measured; which points form a section is decided
        # by the geometry (see _group_markers)
        groups, ungrouped = _group_markers(pts, min_points)
    elif method == "order":
        current: List[SurveyPoint] = []
        n = 0
        for p in pts:
            if current and _dist((current[-1].x, current[-1].y), (p.x, p.y)) > max_gap:
                n += 1
                groups["%d" % n] = current
                current = []
            current.append(p)
        if current:
            groups["%d" % (n + 1)] = current
        for k in [k for k, v in groups.items()
                  if all(p.point_type in BED_ONLY_TYPES for p in v if p.point_type in SECTION_TYPES)]:
            ungrouped.extend(groups.pop(k))
    elif method == "none":
        ungrouped = list(pts)
    else:
        raise ValueError("Unknown grouping method '%s'" % method)
    for k in [k for k, v in groups.items() if len(v) < min_points]:
        ungrouped.extend(groups.pop(k))
    ungrouped.sort(key=lambda p: p.seq)
    if method in ("order", "markers"):   # renumber 1..n after dropping small groups
        groups = {"%d" % (i + 1): v for i, v in enumerate(groups.values())}
    return groups, ungrouped


# -- cross-sections ---------------------------------------------------------------------

@dataclass
class ProfilePoint:
    point: SurveyPoint
    station: float         # the section's station
    offset: float          # along the section line, right of downstream positive
    along: float           # distance from the section line, positive downstream
    side: str              # "left", "right" or "center"

    @property
    def z(self):
        return self.point.z


@dataclass
class Profile:
    id: str
    station: float
    x: float                       # where the section line crosses the centre line
    y: float
    tangent: Tuple[float, float]   # downstream direction there
    points: List[ProfilePoint] = field(default_factory=list)   # sorted left → right
    note: str = ""

    @property
    def normal(self):
        return Centerline.right_normal(self.tangent)

    def line(self, extra=0.0):
        """Section line end points (left, right) covering the points plus ``extra`` metres."""
        if self.points:
            lo, hi = self.points[0].offset - extra, self.points[-1].offset + extra
        else:
            lo, hi = -extra, extra
        nx, ny = self.normal
        return ((self.x + lo * nx, self.y + lo * ny), (self.x + hi * nx, self.y + hi * ny))

    def max_along(self):
        return max((abs(pp.along) for pp in self.points), default=0.0)


def _principal_axis(pts):
    n = len(pts)
    mx = sum(p.x for p in pts) / n
    my = sum(p.y for p in pts) / n
    sxx = sum((p.x - mx) ** 2 for p in pts)
    syy = sum((p.y - my) ** 2 for p in pts)
    sxy = sum((p.x - mx) * (p.y - my) for p in pts)
    if sxx + syy < 1e-12:
        return (mx, my), None
    ang = 0.5 * math.atan2(2 * sxy, sxx - syy)
    return (mx, my), (math.cos(ang), math.sin(ang))


def marker_axis(pts):
    """VASPGPS section line: through the two edge marks, otherwise from the start to the end point.
    Returns (point, unit direction) or None when the section has no start/end codes."""
    roles = [getattr(p, "section_role", "") for p in pts]
    if "section_start" not in roles:
        return None
    edges = [p for p in pts if getattr(p, "section_role", "") == "edge"]
    if len(edges) >= 2:
        a, b = edges[0], edges[-1]
    else:
        a = pts[0]
        ends = [p for p in pts if getattr(p, "section_role", "") == "section_end"]
        b = ends[-1] if ends else pts[-1]
    dx, dy = b.x - a.x, b.y - a.y
    d = math.hypot(dx, dy)
    if d < 1e-6:
        return None
    return (a.x, a.y), (dx / d, dy / d)


def marker_midpoint(pts):
    """VASPGPS section mid point: the mid-stream point, else between the edge marks, else between start
    and end."""
    mids = [p for p in pts if getattr(p, "section_role", "") == "section_mid"]
    if mids:
        return (mids[0].x, mids[0].y)
    edges = [p for p in pts if getattr(p, "section_role", "") == "edge"]
    if len(edges) >= 2:
        return ((edges[0].x + edges[-1].x) / 2.0, (edges[0].y + edges[-1].y) / 2.0)
    starts = [p for p in pts if getattr(p, "section_role", "") == "section_start"]
    ends = [p for p in pts if getattr(p, "section_role", "") == "section_end"]
    a = starts[0] if starts else pts[0]
    b = ends[-1] if ends else pts[-1]
    return ((a.x + b.x) / 2.0, (a.y + b.y) / 2.0)


def section_station(centerline, pts):
    """Raw station where a section crosses the centre line.

    The points' best-fit line is intersected with the centre line (the crossing
    nearest the points' centre); with no crossing, the centre is projected.
    """
    c, axis = _principal_axis(pts)
    if axis is not None and len(pts) >= 2:
        hits = centerline.intersect(c, axis)
        if hits:
            ref = centerline.locate(c[0], c[1], raw=True).station
            return min(hits, key=lambda s: abs(s - ref)), "crossing"
    return centerline.locate(c[0], c[1], raw=True).station, "projected"


def build_profile(centerline, pid, pts, tangent_window=DEFAULT_TANGENT_WINDOW, station=None):
    """One cross-section from its points. ``station`` (with binding) overrides the computed one.

    The section line is perpendicular to the centre line – except for sections measured with start/end
    codes (VASPGPS), whose line follows the edge marks or start → end as VASPGPS does, so a section
    measured at an angle keeps its true widths."""
    axis = marker_axis(pts)
    if station is None:
        how = None
        if axis is not None:
            c, u = axis
            hits = centerline.intersect(c, u)
            if hits:
                mx, my = marker_midpoint(pts)
                ref = centerline.locate(mx, my, raw=True).station
                station = min(hits, key=lambda h: abs(h - ref)) + centerline.station_shift
                how = "section line"
        if how is None:
            raw, how = section_station(centerline, pts)
            station = raw + centerline.station_shift
    else:
        how = "given"
    cx, cy = centerline.point_at(station)
    t = centerline.tangent_at(station, tangent_window)
    if axis is not None:
        u = axis[1]
        t2 = (-u[1], u[0])                       # perpendicular to the section line …
        if t2[0] * t[0] + t2[1] * t[1] < 0:      # … pointing downstream
            t2 = (-t2[0], -t2[1])
        t = t2
    nx, ny = Centerline.right_normal(t)
    out = []
    for p in pts:
        dx, dy = p.x - cx, p.y - cy
        off = dx * nx + dy * ny
        along = dx * t[0] + dy * t[1]
        side = "center" if abs(off) <= CENTER_TOL else ("right" if off > 0 else "left")
        out.append(ProfilePoint(p, station, off, along, side))
    out.sort(key=lambda pp: (pp.offset, pp.point.seq))
    return Profile(str(pid), station, cx, cy, t, out, note=how)


def build_profiles(centerline, groups, tangent_window=DEFAULT_TANGENT_WINDOW):
    """All sections, sorted by station (downstream)."""
    profs = [build_profile(centerline, pid, pts, tangent_window) for pid, pts in groups.items() if pts]
    profs.sort(key=lambda pr: pr.station)
    return profs


@dataclass
class LocatedPoint:
    point: SurveyPoint
    station: float
    offset: float
    distance: float


def locate_points(centerline, points):
    """Station and signed offset of single points (structures, drains …)."""
    out = []
    for p in points:
        loc = centerline.locate(p.x, p.y)
        out.append(LocatedPoint(p, loc.station, loc.offset, loc.distance))
    return out


def profile_spacing(profiles):
    """[(from id, to id, distance in station)] between consecutive sections."""
    return [(a.id, b.id, b.station - a.station) for a, b in zip(profiles, profiles[1:])]


def survey_geometry(points, centerline_coords=None, grouping="auto", pattern=None, max_gap=15.0,
                    min_points=3, upstream_point=None, station_point=None, station_value=0.0,
                    tangent_window=DEFAULT_TANGENT_WINDOW, attributes=DEFAULT_PROFILE_ATTRIBUTES):
    """Whole step 2–3 in one call; returns a dict with centerline, profiles, located points, notes.

    centerline_coords: an existing centre line (GeoDanmark, regulation line) or None to build it.
    station_point: (x, y) the station binding refers to; default the start of the line.
    """
    groups, ungrouped = group_profiles(points, grouping, pattern, max_gap, min_points, attributes)
    notes = []
    if centerline_coords is not None:
        cl = Centerline(centerline_coords, source="given line")
    else:
        cl = centerline_from_points(groups, ungrouped)
    cl, why = orient_downstream(cl, points, upstream_point)
    notes.append("Flow direction " + why)
    if station_point is not None:
        cl.bind_station(station_point[0], station_point[1], station_value)
    else:
        cl.station_shift = float(station_value)
    profiles = build_profiles(cl, groups, tangent_window)
    return {"centerline": cl, "profiles": profiles, "groups": groups,
            "located": locate_points(cl, ungrouped), "notes": notes}


__all__ = ["Centerline", "Location", "Profile", "ProfilePoint", "LocatedPoint", "GeometryError",
           "group_profiles", "build_profile", "build_profiles", "centerline_from_points",
           "orient_downstream", "bed_trend", "locate_points", "profile_spacing", "survey_geometry",
           "section_station", "bed_only"]
