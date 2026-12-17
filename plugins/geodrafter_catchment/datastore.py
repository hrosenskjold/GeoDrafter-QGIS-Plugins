# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Where the precomputed data comes from and where it is kept on this computer."""

import hashlib
import os
import time

from qgis.PyQt.QtCore import QObject, QUrl, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest
from qgis.core import QgsApplication, QgsBlockingNetworkRequest, QgsNetworkAccessManager, QgsSettings

from . import foundation

# The published data. One fixed address per data format: new regions are added by
# replacing index.json there, without a new plugin version.
DEFAULT_SOURCE = ("https://github.com/hrosenskjold/GeoDrafter-QGIS-Plugins"
                  "/releases/download/catchment-data-v1/")
SETTING_SOURCE = "geodrafter/catchment/data_source"
INDEX_MAX_AGE_S = 24 * 3600


def fetch_text(url):
    request = QgsBlockingNetworkRequest()
    error = request.get(QNetworkRequest(QUrl(url)), True)
    if error != QgsBlockingNetworkRequest.ErrorCode.NoError:
        raise IOError(request.errorMessage() or "download failed")
    return bytes(request.reply().content()).decode("utf-8")


class DataStore:
    """Index and files of the chosen data source (a web address or a local folder)."""

    def __init__(self, cache_root=None):
        self._cache_root = cache_root
        self._regions = None
        self._regions_source = None

    # -- source ----------------------------------------------------------------------------

    def source(self):
        value = (QgsSettings().value(SETTING_SOURCE, "", type=str) or "").strip()
        return value or DEFAULT_SOURCE

    def set_source(self, value):
        value = (value or "").strip()
        if value and value != DEFAULT_SOURCE:
            QgsSettings().setValue(SETTING_SOURCE, value)
        else:
            QgsSettings().remove(SETTING_SOURCE)
        self._regions = None

    def is_local(self):
        return not foundation.is_url(self.source())

    def cache_dir(self):
        root = self._cache_root or os.path.join(QgsApplication.qgisSettingsDirPath(), "geodrafter_catchment")
        # a short folder name per data source, not a security use of the hash
        key = hashlib.sha1(self.source().encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
        return os.path.join(root, key)

    # -- index -----------------------------------------------------------------------------

    def regions(self, refresh=False):
        """Regions of the source. Raises foundation.FoundationError when there is no usable index."""
        source = self.source()
        if self._regions is not None and self._regions_source == source and not refresh:
            return self._regions
        if self.is_local():
            path = os.path.join(source, foundation.INDEX)
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as exc:
                raise foundation.FoundationError("cannot read %s: %s" % (path, exc))
            regions = foundation.parse_index(text)
        else:
            regions = self._regions_from_web(source, refresh)
        self._regions, self._regions_source = regions, source
        return regions

    def _regions_from_web(self, source, refresh):
        cached = os.path.join(self.cache_dir(), foundation.INDEX)
        fresh = os.path.isfile(cached) and time.time() - os.path.getmtime(cached) < INDEX_MAX_AGE_S
        if fresh and not refresh:
            try:
                with open(cached, encoding="utf-8") as fh:
                    return foundation.parse_index(fh.read())
            except (OSError, foundation.FoundationError):
                pass
        try:
            text = fetch_text(foundation.join_source(source, foundation.INDEX))
            regions = foundation.parse_index(text)
        except (IOError, UnicodeDecodeError, foundation.FoundationError) as exc:
            if os.path.isfile(cached):     # offline: keep working with what is already here
                with open(cached, encoding="utf-8") as fh:
                    return foundation.parse_index(fh.read())
            raise foundation.FoundationError("cannot get the data index from %s: %s" % (source, exc))
        os.makedirs(os.path.dirname(cached), exist_ok=True)
        with open(cached, "w", encoding="utf-8") as fh:
            fh.write(text)
        return regions

    # -- files -----------------------------------------------------------------------------

    def path(self, region, key):
        name = region.files[key]["file"]
        if self.is_local():
            return os.path.join(self.source(), name)
        return os.path.join(self.cache_dir(), region.id, name)

    def ready(self, region):
        return all(foundation.file_matches(self.path(region, key), region.files[key])
                   for key in foundation.RASTER_KEYS)

    def missing(self, region, keys=foundation.RASTER_KEYS):
        """[(url, destination, index entry)] of the files that still have to be downloaded."""
        if self.is_local():
            return []
        out = []
        for key in keys:
            entry = region.files.get(key)
            if entry and not foundation.file_matches(self.path(region, key), entry):
                url = foundation.join_source(self.source(), entry["file"])
                out.append((url, self.path(region, key), entry))
        return out


class DownloadJob(QObject):
    """Downloads files one after another through QGIS' network manager (its proxy and
    timeout settings apply), checks each against the index and reports progress."""

    progress = pyqtSignal(int)          # per cent of all bytes
    finished = pyqtSignal(bool, str)    # ok, reason when not ok

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self._queue = list(items)
        self._total = max(1, sum(int(entry.get("bytes", 0)) for _u, _d, entry in items))
        self._done_bytes = 0
        self._reply = None
        self._file = None
        self._part = None
        self._cancelled = False
        self._closed = False

    def start(self):
        self._next()

    def cancel(self):
        self._cancelled = True
        if self._reply is not None:
            self._reply.abort()         # ends in _on_finished

    def _next(self):
        if not self._queue:
            self._finish(True, "")
            return
        url, destination, _entry = self._queue[0]
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        self._part = destination + ".part"
        self._file = open(self._part, "wb")
        request = QNetworkRequest(QUrl(url))
        # GitHub release files answer with a redirect to the storage host
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        self._reply = QgsNetworkAccessManager.instance().get(request)
        self._reply.readyRead.connect(self._on_ready_read)
        self._reply.downloadProgress.connect(self._on_progress)
        self._reply.finished.connect(self._on_finished)

    def _on_ready_read(self):
        if self._reply is not None and self._file is not None:
            self._file.write(bytes(self._reply.readAll()))

    def _on_progress(self, received, _total):
        self.progress.emit(min(100, int(100 * (self._done_bytes + received) / self._total)))

    def _on_finished(self):
        reply, self._reply = self._reply, None
        if reply is None:
            return
        failed = reply.error() != QNetworkReply.NetworkError.NoError
        reason = reply.errorString()
        if not failed:
            self._file.write(bytes(reply.readAll()))
        self._file.close()
        self._file = None
        reply.deleteLater()
        if self._cancelled:
            self._discard()
            self._finish(False, "cancelled")
            return
        if failed:
            self._discard()
            self._finish(False, reason or "download failed")
            return
        _url, destination, entry = self._queue.pop(0)
        if not foundation.file_matches(self._part, entry, check_hash=True):
            self._discard()
            self._finish(False, "the downloaded file %s does not match its checksum" % entry.get("file"))
            return
        os.replace(self._part, destination)
        self._done_bytes += int(entry.get("bytes", 0))
        self._next()

    def _discard(self):
        if self._part and os.path.exists(self._part):
            try:
                os.remove(self._part)
            except OSError:
                pass

    def _finish(self, ok, reason):
        if self._closed:
            return
        self._closed = True
        self.finished.emit(ok, reason)
