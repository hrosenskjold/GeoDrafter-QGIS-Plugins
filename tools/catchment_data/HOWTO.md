# The data of GeoDrafter Catchment

GeoDrafter Catchment reads a D8 flow direction raster and a flow accumulation raster on a 10 m grid
(format: `plugins/geodrafter_catchment/foundation.py`). They are published as files of the release
`catchment-data-v1` of this repository, with an `index.json` that lists the regions. This folder
holds the scripts they were built with. They need the Python of QGIS (GDAL, numpy, scipy).

## From 2 m tiles to 10 m

The source is a hydrologically conditioned 2 m model, one tile per first-order catchment
(catchment plus a 500 m margin) with a D8 pointer (WhiteboxTools codes) and its flow accumulation.

- `build_foundation.py` – the method (described at its top) and the tile step: each tile is
  carried to 10 m along the 2 m flow paths, so culverts and breaches stay open.
- `build_national.py` – puts the tiles of a whole country part together:
  `tiles` (every tile to 10 m), `merge --region danmark` (one grid, the 10 m accumulation counted
  on the finished network, comparison with the 2 m model, the rasters and the coverage outline)
  and `index` (the `index.json`).
- `plugin_check.py` – runs the plugin itself on the result, from a folder or from the published
  address, and compares a few known catchments.

Where tiles overlap, a cell is taken from the tile in which the water runs on and that knows the
largest stream there; loops across tile borders are taken as a whole from one tile and followed
downstream in it.

## The 2 m tiles

- Limfjord catchments: the published "oplandsgrundlag" of Limfjordsrådets sekretariat
  (github.com/Limfjordssekretariatet/oplandsgrundlag), one zip per catchment.
- The rest of Denmark was conditioned with the same method (the scripts of the Vandprojekter
  N-regneark plugin, run through `run_conditioning.py`): adjustment lines of Danmarks Højdemodel
  pressed in, the GeoDanmark stream network burnt in with a falling profile, depressions breached
  and filled (Whitebox Workflows), then D8 pointer and accumulation.
  - `plan.py` – the catchments to do and the terrain squares they need
  - `dhm_fetch.py` – Danmarks Højdemodel (terrain, 2 m) from Datafordeler's WCS
  - `streams_fetch.py`, `make_streams.py` – GeoDanmark stream centre lines (WFS), network lines only
  - `run_conditioning.py` – conditions the catchments, several at a time

  The fetch scripts read the Datafordeler API key from the QGIS settings of the Dataforsyningen
  plugin; no key is stored here.

A catchment too large for one raster (over about 1,100 million cells at 2 m) is cut in two; the
merge joins the parts like any other neighbouring tiles.

## Result (December 2026)

| Region | Area | 10–100 ha within 10 % of the 2 m model | 100–10,000 ha |
|---|---|---|---|
| `danmark` | 40,971 km² | 98.3 % | 99.3–99.6 % |
| `bornholm` | 580 km² | 98.5 % | 99.2 % (100–1,000 ha) |

Known catchments from the plugin: Gudenå at Randers 2,646 km², Suså at Næstved 813 km²,
Ry Å 635 km².

The data contains data from Klimadatastyrelsen (Danmarks Højdemodel, its hydrological adjustments
and the GeoDanmark streams).
