# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Snap a position to the nearest line of a layer (streams from INSPIRE, GeoDanmark, …)."""

import math

from qgis.core import (
    Qgis, QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsRectangle,
)

MAX_FEATURES = 5000


def nearest_on_lines(layer, point, work_crs, tolerance, transform_context):
    """Nearest point on the layer's lines within ``tolerance``.

    ``point`` (QgsPointXY) and ``tolerance`` are in ``work_crs``, a projected CRS in
    metres (the CRS of the data). Returns (QgsPointXY in work_crs, distance) or None.
    """
    box = QgsRectangle(point.x() - tolerance, point.y() - tolerance,
                       point.x() + tolerance, point.y() + tolerance)
    same_crs = layer.crs() == work_crs
    to_work = QgsCoordinateTransform(layer.crs(), work_crs, transform_context)
    if not same_crs:
        box = to_work.transformBoundingBox(box, Qgis.TransformDirection.Reverse)
    request = QgsFeatureRequest().setFilterRect(box).setNoAttributes().setLimit(MAX_FEATURES)
    best = None
    for feature in layer.getFeatures(request):
        geometry = QgsGeometry(feature.geometry())
        if geometry.isEmpty():
            continue
        if not same_crs:
            geometry.transform(to_work)
        result = geometry.closestSegmentWithContext(point)
        sq_dist, nearest = result[0], result[1]
        if sq_dist < 0:
            continue
        if best is None or sq_dist < best[0]:
            best = (sq_dist, QgsPointXY(nearest))
    if best is None or best[0] > tolerance * tolerance:
        return None
    return best[1], math.sqrt(best[0])
