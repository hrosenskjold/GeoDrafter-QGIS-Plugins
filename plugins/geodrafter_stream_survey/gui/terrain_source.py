# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Terrain model for the extension: a raster layer (local GeoTIFF/VRT or WCS).

Danmarks Højdemodel – Terræn is read from Dataforsyningen's WCS with the user's
own token. The token is stored in the QGIS password manager (QgsAuthManager)
as an "API Header" configuration, so QGIS sends it as an HTTP header; only the
configuration id is kept in the settings – the token is never written to the
project, the layer source, the code or a URL.
"""

import math

from qgis.core import (
    QgsApplication, QgsAuthMethodConfig, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
    QgsProject, QgsRasterLayer, QgsRectangle, QgsSettings)

from ..core.terrain import GridTerrain

SETTINGS_PREFIX = "geodrafter/stream_survey/"
DEFAULT_WCS_URL = "https://api.dataforsyningen.dk/dhm_wcs_DAF"
DEFAULT_COVERAGE = "dhm_terraen"
DEFAULT_HEADER = "token"
AUTH_NAME = "GeoDrafter Stream Survey – Dataforsyningen"


def setting(key, default=""):
    return QgsSettings().value(SETTINGS_PREFIX + key, default)


def set_setting(key, value):
    QgsSettings().setValue(SETTINGS_PREFIX + key, value)


def save_token(token, header=DEFAULT_HEADER, authcfg=None):
    """Store the token in the QGIS password manager; returns the configuration id.

    An existing configuration (``authcfg``) is updated. Raises RuntimeError
    when the password manager is not available (e.g. no master password).
    """
    token = (token or "").strip()
    if not token:
        raise ValueError("Empty token")
    am = QgsApplication.authManager()
    if am.isDisabled():
        raise RuntimeError("The QGIS password manager is disabled.")
    cfg = QgsAuthMethodConfig()
    if authcfg and authcfg in am.configIds():
        am.loadAuthenticationConfig(authcfg, cfg, True)
    cfg.setName(AUTH_NAME)
    cfg.setMethod("APIHeader")
    cfg.setConfigMap({header or DEFAULT_HEADER: token})
    ok = am.updateAuthenticationConfig(cfg) if cfg.id() else am.storeAuthenticationConfig(cfg)
    ok = ok[0] if isinstance(ok, tuple) else ok
    if not ok or not cfg.id():
        raise RuntimeError("The token could not be stored in the QGIS password manager.")
    set_setting("authcfg", cfg.id())
    return cfg.id()


WCS_FORMATS = ("GTiff", "image/tiff", "GeoTIFF")    # tried in this order; the first that works is kept
DHM_CELL = 0.4                                       # DHM/Terræn grid [m]


def _is_tiff(body):
    return body[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def get_coverage(authcfg, bbox, cols, rows, fmt="GTiff", url=None, coverage=None):
    """(GeoTIFF bytes or None, what the server said) for a WCS 1.0.0 GetCoverage in EPSG:25832.

    The request goes through QGIS' network settings with the token from the password manager (as a
    header); gzip that comes back packed is unpacked."""
    import gzip
    from qgis.PyQt.QtCore import QUrl
    from qgis.PyQt.QtNetwork import QNetworkRequest
    from qgis.core import QgsBlockingNetworkRequest
    base = url or setting("wcs_url", DEFAULT_WCS_URL)
    cov = coverage or setting("wcs_coverage", DEFAULT_COVERAGE)
    q = ("SERVICE=WCS&VERSION=1.0.0&REQUEST=GetCoverage&COVERAGE=%s&CRS=EPSG:25832&RESPONSE_CRS=EPSG:25832&"
         "BBOX=%.2f,%.2f,%.2f,%.2f&WIDTH=%d&HEIGHT=%d&FORMAT=%s" % ((cov,) + tuple(bbox) + (cols, rows, fmt)))
    req = QgsBlockingNetworkRequest()
    req.setAuthCfg(authcfg)
    qreq = QNetworkRequest(QUrl("%s?%s" % (base, q)))
    qreq.setRawHeader(b"Accept-Encoding", b"identity")    # the gateway's gzip did not reach us unpacked
    err = req.get(qreq, forceRefresh=True)
    reply = req.reply()
    body = bytes(reply.content())
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except (OSError, EOFError):
            pass
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    if err == QgsBlockingNetworkRequest.ErrorCode.NoError and _is_tiff(body):
        return body, ""
    return None, _answer(status, reply, body, req.errorMessage())


def grid_from_tiff(body):
    """GridTerrain from GeoTIFF bytes (read by GDAL in memory)."""
    from osgeo import gdal
    name = "/vsimem/geodrafter_stream_survey_%d.tif" % id(body)
    gdal.FileFromMemBuffer(name, body)
    try:
        ds = gdal.Open(name)
        if ds is None:
            raise RuntimeError("The terrain model answer could not be read as GeoTIFF.")
        gt = ds.GetGeoTransform()
        band = ds.GetRasterBand(1)
        values = band.ReadAsArray().tolist()
        nodata = band.GetNoDataValue()
        ds = None
    finally:
        gdal.Unlink(name)
    return GridTerrain(gt[0], gt[3], gt[1], values, nodata=nodata)


def test_token(authcfg, url=None, coverage=None):
    """(ok, reason): fetch a tiny piece of the terrain model (a few metres in Jutland) with the token."""
    why = ""
    for fmt in WCS_FORMATS:
        body, why = get_coverage(authcfg, (556000, 6322200, 556008, 6322208), 20, 20, fmt, url, coverage)
        if body is not None:
            return True, ""
        if "403" in why or "401" in why:
            break                           # the token itself was refused – other formats will not help
    return False, why


class WcsTerrain:
    """Terrain(x, y) from Dataforsyningen's terrain model (WCS), fetched section by section with the token.

    QGIS' own WCS layer first asks the service to describe the coverage, which did not get through the
    gateway ("Cannot describe coverage"); here each section gets one GetCoverage on the 0.4 m grid,
    read in memory and sampled bilinearly like a local terrain model."""

    def __init__(self, authcfg, url=None, coverage=None, cell=DHM_CELL, margin=2.0):
        self.authcfg, self.url, self.coverage = authcfg, url, coverage
        self.cell, self.margin = cell, margin
        self.format = None
        self.version = "DHM/Terræn (Dataforsyningen)"

    def _get(self, bbox, cols, rows):
        why = ""
        for fmt in ([self.format] if self.format else list(WCS_FORMATS)):
            body, why = get_coverage(self.authcfg, bbox, cols, rows, fmt, self.url, self.coverage)
            if body is not None:
                self.format = fmt
                return body
            if "403" in why or "401" in why:
                break
        raise RuntimeError("Dataforsyningen did not deliver terrain data: %s" % why)

    def for_extent(self, xmin, ymin, xmax, ymax):
        m = self.margin + 2 * self.cell
        x0 = math.floor((xmin - m) / self.cell) * self.cell
        y0 = math.floor((ymin - m) / self.cell) * self.cell
        x1 = math.ceil((xmax + m) / self.cell) * self.cell
        y1 = math.ceil((ymax + m) / self.cell) * self.cell
        cols, rows = max(int(round((x1 - x0) / self.cell)), 2), max(int(round((y1 - y0) / self.cell)), 2)
        return grid_from_tiff(self._get((x0, y0, x1, y1), cols, rows))

    def for_profile(self, profile, length):
        """Terrain function covering a section, its extension and its points."""
        return _for_profile(self, profile, length)


def _for_profile(source, profile, length):
    (ax, ay), (bx, by) = profile.line(extra=length + 1.0)
    xs = [ax, bx] + [pp.point.x for pp in profile.points]
    ys = [ay, by] + [pp.point.y for pp in profile.points]
    f = source.for_extent(min(xs), min(ys), max(xs), max(ys))
    return f if f is not None else (lambda x, y: None)


def _answer(status, reply, body, error):
    """What the server said, short: status, content type and the text of an exception report."""
    import re
    ctype = bytes(reply.rawHeader(b"Content-Type")).decode("latin-1").split(",")[0].strip() if reply else ""
    text = body[:2000].decode("utf-8", "replace")
    msg = re.findall(r"<(?:\w+:)?(?:ServiceException|ExceptionText)[^>]*>(.*?)</", text, re.S)
    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    if msg:
        detail = " ".join(m.strip() for m in msg)[:300]
    elif plain and plain.isprintable():
        lines = list(dict.fromkeys(s.strip() for s in text.splitlines() if s.strip()))   # once each
        detail = (" ".join(lines) if "<" not in text[:5] else plain)[:300]
    else:
        detail = "%d bytes, starting %s" % (len(body), body[:8].hex(" "))
    parts = ["HTTP %s" % status if status else "", ctype, detail or error]
    return " – ".join(p for p in parts if p)


def stored_authcfg():
    cid = setting("authcfg", "")
    if cid and cid in QgsApplication.authManager().configIds():
        return cid
    return ""


def wcs_uri(authcfg, url=DEFAULT_WCS_URL, coverage=DEFAULT_COVERAGE, crs="EPSG:25832"):
    """Data source of the WCS layer; carries only the configuration id, never the token."""
    parts = ["url=%s" % url, "identifier=%s" % coverage, "crs=%s" % crs, "format=GTiff",
             "cache=PreferNetwork"]
    if authcfg:
        parts.append("authcfg=%s" % authcfg)
    return "&".join(parts)


def dhm_layer(authcfg, url=DEFAULT_WCS_URL, coverage=DEFAULT_COVERAGE):
    layer = QgsRasterLayer(wcs_uri(authcfg, url, coverage), "DHM Terræn (Dataforsyningen)", "wcs")
    return layer


def file_layer(path):
    return QgsRasterLayer(path, "Terrain model", "gdal")


class RasterTerrain:
    """Callable terrain(x, y) for points in ``crs`` from a raster layer.

    For each section, ``for_extent`` reads the raster cells around it once (a
    block at the raster's own resolution, aligned to its grid) and samples them
    bilinearly with ``GridTerrain`` – the same bilinear rule the core tests use.
    """

    def __init__(self, layer, crs=None, band=1, margin=2.0):
        if layer is None or not layer.isValid():
            raise ValueError("The terrain model layer is not valid")
        self.layer = layer
        self.band = band
        self.margin = margin
        self.provider = layer.dataProvider()
        self.crs = crs or QgsCoordinateReferenceSystem("EPSG:25832")
        self.same_crs = layer.crs() == self.crs
        self.xform = None if self.same_crs else QgsCoordinateTransform(
            self.crs, layer.crs(), QgsProject.instance().transformContext())
        self.version = layer.name()
        ext = layer.extent()
        px = layer.rasterUnitsPerPixelX() or 0.4
        py = layer.rasterUnitsPerPixelY() or px
        self.px, self.py = abs(px), abs(py)
        self.ox, self.oy = ext.xMinimum(), ext.yMaximum()

    def for_extent(self, xmin, ymin, xmax, ymax):
        """A GridTerrain covering the rectangle (in ``crs``) plus the margin."""
        if not self.same_crs:
            r = self.xform.transformBoundingBox(QgsRectangle(xmin, ymin, xmax, ymax))
            xmin, ymin, xmax, ymax = r.xMinimum(), r.yMinimum(), r.xMaximum(), r.yMaximum()
        m = self.margin + 2 * max(self.px, self.py)
        c0 = math.floor((xmin - m - self.ox) / self.px)
        c1 = math.ceil((xmax + m - self.ox) / self.px)
        r0 = math.floor((self.oy - (ymax + m)) / self.py)
        r1 = math.ceil((self.oy - (ymin - m)) / self.py)
        cols, rows = max(c1 - c0, 2), max(r1 - r0, 2)
        x0, y0 = self.ox + c0 * self.px, self.oy - r0 * self.py
        rect = QgsRectangle(x0, y0 - rows * self.py, x0 + cols * self.px, y0)
        block = self.provider.block(self.band, rect, cols, rows)
        if block is None or not block.isValid():
            return None
        values = []
        for r in range(rows):
            row = []
            for c in range(cols):
                row.append(None if block.isNoData(r, c) else block.value(r, c))
            values.append(row)
        grid = GridTerrain(x0, y0, self.px, values)
        if self.same_crs:
            return grid
        xf = self.xform

        def sample(x, y):
            p = xf.transform(x, y)
            return grid(p.x(), p.y())
        return sample

    def for_profile(self, profile, length):
        """Terrain function covering a section, its extension and its points."""
        return _for_profile(self, profile, length)
