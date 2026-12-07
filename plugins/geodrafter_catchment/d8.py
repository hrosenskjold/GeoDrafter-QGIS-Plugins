# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Catchments from a D8 flow direction raster (pure numpy, no QGIS).

Flow directions use the WhiteboxTools pointer codes; 0 is "no flow" (outlet or no data):

    64 128   1
    32   .   2
    16   8   4

Rows grow southwards, columns eastwards.
"""

import numpy as np

# (row step, column step, code) of the cell a pointer value flows to
D8 = ((-1, 1, 1), (0, 1, 2), (1, 1, 4), (1, 0, 8), (1, -1, 16), (0, -1, 32), (-1, -1, 64), (-1, 0, 128))
FIRST_WINDOW = 256      # cells from the outlet to each window side at the first attempt

# Flow accumulation is stored compactly as one byte per cell ("log8"): 0 = outside the data,
# 1 = fewer than LOG8_FLOOR cells upstream (a hillside, nothing to snap to), and from 2 on a
# logarithmic scale with 8 steps per doubling. Snapping only compares sizes, so about 9 %
# per step is plenty; exact areas come from counting the traced cells.
LOG8_FLOOR = 64
LOG8_OFFSET = 46        # 8 * log2(LOG8_FLOOR) - 2


def encode_log8(cells):
    """Upstream cell counts (0 = outside the data) -> log8 bytes."""
    cells = np.asarray(cells)
    out = np.zeros(cells.shape, dtype=np.uint8)
    out[cells > 0] = 1
    big = cells >= LOG8_FLOOR
    steps = np.round(8.0 * np.log2(cells[big].astype(np.float64))) - LOG8_OFFSET
    out[big] = np.clip(steps, 2, 255).astype(np.uint8)
    return out


def decode_accumulation(values, encoding):
    """Stored accumulation -> approximate upstream cell counts (float), 0 outside the data."""
    values = np.asarray(values)
    if encoding == "cells":
        return values.astype(np.float64)
    if encoding != "log8":
        raise ValueError("unknown accumulation encoding %r" % (encoding,))
    out = np.zeros(values.shape, dtype=np.float64)
    out[values == 1] = 1.0
    big = values >= 2
    out[big] = 2.0 ** ((values[big].astype(np.float64) + LOG8_OFFSET) / 8.0)
    return out


class Grid:
    """Georeferencing of a north-up raster with square cells."""

    def __init__(self, x0, y0, cell, rows, cols):
        self.x0, self.y0, self.cell = float(x0), float(y0), float(cell)
        self.rows, self.cols = int(rows), int(cols)

    def cell_at(self, x, y):
        """(row, col) of the cell holding the point, or None outside the raster."""
        col = int(np.floor((x - self.x0) / self.cell))
        row = int(np.floor((self.y0 - y) / self.cell))
        if 0 <= row < self.rows and 0 <= col < self.cols:
            return row, col
        return None

    def center(self, row, col):
        return self.x0 + (col + 0.5) * self.cell, self.y0 - (row + 0.5) * self.cell

    def window_origin(self, row0, col0):
        """Upper left corner (x, y) of the window starting at (row0, col0)."""
        return self.x0 + col0 * self.cell, self.y0 - row0 * self.cell


def _expand(pointer, mask, front_r, front_c):
    """Grow ``mask`` (in place) upstream from the frontier cells until nothing more drains in."""
    rows, cols = pointer.shape
    while front_r.size:
        next_r, next_c = [], []
        for d_row, d_col, code in D8:
            # the neighbour one step *against* this direction drains here if it carries the code
            r = front_r - d_row
            c = front_c - d_col
            inside = (r >= 0) & (r < rows) & (c >= 0) & (c < cols)
            r, c = r[inside], c[inside]
            hit = (pointer[r, c] == code) & ~mask[r, c]
            r, c = r[hit], c[hit]
            mask[r, c] = True
            next_r.append(r)
            next_c.append(c)
        front_r = np.concatenate(next_r)
        front_c = np.concatenate(next_c)


def upstream_mask(pointer, row, col):
    """Boolean array of the cells that drain to (row, col), that cell included."""
    mask = np.zeros(pointer.shape, dtype=bool)
    mask[row, col] = True
    _expand(pointer, mask, np.array([row], dtype=np.int64), np.array([col], dtype=np.int64))
    return mask


class Catchment:
    """Result of :func:`trace`: ``mask`` covers rows row0.. and columns col0.. of the raster."""

    def __init__(self, mask, row0, col0, at_data_edge):
        self.mask, self.row0, self.col0 = mask, row0, col0
        self.at_data_edge = at_data_edge
        self.cells = int(mask.sum())


def trace(read_window, rows, cols, row, col, first=FIRST_WINDOW):
    """Catchment of (row, col) in a raster that is read piece by piece.

    ``read_window(row0, col0, n_rows, n_cols)`` returns the flow directions of that part.
    Only a window around the outlet is read; each side the catchment reaches is moved
    outwards (doubling) and the tracing goes on from the cells on the old window's rim,
    so a small catchment in a large raster costs little and a large one is traced once.
    ``at_data_edge`` is set when the catchment reaches the border of the raster itself
    and may continue beyond the data.
    """
    up = down = left = right = int(first)
    mask = None
    old_r0 = old_c0 = 0
    while True:
        r0, r1 = max(row - up, 0), min(row + down + 1, rows)
        c0, c1 = max(col - left, 0), min(col + right + 1, cols)
        pointer = read_window(r0, c0, r1 - r0, c1 - c0)
        grown = np.zeros(pointer.shape, dtype=bool)
        if mask is None:
            grown[row - r0, col - c0] = True
            front_r = np.array([row - r0], dtype=np.int64)
            front_c = np.array([col - c0], dtype=np.int64)
        else:
            # keep what is traced; only cells on the old rim can have unseen tributaries
            dr, dc = old_r0 - r0, old_c0 - c0
            grown[dr:dr + mask.shape[0], dc:dc + mask.shape[1]] = mask
            rim = np.zeros(mask.shape, dtype=bool)
            rim[0], rim[-1], rim[:, 0], rim[:, -1] = mask[0], mask[-1], mask[:, 0], mask[:, -1]
            front_r, front_c = np.nonzero(rim)
            front_r, front_c = front_r + dr, front_c + dc
        _expand(pointer, grown, front_r, front_c)
        mask, old_r0, old_c0 = grown, r0, c0
        top, bottom = bool(mask[0].any()), bool(mask[-1].any())
        west, east = bool(mask[:, 0].any()), bool(mask[:, -1].any())
        grow = False
        if top and r0 > 0:
            up, grow = up * 2, True
        if bottom and r1 < rows:
            down, grow = down * 2, True
        if west and c0 > 0:
            left, grow = left * 2, True
        if east and c1 < cols:
            right, grow = right * 2, True
        if not grow:
            keep_r = np.flatnonzero(mask.any(axis=1))
            keep_c = np.flatnonzero(mask.any(axis=0))
            ra, rb = int(keep_r[0]), int(keep_r[-1]) + 1
            ca, cb = int(keep_c[0]), int(keep_c[-1]) + 1
            return Catchment(mask[ra:rb, ca:cb], r0 + ra, c0 + ca, top or bottom or west or east)


def stream_cell(accumulation, row, col, radius, share=0.5):
    """The nearest cell on the largest flow path within ``radius`` cells of (row, col).

    ``accumulation`` is a window; (row, col) index into it. The largest flow accumulation
    in reach marks the stream; every cell with at least ``share`` of it counts as that
    stream, and the nearest of those is returned – not the largest, which would always
    be the downstream end of the search circle. The circle includes the diagonal
    neighbours at radius 1. Returns (row, col, value), or None when every cell in reach
    is 0 (no data).
    """
    rows, cols = accumulation.shape
    r0, r1 = max(row - radius, 0), min(row + radius + 1, rows)
    c0, c1 = max(col - radius, 0), min(col + radius + 1, cols)
    part = accumulation[r0:r1, c0:c1]
    rr, cc = np.mgrid[r0:r1, c0:c1]
    dist2 = (rr - row) ** 2 + (cc - col) ** 2
    values = np.where(dist2 <= (radius + 0.5) ** 2, part, 0)
    top = values.max()
    if top <= 0:
        return None
    candidates = np.flatnonzero((values >= share * float(top)).ravel())
    order = np.lexsort((-values.ravel()[candidates].astype(np.float64), dist2.ravel()[candidates]))
    best = candidates[order[0]]
    return int(rr.ravel()[best]), int(cc.ravel()[best]), float(values.ravel()[best])
