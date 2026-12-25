# SWI Titiller

A [titiler](https://developmentseed.org/titiler/) service that renders the forecast
Cloud Optimized GeoTIFFs as map tiles.

## Endpoints

Only what the app uses is registered (`ForecastTiler` in `main.py`); titiler's other endpoints
(info, statistics, preview, bbox, feature, viewer) answer 404.

| Path | Answer |
|---|---|
| `/tiles/{tileMatrixSetId}/{z}/{x}/{y}`, also with `.{format}` | A map tile |
| `/point/{lon},{lat}` | The value at a point |
| `/health` | Whether the service is up |

## Which files it opens

The `url=` parameter of every route must name a forecast COG, relative to `/swi`, the way the
forecast API hands them out (for example `data/forecast/aa/cog/<file>.tif`). `main.py` resolves
the path, symlinks included, and answers 400 unless the result is a `.tif` or `.tiff` file inside
`/swi/data/forecast/`. Remote URLs, GDAL paths such as `/vsicurl/`, traversal and sibling folders
(`data2/`, `forecast2/`) are refused.

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
```
