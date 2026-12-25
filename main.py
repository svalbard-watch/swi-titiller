import os
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from titiler.core.errors import DEFAULT_STATUS_CODES, add_exception_handlers
from titiler.core.factory import TilerFactory

# The folder the forecast cron job writes and this service mounts read-only. The app asks
# only for the COGs in it: any other file, even elsewhere under /swi, stays out of reach.
ROOT = "/swi"
FORECAST_DIR = os.path.join("data", "forecast")
COG_EXTENSIONS = (".tif", ".tiff")


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def DatasetPathParams(url: Annotated[str, Query(description="Dataset URL")]) -> str:
    """Resolve `url` to a forecast COG under ROOT/data/forecast/, or refuse it with a 400.

    titiler hands `url` to GDAL, which opens anything it can name (a remote URL, `/vsicurl/`,
    any local file). So the path is resolved first, symlinks included, and the result must be a
    .tif or .tiff file inside the forecast folder: no traversal, no sibling such as `data2/`.
    """
    if url.startswith(("http://", "https://")):
        raise _invalid("Remote URLs are not allowed. Only local paths are supported.")
    if not url.startswith("data/"):
        raise _invalid("Invalid path. Only paths starting with 'data/' are allowed.")

    if "\0" in url:
        raise _invalid("Invalid path.")

    forecast_dir = os.path.realpath(os.path.join(ROOT, FORECAST_DIR))
    resolved = os.path.realpath(os.path.join(ROOT, url))
    if (
        os.path.commonpath([forecast_dir, resolved]) != forecast_dir
        or resolved == forecast_dir
    ):
        raise _invalid(
            "Invalid path. Only forecast files under 'data/forecast/' are allowed."
        )
    if not resolved.lower().endswith(COG_EXTENSIONS):
        raise _invalid("Invalid path. Only .tif and .tiff files are allowed.")

    return resolved


class ForecastTiler(TilerFactory):
    """titiler's endpoints that the app uses: map tiles and the value at a point.

    The others (info, statistics, preview, bbox, feature, viewer) read whole files for anyone who
    asks, so they are not registered and answer 404.
    """

    def register_routes(self):
        self.tile()
        self.point()


app = FastAPI(title="SWI Titiller API")
app.include_router(
    ForecastTiler(path_dependency=DatasetPathParams).router,
    tags=["Cloud Optimized GeoTIFF"],
)

add_exception_handlers(app, DEFAULT_STATUS_CODES)


@app.get("/health", tags=["Health"])
def health():
    """Liveness/readiness probe for the container healthcheck and Swarm rolling updates."""
    return {"status": "ok"}
