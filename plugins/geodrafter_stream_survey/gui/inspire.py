# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Watercourse centre lines from Dataforsyningen's INSPIRE Hydrography (OGC API – Features).

Dataforsyningen serves INSPIRE Hydrography as OGC API – Features (``hy_inspire``,
collection ``watercourselink``: the hydrographic network as line links); its
INSPIRE services need no token. The address and the collection can be changed
in the QGIS settings (``geodrafter/stream_survey/inspire_api`` and
``inspire_collection``) without a new version. The links carry no watercourse
name, so the links along the survey are used (see ``core.centerline_source.
corridor``). Requests go through QGIS' network settings (proxy). Anything that
fails here is reported and the centre line is built from the bed points instead.

Attribution as Dataforsyningen asks: "Indeholder data fra Klimadatastyrelsen, INSPIRE Hydrografi".
"""

import datetime
import gzip
import json

from qgis.PyQt.QtCore import QUrl, QUrlQuery
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.core import QgsBlockingNetworkRequest

from ..core.centerline_source import corridor, features_from_geojson
from .terrain_source import setting

DEFAULT_API = "https://api.dataforsyningen.dk/ogcapi/features/hy_inspire"
DEFAULT_COLLECTION = "watercourselink"
SOURCE_NAME = "INSPIRE Hydrografi (Dataforsyningen)"
ATTRIBUTION = "Indeholder data fra Klimadatastyrelsen, INSPIRE Hydrografi"
CRS_URI = "http://www.opengis.net/def/crs/EPSG/0/25832"
PAGE = 1000
MAX_PAGES = 20


def _get_json(url):
    req = QgsBlockingNetworkRequest()
    qreq = QNetworkRequest(url)
    qreq.setRawHeader(b"Accept", b"application/geo+json, application/json")
    qreq.setRawHeader(b"Accept-Encoding", b"identity")   # gzip answers came back truncated
    err = req.get(qreq, forceRefresh=True)
    reply = req.reply()
    if err != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise RuntimeError("%s (%s)" % (req.errorMessage(), url.toString()))
    body = bytes(reply.content())
    if body[:2] == b"\x1f\x8b":          # gzip that Qt did not unpack (cache or proxy)
        body = gzip.decompress(body)
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as e:
        raise RuntimeError("Unexpected answer from %s: %s" % (url.toString(), e))


def items_url(xmin, ymin, xmax, ymax, api=None, collection=None):
    url = QUrl("%s/collections/%s/items" % ((api or setting("inspire_api", DEFAULT_API)).rstrip("/"),
                                            collection or setting("inspire_collection", DEFAULT_COLLECTION)))
    q = QUrlQuery()
    for k, v in (("f", "json"), ("limit", str(PAGE)), ("bbox", "%.2f,%.2f,%.2f,%.2f" % (xmin, ymin, xmax, ymax)),
                 ("bbox-crs", CRS_URI), ("crs", CRS_URI)):
        q.addQueryItem(k, v)
    url.setQuery(q)
    return url


def features_in(xmin, ymin, xmax, ymax, margin=200.0):
    """GeoJSON features (EPSG:25832) inside the rectangle plus ``margin``, all pages."""
    url = items_url(xmin - margin, ymin - margin, xmax + margin, ymax + margin)
    feats = []
    for _page in range(MAX_PAGES):
        fc = _get_json(url)
        feats += fc.get("features", [])
        nxt = [lk.get("href") for lk in fc.get("links", []) if lk.get("rel") == "next" and lk.get("href")]
        if not nxt:
            break
        url = QUrl(nxt[0])
    return {"type": "FeatureCollection", "features": feats}


def fetch(points, margin=200.0):
    """(features, source text, fetched date) for the survey's extent; raises RuntimeError when it fails."""
    xs = [p.x for p in points]
    ys = [p.y for p in points]
    fc = features_in(min(xs), min(ys), max(xs), max(ys), margin)
    # the links along the wet part of the survey (terrain points may lie near a ditch on the flood plain)
    wet = [(p.x, p.y) for p in points if p.point_type in ("bed", "knick", "water_level")
           or getattr(p, "section_role", "") in ("section_mid", "centerline")]
    feats = corridor(features_from_geojson(fc), wet or [(p.x, p.y) for p in points])
    if not feats:
        raise RuntimeError("The INSPIRE hydrography service returned no watercourse near the survey.")
    today = datetime.date.today().isoformat()
    return feats, "%s, fetched %s" % (SOURCE_NAME, today), today
