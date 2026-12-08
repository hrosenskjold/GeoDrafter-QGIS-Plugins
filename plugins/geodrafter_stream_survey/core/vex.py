# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""VASP exchange files (``.vex``): read and write (pure Python).

A ``.vex`` file is what VASPGPS writes for VASP and what VASP exports: one stream
reach with its stream line and its cross-sections. The layout below is our own
reading of example files (file formats are not protected; written here for
interoperability). All numbers are little-endian; strings are Delphi short
strings (a length byte, then cp1252 text) in fixed-size buffers.

  header        0x950 bytes: names, dates, a GUID, the reach length …
  stream line   int32 n, then n × (x, y, station, dz) doubles; station from 0 at
                the first vertex, dz is a height-system difference (DVR90 − DNN)
                per vertex, written as 0 here (heights are taken as they are)
  reach         int32 ×5, string[100] title, int32 length + text (notes), 381
                bytes with the source, a GUID, dates and the station range
  objects       int32 count, then per object a 404-byte record (marker 882612,
                type: 0 cross-section, 1 point, 2 / 4 other); a cross-section
                is followed by int32 334, int32 n and n × (distance [m],
                elevation [cm], unused, int32 edge mark, int32 0)

A cross-section lies on the stream line at its station (x, y = the crossing);
its points are measured from the first point (left bank, looking downstream),
elevations in centimetres, the two edge marks (bank tops) flagged. +248 is the
kind of section: 1 an ordinary one, 8 a bridge (its points outline the opening
up to the underside of the deck; +300 and +316 the top of the deck, left and
right), 11 a weir (bed type "Stemmeværk"). Older files have a shorter header
(the stream line, often empty, starts at 0x724).

Other objects use the same record without the section's bed-type field (the
fields from +72 lie 12 bytes earlier) and no point list; +60 is a text of 19
characters (the kind in words, e.g. "Dræntilløb i brønd"), +161 a note of 74,
+244 the class, +248 the kind and +284 the side (1 left, 3 right, looking downstream):

  1/1   break point of the stream line (VASP tag 220)   no elevation (VASPGPS writes "#KNÆKPKT" in +60)
  1/1   intermediate point (tags 206/207/210/221)       water level +260, bed +300, terrain left +308
                                                        and right +316
  1/6   pipe inflow (200/201)                            invert +324, diameter +332 [cm]
  1/7   ditch inflow (202/203)                           bottom +324
  1/13  staff gauge (204/205)                            elevation +324, +332 = 100
  2/2   pipe/culvert inlet (300)                         invert +300, diameter +316 [cm]
  2/3   pipe/culvert outlet (302)                        invert +300, diameter +316 [cm]
  3/5   manhole (400–409)                                water level +260; three groups of
        diameter, invert/bottom, (sediment?), terrain: inlet pipe +300 +308 (+316) +324,
        the manhole itself +332 +340 (+348) +356 (cover), outlet pipe +364 +372 (+380) +388
        (read from VASP's own files; the sediment places are inferred and not written). Further
        inflows in the manhole are pipe inflows (1/6) 0.01 m after it, as VASP writes them.

Writing mimics VASPGPS output: database ids are "missing", fields VASP fills in
itself are left empty, unused buffers are zero (VASP itself leaves memory there).
"""

import datetime
import re
import struct
import uuid
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .terrain import shape_points

MAGIC = 448824
VERSION = 3
OBJECT_MARK = 882612
REACH_MARK = 27462
PROFILE_MARK = 334
MISSING = 1.7e308                  # VASP's "no value" for doubles
MISSING_INT = -2147483647          # … and for integers (0x80000001)
HEADER_SIZE = 0x950
OLD_HEADER_SIZE = 0x724            # older VASP files (2001–2008) have a shorter header
SECTION, BRIDGE, WEIR = 1, 8, 11   # kinds of cross-section (+248)
REACH_TAIL = 381
OBJECT_SIZE = 404
ENCODING = "cp1252"
_EPOCH = datetime.datetime(1899, 12, 30)   # Delphi TDateTime day 0


@dataclass
class VexPoint:
    distance: float                # from the first point of the section [m]
    z: float                       # elevation [m]
    edge: bool = False             # edge mark (bank top)


@dataclass
class VexSection:
    station: float                 # VASP station
    x: float                       # where the section crosses the stream line
    y: float
    points: List[VexPoint] = field(default_factory=list)
    water_level: Optional[float] = None   # [m]
    line_station: Optional[float] = None  # distance along the stream line (default: station − first station)
    bed_type: str = ""             # e.g. "Hård" / "Blød"
    code: str = ""
    kind: int = SECTION                   # SECTION, BRIDGE or WEIR
    deck: Tuple[Optional[float], Optional[float]] = (None, None)   # bridge: top of the deck, left and right [m]


@dataclass
class VexObject:
    kind: Tuple[int, int]          # (class, kind), e.g. (1, 6) pipe inflow – see the table above
    station: float
    x: float
    y: float
    side: int = 0                  # 0 none, 1 left, 3 right (looking downstream)
    values: dict = field(default_factory=dict)   # record offset -> value [cm]
    code: str = ""                 # the kind in words, e.g. "Dræntilløb i brønd" (19 characters)
    line_station: Optional[float] = None
    note: str = ""                 # e.g. "Rørtilløb fra venstre Ø 10 cm" (74 characters)


# VASP tag -> (class, kind, side or None = from the offset, value offset of the elevation)
TAG_OBJECTS = {220: (1, 1, 0, None), 200: (1, 6, 1, 324), 201: (1, 6, 3, 324), 202: (1, 7, 3, 324),
               203: (1, 7, 1, 324), 204: (1, 13, 1, 324), 205: (1, 13, 3, 324), 300: (2, 2, None, 300),
               302: (2, 3, None, 300)}
# the same for surveys without VASP codes, by point type
TYPE_OBJECTS = {"drain_outlet": (1, 6, None, 324), "staff_gauge": (1, 13, None, 324)}
# objects with a diameter (pipe inflow, pipe/culvert inlet and outlet): VASP will not import them without it
PIPE_KINDS = ((1, 6), (2, 2), (2, 3))
MANHOLE_KIND = (3, 5)
MANHOLE_TAGS = range(400, 412)          # cover … drain inflow inside the manhole (core/vasp.py)
MANHOLE_PIPE_TAGS = (404, 407, 410, 411)
MANHOLE_DISTANCE = 15.0                 # [m] a manhole's points lie this close to its cover or bottom
SAME_MANHOLE = 1.0                      # [m] a second cover or bottom this close is the same one measured again
AUTO = "auto_from"                      # extra key of a main line the plugin made from the other one
BREAK_POINT_CODE = "#KNÆKPKT"
INTERMEDIATE_KIND = (1, 1)
INTERMEDIATE_PAIR = 1.5                 # [m] a water level this close to a bed point was measured with it


@dataclass
class VexFile:
    stream: str = ""
    reach: str = ""
    title: str = ""
    system: str = ""               # stream system, e.g. "Limfjorden Nord.Nibe Bredning.Ry å vandløbssystem"
    initials: str = ""
    municipality: str = ""
    notes: str = ""
    survey_kind: str = "Opmåling"
    method: str = ""
    source: str = ""
    survey_date: Optional[datetime.date] = None
    saved: Optional[datetime.datetime] = None
    line: List[Tuple[float, float, float]] = field(default_factory=list)   # (x, y, station)
    sections: List[VexSection] = field(default_factory=list)
    objects: List[VexObject] = field(default_factory=list)   # break points, inflows, gauges, pipes
    other_objects: int = 0         # objects of kinds this module does not know (read only)
    station_range: Tuple[Optional[float], Optional[float]] = (None, None)


# -- low-level helpers ---------------------------------------------------------------------------

def _tdatetime(dt):
    if isinstance(dt, datetime.datetime):
        return (dt - _EPOCH).total_seconds() / 86400.0
    return float((dt - _EPOCH.date()).days)


def _from_tdatetime(v):
    if v is None or not 0 < v < 100000:      # missing, or not a date (older files have other bytes here)
        return None
    return _EPOCH + datetime.timedelta(days=v)


def _num(v):
    return MISSING if v is None else float(v)


def _opt(v):
    return None if v > 1e300 else v


def _cm(z):
    """Elevation in metres → centimetres as VASP stores it (0.01 mm resolution, no float noise)."""
    return round(z * 100.0, 3)


class _Buf:
    """A zero-filled bytearray with typed writes at absolute offsets."""

    def __init__(self, size):
        self.b = bytearray(size)

    def i32(self, o, v):
        struct.pack_into("<i", self.b, o, int(v))

    def f64(self, o, v):
        struct.pack_into("<d", self.b, o, _num(v))

    def text(self, o, s, size):
        """Short string with ``size`` characters at most (``size`` + 1 bytes)."""
        raw = (s or "").encode(ENCODING, "replace")[:size]
        self.b[o] = len(raw)
        self.b[o + 1:o + 1 + len(raw)] = raw


def _read_text(b, o, size):
    n = min(b[o], size)
    return bytes(b[o + 1:o + 1 + n]).decode(ENCODING, "replace")


# -- writing -------------------------------------------------------------------------------------

def _header(vf, length, now, guid):
    h = _Buf(HEADER_SIZE)
    h.i32(0x000, MAGIC)
    h.i32(0x004, VERSION)
    h.text(0x008, vf.system, 255)
    h.text(0x108, vf.stream, 255)
    h.text(0x208, vf.reach or vf.stream, 255)
    h.text(0x308, vf.title, 255)
    h.text(0x408, vf.initials, 255)
    h.f64(0x518, _tdatetime(now))
    h.text(0x520, vf.notes, 255)
    h.i32(0x620, 1)
    h.f64(0x628, None)
    h.text(0x630, vf.municipality, 247)
    h.i32(0x728, 735654)
    h.i32(0x72C, 1)
    h.i32(0x730, MISSING_INT)
    h.i32(0x734, MISSING_INT)
    h.text(0x738, vf.stream, 255)
    h.text(0x838, vf.survey_kind, 79)
    h.text(0x889, vf.method, 78)
    h.i32(0x8DC, 2)
    h.f64(0x8E0, _tdatetime(vf.survey_date or now.date()))
    h.f64(0x8E8, None)
    h.b[0x8F0:0x900] = guid
    h.f64(0x900, _tdatetime(now))
    h.text(0x908, vf.initials, 10)
    h.f64(0x918, _tdatetime(now))
    h.text(0x920, vf.initials, 10)
    h.f64(0x930, length)
    for o in (0x938, 0x940, 0x948):        # height-system difference: min, max, mean
        h.f64(o, 0.0)
    return bytes(h.b)


def _reach(vf, first, last):
    notes = (vf.notes or "").encode(ENCODING, "replace")
    head = _Buf(20 + 101)
    for o, v in ((0, REACH_MARK), (4, 1), (8, MISSING_INT), (12, MISSING_INT), (16, 2)):
        head.i32(o, v)
    head.text(20, vf.title, 100)
    t = _Buf(REACH_TAIL)
    for o, v in ((0, 2), (4, 1), (8, 2), (12, 1)):
        t.i32(o, v)
    t.text(16, vf.source, 255)
    for o, v in ((283, 1), (287, 3), (291, 0), (295, 1), (299, 1), (303, 2), (307, MISSING_INT)):
        t.i32(o, v)
    t.f64(327, None)                     # created (VASP fills in)
    t.f64(346, None)                     # changed
    t.f64(365, first)
    t.f64(373, last)
    return bytes(head.b) + struct.pack("<i", len(notes)) + notes + bytes(t.b)


def _section(sec, line_station):
    o = _Buf(OBJECT_SIZE)
    o.i32(0, OBJECT_MARK)
    o.i32(4, 0)
    o.i32(8, 1)
    o.i32(12, MISSING_INT)
    o.i32(16, MISSING_INT)
    o.f64(20, sec.station)
    o.f64(28, sec.x)
    o.f64(36, sec.y)
    o.f64(44, line_station)
    o.f64(52, 0.0)                       # height-system difference at the section
    o.text(60, sec.bed_type, 11)
    o.text(72, sec.code, 11)
    for off, v in ((84, 1), (88, 2), (92, 1), (116, 1), (120, 3), (128, 1), (132, 1), (136, 2),
                   (140, MISSING_INT), (248, sec.kind), (276, 1), (280, 1), (284, 3), (288, 1)):
        o.i32(off, v)
    o.f64(252, None)
    o.f64(260, None if sec.water_level is None else _cm(sec.water_level))
    o.f64(268, None)
    for off in range(292, OBJECT_SIZE, 8):
        o.f64(off, None)
    if sec.kind == BRIDGE:
        for off, z in zip((300, 316), sec.deck):
            o.f64(off, None if z is None else _cm(z))
    pts = [p for p in sec.points if p.z is not None]
    out = bytearray(o.b) + struct.pack("<ii", PROFILE_MARK, len(pts))
    for p in pts:
        out += struct.pack("<dddii", p.distance, _cm(p.z), MISSING, 1 if p.edge else 0, 0)
    return bytes(out)


def _object(obj, line_station):
    cls, kind = obj.kind
    o = _Buf(OBJECT_SIZE)
    o.i32(0, OBJECT_MARK)
    o.i32(4, cls)
    o.i32(8, 1)
    o.i32(12, MISSING_INT)
    o.i32(16, MISSING_INT)
    o.f64(20, obj.station)
    o.f64(28, obj.x)
    o.f64(36, obj.y)
    o.f64(44, line_station)
    o.f64(52, 0.0)
    o.text(60, obj.code, 19)
    o.text(161, obj.note, 74)
    for off, v in ((80, 1), (104, 1), (108, 3), (112, 0), (116, 1), (120, 1), (124, 2),
                   (128, MISSING_INT), (244, cls), (248, kind), (276, 1), (280, 1),
                   (284, obj.side if cls == 1 else 0 if cls == 3 else MISSING_INT)):
        o.i32(off, v)
    for off in [252, 260, 268] + list(range(292, OBJECT_SIZE, 8)):
        o.f64(off, obj.values.get(off))
    return bytes(o.b)


def write_vex(path, vf: VexFile, now=None):
    """Write ``vf`` (stream line and cross-sections) as a VASP exchange file."""
    if len(vf.line) < 2:
        raise ValueError("The stream line needs at least two points.")
    if not vf.sections and not vf.objects:
        raise ValueError("No cross-sections to write.")
    now = now or datetime.datetime.now().replace(microsecond=0)
    s0 = vf.line[0][2]
    length = vf.line[-1][2] - s0
    items = sorted([(s.station, 0, s) for s in vf.sections] + [(o.station, 1, o) for o in vf.objects],
                   key=lambda t: (t[0], t[1]))
    out = bytearray(_header(vf, length, now, uuid.uuid4().bytes_le))
    out += struct.pack("<i", len(vf.line))
    for x, y, st in vf.line:
        out += struct.pack("<4d", x, y, st - s0, 0.0)
    first, last = vf.station_range
    out += _reach(vf, s0 if first is None else first, vf.line[-1][2] if last is None else last)
    out += struct.pack("<i", len(items))
    for _st, what, s in items:
        ls = s.station - s0 if s.line_station is None else s.line_station
        out += _section(s, ls) if what == 0 else _object(s, ls)
    with open(path, "wb") as f:
        f.write(out)
    return len(out)


# -- reading -------------------------------------------------------------------------------------

def _line_start(b):
    """Offset of the stream line (its point count): after the header, which is shorter in older files."""
    for start in (HEADER_SIZE, OLD_HEADER_SIZE):
        if start + 4 > len(b):
            continue
        n = struct.unpack_from("<i", b, start)[0]
        end = start + 4 + 32 * n
        if 0 <= n and end + 4 <= len(b) and struct.unpack_from("<i", b, end)[0] == REACH_MARK:
            return start
    raise ValueError("Unexpected layout: no stream line after the header.")


def read_vex(path):
    """Read a ``.vex`` file: names, stream line and cross-sections (other objects are counted)."""
    with open(path, "rb") as f:
        b = f.read()
    if len(b) < OLD_HEADER_SIZE + 4 or struct.unpack_from("<i", b, 0)[0] != MAGIC:
        raise ValueError("Not a VASP exchange file (.vex).")
    start = _line_start(b)
    vf = VexFile(
        system=_read_text(b, 0x008, 255), stream=_read_text(b, 0x108, 255), reach=_read_text(b, 0x208, 255),
        title=_read_text(b, 0x308, 255), initials=_read_text(b, 0x408, 255),
        saved=_from_tdatetime(struct.unpack_from("<d", b, 0x518)[0]))
    if start == HEADER_SIZE:            # the older, shorter header ends before these
        vf.municipality = _read_text(b, 0x630, 247)
        vf.survey_kind = _read_text(b, 0x838, 79)
        vf.method = _read_text(b, 0x889, 78)
        d = _from_tdatetime(struct.unpack_from("<d", b, 0x8E0)[0])
        vf.survey_date = d.date() if d else None
    n = struct.unpack_from("<i", b, start)[0]
    p = start + 4
    for k in range(n):
        x, y, st, _dz = struct.unpack_from("<4d", b, p + 32 * k)
        vf.line.append((x, y, st))
    p += 32 * n
    if struct.unpack_from("<i", b, p)[0] != REACH_MARK:
        raise ValueError("Unexpected layout after the stream line (offset %d)." % p)
    vf.title = _read_text(b, p + 20, 100) or vf.title
    nl = struct.unpack_from("<i", b, p + 121)[0]
    vf.notes = bytes(b[p + 125:p + 125 + nl]).decode(ENCODING, "replace")
    tail = p + 125 + nl
    vf.source = _read_text(b, tail + 16, 255)
    first, last = struct.unpack_from("<2d", b, tail + 365)
    vf.station_range = (_opt(first), _opt(last))
    p = tail + REACH_TAIL
    count = struct.unpack_from("<i", b, p)[0]
    p += 4
    for _k in range(count):
        mark, kind = struct.unpack_from("<2i", b, p)
        if mark != OBJECT_MARK:
            raise ValueError("Unexpected object layout at offset %d." % p)
        if kind != 0:
            cls, sub = struct.unpack_from("<ii", b, p + 244)
            side = struct.unpack_from("<i", b, p + 284)[0]
            st, x, y, line_st = struct.unpack_from("<4d", b, p + 20)
            vals = {}
            for off in [252, 260, 268] + list(range(292, OBJECT_SIZE, 8)):
                v = struct.unpack_from("<d", b, p + off)[0]
                if abs(v) < 1e7:
                    vals[off] = v
            vf.objects.append(VexObject((cls, sub), st, x, y, side if cls == 1 else 0, vals,
                                        _read_text(b, p + 60, 19), line_st, _read_text(b, p + 161, 74)))
            p += OBJECT_SIZE
            continue
        st, x, y, line_st = struct.unpack_from("<4d", b, p + 20)
        wl = struct.unpack_from("<d", b, p + 260)[0]
        kind = struct.unpack_from("<i", b, p + 248)[0]
        deck = tuple(None if _opt(v) is None else v / 100.0
                     for v in (struct.unpack_from("<d", b, p + off)[0] for off in (300, 316)))
        sec = VexSection(st, x, y, water_level=None if wl > 1e300 else wl / 100.0, line_station=line_st,
                         bed_type=_read_text(b, p + 60, 11), code=_read_text(b, p + 72, 11), kind=kind,
                         deck=deck if kind == BRIDGE else (None, None))
        m = struct.unpack_from("<i", b, p + 408)[0]
        q = p + 412
        for _j in range(m):
            dist, z, _u, edge, _z = struct.unpack_from("<dddii", b, q)
            sec.points.append(VexPoint(dist, None if z > 1e300 else z / 100.0, bool(edge)))
            q += 32
        vf.sections.append(sec)
        p = q
    if p != len(b):
        raise ValueError("%d bytes left after the last object." % (len(b) - p))
    return vf


# -- from the plugin's sections ------------------------------------------------------------------

def from_sections(sections, centerline_coords, station_shift=0.0, **names):
    """A ``VexFile`` from ``core.export.SectionData`` (points left → right, ExtPoint-like) and the centre
    line (downstream, EPSG:25832). Edge marks: VASP edge codes when the section has them, else the
    outermost bank top on each side."""
    line, st = [], station_shift
    for i, (x, y) in enumerate(centerline_coords):
        if i:
            px, py = centerline_coords[i - 1]
            st += ((x - px) ** 2 + (y - py) ** 2) ** 0.5
        line.append((x, y, st))
    out = []
    for s in sorted(sections, key=lambda s: s.station):
        pts = shape_points(s.points)          # water level points give the water level below
        if len(pts) < 2:
            continue
        edges = [e for e in pts if e.source == "measured"
                 and getattr(getattr(e, "point", None), "section_role", "") == "edge"]
        if len(edges) < 2:
            banks = [e for e in pts if e.source == "measured" and e.point_type == "bank_top"]
            left = [e for e in banks if e.offset < 0]
            right = [e for e in banks if e.offset > 0]
            edges = ([min(left, key=lambda e: e.offset)] if left else []) + \
                ([max(right, key=lambda e: e.offset)] if right else [])
        edge_ids = {id(e) for e in edges}
        o0 = pts[0].offset
        ws = [e.z for e in s.points if e.point_type == "water_level" and e.z is not None]
        deck = getattr(s, "deck", ())           # bridge deck points [(offset, z)] measured in the section
        out.append(VexSection(
            s.station, s.x, s.y, [VexPoint(e.offset - o0, e.z, id(e) in edge_ids) for e in pts],
            water_level=sum(ws) / len(ws) if ws else None, line_station=s.station - station_shift,
            kind=BRIDGE if deck else SECTION,
            deck=(min(deck)[1], max(deck)[1]) if deck else (None, None)))
    return VexFile(line=line, sections=out, **names)


def object_spec(p):
    """(class, kind, side, value offset) of the VASP object for a single point, or None (also for the
    points of a manhole: see ``manholes_from_points``)."""
    from . import vasp
    tag = vasp.tag_for_code(p.code)
    if tag in MANHOLE_TAGS:
        return None
    return TAG_OBJECTS.get(tag) or TYPE_OBJECTS.get(p.point_type)


def manhole_tag(p):
    """The VASP tag of a manhole point (400–411), or None."""
    from . import vasp
    tag = vasp.tag_for_code(p.code)
    return tag if tag in MANHOLE_TAGS else None


def manhole_diameter_cm(p):
    """A manhole's own diameter [cm] from its cover or bottom point ("Ø100 beton ring" is 100 cm), or None."""
    return _diameter_cm(p) or diameter_from_text(getattr(p, "description", ""), whole_unit="cm")


def manhole_groups(located):
    """The located manhole points, one list per manhole: they follow each other in the survey within
    ``MANHOLE_DISTANCE`` of the manhole's cover or bottom; a second cover or bottom starts the next one,
    unless it lies within ``SAME_MANHOLE`` of the first (the same one measured again)."""
    def dist(a, b):
        return ((a.point.x - b.point.x) ** 2 + (a.point.y - b.point.y) ** 2) ** 0.5

    groups, made = [], []
    for lp in sorted(located, key=lambda lp: lp.point.seq):
        tag = manhole_tag(lp.point)
        if tag is None:
            continue
        if getattr(lp.point, "manhole_of", None) is not None:
            made.append(lp)                   # made by the plugin: joins its manhole below
            continue
        g = groups[-1] if groups else None
        anchor = g and next((q for q in g if manhole_tag(q.point) in (400, 401)), g[0])
        far = g and dist(lp, anchor) > MANHOLE_DISTANCE
        other = g and tag in (400, 401) and any(manhole_tag(q.point) == tag and dist(lp, q) > SAME_MANHOLE
                                                for q in g)
        if g is None or far or other:
            groups.append([lp])
        else:
            g.append(lp)
    for lp in made:
        g = next((g for g in groups if any(q.point.seq == lp.point.manhole_of for q in g)), None)
        if g is not None:
            g.append(lp)
        else:
            groups.append([lp])
    return groups


def manholes_from_points(located, station_shift=0.0, roles=None):
    """VexObjects for the manholes among located single points, and the points that found no place.

    The points of one manhole are found by ``manhole_groups``. A manhole has the main line in and out (in
    its record) and drain inflows: the main line in is the inlet pipe described as such, else the largest
    that is not a drain; every other inlet and the drain codes become drain inflows ("Dræntilløb i brønd",
    1/6) just after it, as VASP writes them. A further outlet, a second terrain point at a pipe and
    sediment levels have no place. ``roles`` (a dict) gets each point's part: {seq: key of MANHOLE_ROLES}."""
    out, unused = [], []
    for g in manhole_groups(located):
        by = {}
        for lp in g:
            by.setdefault(manhole_tag(lp.point), []).append(lp)
        anchor = (by.get(400) or by.get(401) or [None])[0]
        if anchor is None:                    # pipes or terrain without their manhole
            unused += [lp.point for lp in g]
            if roles is not None:
                roles.update((lp.point.seq, "no_manhole") for lp in g)
            continue
        used = {}                             # id(lp) -> its part (MANHOLE_ROLES)

        def first(tag):
            lp = (by.get(tag) or [None])[0]
            if lp is not None:
                used[id(lp)] = TAG_ROLES[tag]
            return lp

        def z(lp):
            return None if lp is None or lp.point.z is None else _cm(lp.point.z)

        def d(lp):
            return None if lp is None else _diameter_cm(lp.point)
        # the main line in: the inlet pipe (404) described as the main line ("hovedledning"), else the largest
        # that is not a drain; drains are coded as such (410/411) or say so in the description
        inlets = sorted(by.get(404, []), key=lambda lp: -(d(lp) or 0))   # stable: survey order on a tie
        main_in = next((lp for lp in inlets if _is_main_line(lp.point)), None) or \
            next((lp for lp in inlets if not _is_drain(lp.point)), None)
        if main_in is not None:
            used[id(main_in)] = "main_in"
        cover, bottom, water = first(400), first(401), first(409)
        out_pipe, in_ter, out_ter = first(407), first(403), first(406)
        for lp in by.get(400, [])[1:] + by.get(401, [])[1:]:
            used[id(lp)] = "again"            # the same cover or bottom measured again
        ends = by.get(400, []) + by.get(401, [])
        size = next((manhole_diameter_cm(lp.point) for lp in ends if manhole_diameter_cm(lp.point)), None)
        values = {260: z(water), 300: d(main_in), 308: z(main_in), 324: z(in_ter),
                  332: size, 340: z(bottom), 356: z(cover),
                  364: d(out_pipe), 372: z(out_pipe), 388: z(out_ter)}
        values = {k: v for k, v in values.items() if v is not None}
        out.append(VexObject(MANHOLE_KIND, anchor.station, anchor.point.x, anchor.point.y, 0, values,
                             line_station=anchor.station - station_shift,
                             note=_note("Brønd" + (" Ø %g cm" % size if size else "") + "".join(
                                 " – %s autogenereret (= %s)" % (
                                     ("udløb", "indløb") if lp is out_pipe else ("indløb", "udløb"))
                                 for lp in (main_in, out_pipe) if lp is not None and lp.point.extra.get(AUTO)),
                                 anchor.point)))
        extra = [lp for lp in inlets if lp is not main_in] + by.get(410, []) + by.get(411, [])
        out_hour = _clock(out_pipe.point) if out_pipe is not None else None
        for k, lp in enumerate(sorted(extra, key=lambda lp: lp.point.seq), 1):
            if lp.point.z is None:
                continue
            used[id(lp)] = "drain"
            tag = manhole_tag(lp.point)
            side = 1 if tag == 410 else 3 if tag == 411 else _manhole_side(lp, out_hour)
            vals = {324: z(lp)}
            if d(lp) is not None:
                vals[332] = d(lp)
            note = "Rørtilløb fra %s%s" % ("venstre" if side == 1 else "højre",
                                           " Ø %g cm" % d(lp) if d(lp) is not None else "")
            st = anchor.station + 0.01 * k
            out.append(VexObject((1, 6), st, anchor.point.x, anchor.point.y, side, vals, code="Dræntilløb i brønd",
                                 line_station=st - station_shift, note=_note(note, lp.point)))
        unused += [lp.point for lp in g if id(lp) not in used]
        if roles is not None:
            roles.update((lp.point.seq, used.get(id(lp), "unused")) for lp in g)
    return out, unused


# what a point is in a manhole (see manholes_from_points)
MANHOLE_ROLES = ("cover", "bottom", "water", "main_in", "main_out", "in_terrain", "out_terrain", "drain",
                 "again", "unused", "no_manhole")
TAG_ROLES = {400: "cover", 401: "bottom", 409: "water", 407: "main_out", 403: "in_terrain",
             406: "out_terrain"}


def vasp_roles(located):
    """What each located single point becomes in the VASP file: {seq: a key of MANHOLE_ROLES, an object
    kind such as "2/2", or "" when it is not written}."""
    roles = {}
    manholes_from_points([lp for lp in located if manhole_tag(lp.point) is not None], roles=roles)
    for lp in located:
        p = lp.point
        if getattr(p, "bridge_of", ""):
            roles[p.seq] = "bridge_deck"
        elif p.seq not in roles:
            spec = object_spec(p)
            roles[p.seq] = "%d/%d" % tuple(spec[:2]) if spec is not None and p.z is not None else ""
    return roles


def _is_drain(p):
    """An inlet pipe the surveyor described as a drain (dræn …)."""
    return bool(re.search(r"dr(æ|ae)n|drain", getattr(p, "description", "") or "", re.IGNORECASE))


def _is_main_line(p):
    """An inlet pipe the surveyor described as the main line (hovedledning, hovedrør …)."""
    return bool(re.search(r"hoved|main", getattr(p, "description", "") or "", re.IGNORECASE))


_CLOCK = re.compile(r"[kķ]l\.?\s*(\d{1,2})\b", re.IGNORECASE)


def _clock(p):
    """Where a pipe comes into the manhole as a clock hour ("kl. 10"), or None."""
    m = _CLOCK.search(getattr(p, "description", "") or "")
    h = int(m.group(1)) if m else 0
    return h % 12 if 1 <= h <= 12 else None


def _manhole_side(lp, out_hour):
    """Side (1 left, 3 right, looking downstream) of an inflow in a manhole: from its clock hour, with
    the outlet at "kl. 6" unless its own hour is known (looking towards the outlet, kl. 3 is on the left);
    else from the side of the stream the manhole lies on."""
    h = _clock(lp.point)
    rel = None if h is None else (h - (6 if out_hour is None else out_hour)) % 12
    if rel in (1, 2, 3, 4, 5):
        return 3
    if rel in (7, 8, 9, 10, 11):
        return 1
    return 1 if lp.offset < 0 else 3


def _note(text, p):
    """VASP's note on an object: our text, then the surveyor's description."""
    desc = (getattr(p, "description", "") or "").strip()
    return "%s – %s" % (text, desc) if desc else text


def objects_from_points(located, station_shift=0.0):
    """VexObjects from located single points (``geometry.LocatedPoint``: point, station, offset): break
    points of the stream line, inflows, staff gauges and pipes, by their VASP code or else by type."""
    out = []
    for lp in located:
        p = lp.point
        spec = object_spec(p)
        if spec is None or p.z is None:
            continue
        cls, kind, side, at = spec
        if side is None and cls == 1:
            side = 1 if lp.offset < 0 else 3
        values = {} if at is None else {at: _cm(p.z)}
        diameter = _diameter_cm(p)
        if diameter is not None and (cls, kind) in PIPE_KINDS:
            values[332 if cls == 1 else 316] = diameter
        if (cls, kind) == (1, 13):
            values[332] = 100.0
        out.append(VexObject((cls, kind), lp.station, p.x, p.y, side or 0, values,
                             code=BREAK_POINT_CODE if at is None else "",
                             line_station=lp.station - station_shift))
    return out


def intermediate_points(located, station_shift=0.0, pair=INTERMEDIATE_PAIR):
    """VASP intermediate points from located single bed and water level points (the bed of a survey without
    cross-sections, or measured between them): bed +300, water level +260. A water level measured within
    ``pair`` metres of a bed point shares its record, at the bed point; the others get one each."""
    beds = [lp for lp in located if lp.point.point_type == "bed" and lp.point.z is not None]
    water = [lp for lp in located if lp.point.point_type == "water_level" and lp.point.z is not None]

    def dist(a, b):
        return ((a.point.x - b.point.x) ** 2 + (a.point.y - b.point.y) ** 2) ** 0.5
    near = sorted((dist(b, w), i, j) for i, b in enumerate(beds) for j, w in enumerate(water)
                  if dist(b, w) <= pair)
    with_bed = {}
    for _d, i, j in near:                    # nearest pairs first, each point in one pair
        if i not in with_bed and j not in with_bed.values():
            with_bed[i] = j
    out = []
    for i, lp in enumerate(beds):
        values = {300: _cm(lp.point.z)}
        if i in with_bed:
            values[260] = _cm(water[with_bed[i]].point.z)
        out.append((lp, values))
    paired = set(with_bed.values())
    out += [(lp, {260: _cm(lp.point.z)}) for j, lp in enumerate(water) if j not in paired]
    return [VexObject(INTERMEDIATE_KIND, lp.station, lp.point.x, lp.point.y, 0, values,
                      line_station=lp.station - station_shift,
                      note=(getattr(lp.point, "description", "") or "").strip())
            for lp, values in sorted(out, key=lambda t: t[0].station)]


def needs_diameter(p):
    """True for a point that becomes a pipe in the VASP file (it must have a diameter): a pipe object, or a
    pipe of a manhole."""
    if manhole_tag(p) in MANHOLE_PIPE_TAGS:
        return True
    spec = object_spec(p)
    return spec is not None and tuple(spec[:2]) in PIPE_KINDS


# a diameter at the start of a description: ",4" / "0,45 beton" (metres, as surveyors write it), or a number
# with its unit ("400 mm", "Ø40 cm"); a whole number without a unit ("1 forsyning") is not taken
_DIAMETER_TEXT = re.compile(r"^\s*(ø\s*=?)?\s*(\d*[.,]\d+|\d+)\s*(mm|cm|m)?\b", re.IGNORECASE)


def diameter_from_text(text, whole_unit=None):
    """Diameter [cm] written at the start of a description, or None. ``whole_unit``: the unit of a whole
    number after Ø without a unit (manholes: "Ø100 beton ring" is in cm)."""
    m = _DIAMETER_TEXT.match(text or "")
    if not m:
        return None
    v = float(m.group(2).replace(",", "."))
    unit = (m.group(3) or "").lower()
    if not unit:
        if re.search(r"[.,]", m.group(2)) and v < 5:
            unit = "m"
        elif m.group(1) and whole_unit:
            unit = whole_unit
        else:
            return None
    cm = v * {"mm": 0.1, "cm": 1.0, "m": 100.0}[unit]
    return round(cm, 1) if 1 <= cm <= 500 else None


def _diameter_cm(p):
    """Pipe diameter [cm] from the code attribute (Emlid code library: Diameter_mm), else from the start of
    the description (",4" = 0.4 m), or None."""
    for name in ("Diameter_mm", "Diameter", "Dimension"):
        v = p.attribute(name) if hasattr(p, "attribute") else ""
        if not v:
            continue
        try:
            return round(float(str(v).replace(",", ".")) / 10.0, 1)
        except ValueError:
            continue
    return diameter_from_text(getattr(p, "description", ""))


__all__ = ["VexFile", "VexSection", "VexPoint", "VexObject", "read_vex", "write_vex", "from_sections",
           "object_spec", "objects_from_points", "needs_diameter", "PIPE_KINDS", "diameter_from_text",
           "manhole_tag", "manholes_from_points", "manhole_diameter_cm", "MANHOLE_KIND", "vasp_roles",
           "manhole_groups", "SECTION", "BRIDGE", "WEIR", "AUTO",
           "MANHOLE_ROLES"]
