"""The SWI TiTiler app: local-only dataset paths, titiler's routes and error mapping, health."""

import os

import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

import main


@pytest.fixture
def client():
    return TestClient(main.app)


# --- dataset path validation ------------------------------------------------------------------


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A stand-in for /swi, so paths resolve (symlinks included) the same way on every OS."""
    (tmp_path / "data" / "forecast").mkdir(parents=True)
    monkeypatch.setattr(main, "ROOT", str(tmp_path))
    return tmp_path


def resolved(root, url):
    return os.path.realpath(os.path.join(root, url))


@pytest.mark.parametrize(
    "url",
    [
        "data/forecast/aa/cog/cog_air_temperature_2m_2026-12-07T000000Z.tif",
        "data/forecast/x.tiff",
        "data/forecast/X.TIF",
        "data/forecast/./a/../b.tif",
    ],
)
def test_forecast_cogs_resolve_under_the_root(root, url):
    assert main.DatasetPathParams(url) == resolved(root, url)


REMOTE = "Remote URLs are not allowed. Only local paths are supported."
NOT_DATA = "Invalid path. Only paths starting with 'data/' are allowed."
NOT_FORECAST = "Invalid path. Only forecast files under 'data/forecast/' are allowed."
NOT_COG = "Invalid path. Only .tif and .tiff files are allowed."


@pytest.mark.parametrize(
    "url, detail",
    [
        ("https://example.com/a.tif", REMOTE),
        ("http://localhost/a.tif", REMOTE),
        ("/etc/passwd", NOT_DATA),
        ("static/a.tif", NOT_DATA),
        ("data", NOT_DATA),
        ("/vsicurl/https://example.com/a.tif", NOT_DATA),
        # elsewhere under data/
        ("data/x.tif", NOT_FORECAST),
        ("data/aa/cog/x.tif", NOT_FORECAST),
        # siblings whose names start like the allowed folders
        ("data/../database/secret.tif", NOT_FORECAST),
        ("data/../data2/forecast/a.tif", NOT_FORECAST),
        ("data/forecast/../forecast2/a.tif", NOT_FORECAST),
        # traversal out of the root
        ("data/../etc/passwd", NOT_FORECAST),
        ("data/a/../../main.py", NOT_FORECAST),
        ("data/../../etc/passwd", NOT_FORECAST),
        ("data/forecast/../../../etc/passwd.tif", NOT_FORECAST),
        # the folder itself, and other file types inside it
        ("data/forecast", NOT_FORECAST),
        ("data/forecast/", NOT_FORECAST),
        ("data/forecast/a.vrt", NOT_COG),
        ("data/forecast/a.tif.vrt", NOT_COG),
        ("data/forecast/a.nc", NOT_COG),
        ("data/forecast/a\x00.tif", "Invalid path."),
    ],
)
def test_other_paths_are_rejected(root, url, detail):
    with pytest.raises(HTTPException) as error:
        main.DatasetPathParams(url)
    assert (error.value.status_code, error.value.detail) == (400, detail)


def test_a_symlink_out_of_the_forecast_folder_is_rejected(root):
    secret = root / "secret.tif"
    secret.write_bytes(b"")
    link = root / "data" / "forecast" / "link.tif"
    try:
        link.symlink_to(secret)
    except OSError:  # Windows without the symlink privilege
        pytest.skip("symlinks are not available")
    with pytest.raises(HTTPException) as error:
        main.DatasetPathParams("data/forecast/link.tif")
    assert error.value.detail == NOT_FORECAST


def test_the_default_root_is_swi():
    assert main.DatasetPathParams("data/forecast/a.tif") == os.path.realpath(
        "/swi/data/forecast/a.tif"
    )


# --- the app ----------------------------------------------------------------------------------


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_tiler_routes_are_mounted(client):
    paths = set(client.get("/openapi.json").json()["paths"])
    assert {
        "/info",
        "/statistics",
        "/tiles/{tileMatrixSetId}/{z}/{x}/{y}",
        "/health",
    } <= paths


def test_remote_url_is_a_400_through_the_api(client):
    response = client.get("/info", params={"url": "https://example.com/cog.tif"})
    assert response.status_code == 400
    assert response.json() == {
        "detail": "Remote URLs are not allowed. Only local paths are supported."
    }


def test_missing_dataset_is_a_handled_error(client, root):
    # titiler's exception handlers turn rasterio's "cannot open" into a JSON 500 (its default
    # mapping for RasterioIOError), not a crash; the path is resolved under the root
    response = client.get("/info", params={"url": "data/forecast/missing.tif"})
    assert response.status_code == 500
    assert response.json()["detail"] == (
        f"{resolved(root, 'data/forecast/missing.tif')}: No such file or directory"
    )


def test_a_path_outside_the_forecast_folder_is_a_400_through_the_api(client, root):
    response = client.get("/info", params={"url": "data/../data2/forecast/a.tif"})
    assert response.status_code == 400
    assert response.json() == {"detail": NOT_FORECAST}


@pytest.fixture
def cog(root):
    path = root / "data" / "forecast" / "t2m.tif"
    values = np.linspace(-20, 5, 256 * 256, dtype="float32").reshape(256, 256)
    with rasterio.open(
        path,
        "w",
        driver="COG",
        height=256,
        width=256,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_origin(1.6e6, 1.38e7, 1000, 1000),
    ) as dst:
        dst.write(values, 1)
    return path


def test_info_and_tile_of_a_local_cog(client, cog):
    # cog's root fixture serves a temporary folder as /swi, through the app's own validation
    info = client.get("/info", params={"url": "data/forecast/t2m.tif"})
    assert info.status_code == 200
    assert (info.json()["width"], info.json()["height"]) == (256, 256)
    assert info.json()["dtype"] == "float32"

    stats = client.get("/statistics", params={"url": "data/forecast/t2m.tif"}).json()
    assert stats["b1"]["min"] == pytest.approx(-20.0)
    assert stats["b1"]["max"] == pytest.approx(5.0)

    tile = client.get(
        "/tiles/WebMercatorQuad/5/17/5.png",  # the tile over the COG
        params={
            "url": "data/forecast/t2m.tif",
            "rescale": "-20,5",
            "colormap_name": "viridis",
        },
    )
    assert tile.status_code == 200
    outside = client.get(
        "/tiles/WebMercatorQuad/5/0/0.png", params={"url": "data/forecast/t2m.tif"}
    )
    assert outside.status_code == 404  # TileOutsideBounds
    assert tile.headers["content-type"] == "image/png"
    assert tile.content[:8] == b"\x89PNG\r\n\x1a\n"

    assert client.get("/info", params={"url": "data/../main.py"}).status_code == 400
