# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Cross-sections drawn on the map and read from the terrain model (pure Python).

A survey with only bed points in a ditch has no sections of its own. The user draws a line across the
stream; the terrain model is sampled along it and becomes the section:

* **Station and direction.** The section line is the drawn line (start → end, straight); its station is
  where it crosses the centre line, and left/right are taken looking downstream as for surveyed sections.
* **Measured points on the line.** Surveyed points of section types (bed, water level, bank top …) that
  are not part of a surveyed section and lie within ``snap`` metres of the line, between its ends, go in
  as measured points – the terrain model does not see the bed under water. Terrain-model samples closer
  than one sample step to a measured shape point are left out.
* **Thinning** to break points (Douglas–Peucker, ``thin_tolerance``) between the measured points; the
  outer ends are kept.
* **Source per point**: ``measured`` or ``dhm``, as in the terrain extension.

The samples are kept with their coordinates (``DrawnLine.samples``), so the section is built again
without the terrain model when the centre line or the stationing changes.
"""

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .geometry import CENTER_TOL, SECTION_TYPES, Centerline, GeometryError, Profile, ProfilePoint
from .terrain import SOURCE_DHM, SOURCE_MEASURED, ExtendedProfile, ExtPoint, thin

DRAWN = "drawn"          # Profile.note of a drawn section
DEFAULT_SNAP = 2.0       # surveyed points this close to a drawn line belong to it [m]


@dataclass
class DrawnLine:
    id: str
    a: Tuple[float, float]                 # start (EPSG:25832)
    b: Tuple[float, float]                 # end
    samples: List[Tuple[float, float, Optional[float]]] = field(default_factory=list)   # (x, y, z) a → b
    dhm_version: str = ""
    snap: float = DEFAULT_SNAP
    thin_tolerance: float = 0.02


def is_drawn(profile):
    return getattr(profile, "note", "") == DRAWN


def sample_line(a, b, terrain, step=0.4):
    """(x, y, z) every ``step`` metres from a to b, both ends included; z None where the model has none."""
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length <= 0 or step <= 0:
        raise ValueError("The line is too short.")
    n = int(math.floor(length / step + 1e-9))
    ds = [k * step for k in range(n + 1)]
    if ds[-1] < length - 1e-9:
        ds.append(length)
    out = []
    for d in ds:
        x, y = a[0] + (b[0] - a[0]) * d / length, a[1] + (b[1] - a[1]) * d / length
        out.append((x, y, terrain(x, y)))
    return out


def drawn_section(centerline: Centerline, line: DrawnLine, points=()):
    """(Profile, ExtendedProfile) of a drawn line. ``points``: surveyed points that may lie on it. The
    station is where the line crosses the centre line (the crossing nearest the line's middle)."""
    a, b = line.a, line.b
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    if length < 1e-6:
        raise GeometryError("The line is too short.")
    u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
    hits = centerline.intersect(a, u)
    if not hits:
        raise GeometryError("The line does not cross the centre line – draw it across the stream.")
    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    ref = centerline.locate(mid[0], mid[1], raw=True).station
    station = min(hits, key=lambda h: abs(h - ref)) + centerline.station_shift
    cx, cy = centerline.point_at(station)
    t = (-u[1], u[0])                           # perpendicular to the drawn line …
    down = centerline.tangent_at(station)
    if t[0] * down[0] + t[1] * down[1] < 0:     # … pointing downstream
        t = (-t[0], -t[1])
    nx, ny = Centerline.right_normal(t)

    def offset(x, y):
        return (x - cx) * nx + (y - cy) * ny

    lo, hi = sorted((offset(*a), offset(*b)))
    pps = []
    for p in points:
        if p.z is None or p.point_type not in SECTION_TYPES or getattr(p, "section_role", "") == "kill":
            continue
        off = offset(p.x, p.y)
        along = (p.x - cx) * t[0] + (p.y - cy) * t[1]
        if abs(along) <= line.snap and lo - 1e-9 <= off <= hi + 1e-9:
            side = "center" if abs(off) <= CENTER_TOL else ("right" if off > 0 else "left")
            pps.append(ProfilePoint(p, station, off, along, side))
    pps.sort(key=lambda pp: (pp.offset, pp.point.seq))
    profile = Profile(line.id, station, cx, cy, t, pps, note=DRAWN)

    measured = [ExtPoint(pp.offset, pp.point.z, pp.point.x, pp.point.y, SOURCE_MEASURED, pp.point.point_type,
                         pp.point) for pp in pps]
    anchors = [m for m in measured if m.point_type != "water_level"]    # the points that make the shape
    step = length / max(len(line.samples) - 1, 1)
    dhm = []
    for x, y, z in line.samples:
        if z is None:
            continue
        off = offset(x, y)
        if any(abs(off - m.offset) < step - 1e-9 for m in anchors):
            continue
        dhm.append(ExtPoint(off, z, x, y, SOURCE_DHM, "terrain", dhm_version=line.dhm_version))
    dhm.sort(key=lambda e: e.offset)
    # thinning between the measured points: they are the anchors of each stretch of terrain model
    kept = []
    bounds = [None] + sorted(anchors, key=lambda m: m.offset) + [None]
    for left, right in zip(bounds, bounds[1:]):
        part = [e for e in dhm if (left is None or e.offset > left.offset)
                and (right is None or e.offset < right.offset)]
        if not part:
            continue
        chain = ([(left.offset, left.z, None)] if left is not None else []) + \
            [(e.offset, e.z, e) for e in part] + ([(right.offset, right.z, None)] if right is not None else [])
        kept += [c[2] for c in thin(chain, line.thin_tolerance) if c[2] is not None]
    ext = ExtendedProfile(profile, sorted(measured + kept, key=lambda e: e.offset), dhm_version=line.dhm_version,
                          raw_samples={"line": dhm})
    return profile, ext


__all__ = ["DRAWN", "DEFAULT_SNAP", "DrawnLine", "is_drawn", "sample_line", "drawn_section"]
