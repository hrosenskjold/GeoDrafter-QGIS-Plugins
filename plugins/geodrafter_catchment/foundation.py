# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""The precomputed data ("foundation") GeoDrafter Catchment reads (pure Python, no QGIS).

A data source is a folder or a web address holding ``index.json`` and, per region,
a flow direction raster, a flow accumulation raster and a coverage outline:

    {"format": 1,
     "regions": [{"id": "danmark", "name": "…", "epsg": 25832, "resolution_m": 10.0,
                  "accumulation_encoding": "log8",
                  "extent": [xmin, ymin, xmax, ymax], "rows": …, "cols": …,
                  "files": {"pointer": {"file": "…", "bytes": …, "sha256": "…"},
                            "accumulation": {…}, "coverage": {…}},
                  "attribution": "…", "method": "…"}]}

The files are built with the scripts in tools/catchment_data/ in the repository.
"""

import hashlib
import json
import os

FORMAT_VERSION = 1
INDEX = "index.json"
RASTER_KEYS = ("pointer", "accumulation")
ACCUMULATION_ENCODINGS = ("cells", "log8")


class FoundationError(ValueError):
    """The index is missing, unreadable or of another format version."""


class Region:
    def __init__(self, raw):
        try:
            self.id = str(raw["id"])
            self.name = str(raw.get("name") or raw["id"])
            self.epsg = int(raw["epsg"])
            self.resolution = float(raw["resolution_m"])
            self.extent = tuple(float(v) for v in raw["extent"])
            self.files = {k: dict(v) for k, v in raw["files"].items()}
        except (KeyError, TypeError, ValueError) as exc:
            raise FoundationError("region entry is incomplete: %r" % (exc,))
        if len(self.extent) != 4 or any(k not in self.files for k in RASTER_KEYS):
            raise FoundationError("region %s lacks extent or raster files" % self.id)
        if os.sep in self.id or "/" in self.id or self.id.startswith("."):
            raise FoundationError("bad region id %r" % self.id)
        for entry in self.files.values():
            name = str(entry.get("file", ""))
            if not name or name != os.path.basename(name) or name.startswith("."):
                raise FoundationError("bad file name %r in region %s" % (name, self.id))
        self.accumulation_encoding = str(raw.get("accumulation_encoding", "cells"))
        if self.accumulation_encoding not in ACCUMULATION_ENCODINGS:
            raise FoundationError("region %s uses an accumulation encoding this version does not read – "
                                  "update the plugin" % self.id)
        self.attribution = str(raw.get("attribution", ""))
        self.method = str(raw.get("method", ""))
        self.core_km2 = raw.get("core_km2")

    def contains(self, x, y):
        xmin, ymin, xmax, ymax = self.extent
        return xmin <= x < xmax and ymin <= y < ymax

    def download_bytes(self, keys=RASTER_KEYS):
        return sum(int(self.files[k].get("bytes", 0)) for k in keys if k in self.files)


def parse_index(text):
    """Regions of an index.json text. Raises FoundationError when it cannot be used."""
    try:
        raw = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise FoundationError("index.json is not valid JSON: %s" % exc)
    if not isinstance(raw, dict) or raw.get("format") != FORMAT_VERSION:
        raise FoundationError("index.json has format %r, this version reads format %d – update the plugin"
                              % (raw.get("format") if isinstance(raw, dict) else None, FORMAT_VERSION))
    return [Region(r) for r in raw.get("regions", [])]


def regions_at(regions, epsg_points):
    """Regions whose extent holds the point. ``epsg_points`` maps EPSG code -> (x, y)."""
    out = []
    for region in regions:
        point = epsg_points.get(region.epsg)
        if point is not None and region.contains(*point):
            out.append(region)
    return out


def is_url(source):
    return source.lower().startswith(("http://", "https://"))


def join_source(source, name):
    """Address of ``name`` in a data source (folder or URL)."""
    if is_url(source):
        return source.rstrip("/") + "/" + name
    return os.path.join(source, name)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def file_matches(path, entry, check_hash=False):
    """Is ``path`` the file the index describes (size, and content when asked)?"""
    if not os.path.isfile(path):
        return False
    size = entry.get("bytes")
    if size is not None and os.path.getsize(path) != int(size):
        return False
    if check_hash and entry.get("sha256"):
        return sha256_of(path) == entry["sha256"]
    return True
