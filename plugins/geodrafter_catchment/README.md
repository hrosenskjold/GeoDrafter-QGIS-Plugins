# GeoDrafter Catchment in Denmark

**Denmark only.** There is no data for other countries.

**Click a position, get the area that drains to it.** For QGIS 4 (Qt6) and QGIS 3.40 or newer. The plugin reads precomputed flow directions, so the catchment comes at once – there is no terrain model to fetch, nothing to compute first and no other plugin to install.

Run against the published data in QGIS 3.44 and QGIS 4.2.

## Use

1. Click **Catchment** on the Plugins toolbar (or Plugins ▸ GeoDrafter). The panel opens and the map tool is on.
2. Click where the water leaves – a point on a stream, a ditch or a field corner.
3. The catchment is added to the layer **Catchments** with its area (`area_ha`, `area_km2`), the outlet that was used and how far it was moved. A red cross marks the outlet.

Right click or Esc ends the tool. **Keep earlier catchments in the layer** decides whether a new click adds to the layer or replaces what is there. The layer is a temporary layer: save it (right click ▸ Make Permanent) if you want to keep it.

The first time you click in an area, the plugin asks before it downloads the data for it (about 230 MB for Denmark). The data is kept in your QGIS profile and only downloaded once.

### Snap to stream

With **Snap to stream** on you do not have to hit the exact cell:

- **Computed flow paths** (no layer needed): the outlet moves to the nearest cell of the largest flow path within the distance you set.
- **A line layer** of your own – INSPIRE or GeoDanmark watercourses, a stream layer from a WFS, your own lines: the outlet moves to the nearest line within the distance, and from there to the flow path in the neighbouring cell. If no line is within the distance, the clicked cell is used and the result says so.

Switch it **off** to get the catchment of exactly the cell you click, for example a point on a hillside.

## The data

The flow directions are on a 10 m grid and come from a hydrologically conditioned terrain model:

- culverts and bridges are cut through road and railway embankments (the adjustment levels of the Danish elevation model, DHM),
- mapped streams are burnt into the terrain so the computed flow follows them,
- depressions are breached and filled, so every cell drains to the coast.

The conditioning is done at 2 m, catchment by catchment, with the method of the Vandprojekter N-regneark plugin of Limfjordsrådets sekretariat. It is carried over to 10 m with the flow paths kept open; `tools/catchment_data/` in the repository holds the scripts and the comparison with the 2 m catchments (98 % of the catchments of 10–100 ha, and 99 % of the larger ones, are within 10 % of the 2 m model).

Area with data: Denmark – about 41,000 km² in one region and Bornholm in another. The first-order coastal catchments are covered; some small islands are not. **Show coverage** adds the outline to the map. **Data source…** lets you use data from a folder of your own or another web address.

## Good to know

- The result is the **topographic** catchment. Drains, sewers and pumping are not part of the model, so in drained lowland and in towns the real catchment can differ.
- At 10 m, catchments from about 10 ha and up agree well with the 2 m model. Smaller ones are coarse; the result is marked "small catchment".
- A catchment that reaches the edge of the data may be cut off; the result says so.
- In fjords and larger lakes the water surface gathers the streams that run into it: click in the stream itself, upstream of the fjord or lake, to get that stream's catchment.
- Close to a confluence, snapping takes the larger stream. Zoom in and click a little upstream, or switch snapping off.
- The plugin sends nothing about you or your project. It downloads the data files from the address shown in the panel, after you have said yes.

## Credits and licence

Written by Henrik Rosenskjold (GISkon) – https://geodrafter.com/qgis/catchment/
Licence: GPL-2.0-or-later (see LICENSE). Source and issues: https://github.com/hrosenskjold/GeoDrafter-QGIS-Plugins

The data contains data from Klimadatastyrelsen (Danmarks Højdemodel, its hydrological adjustments and the GeoDanmark streams); the catchments of the Limfjord were conditioned by Limfjordsrådets sekretariat.
