"""The SWI TiTiler app: local-only dataset paths, titiler's routes and error mapping, health."""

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


@pytest.mark.parametrize(
    "url",
    [
        "data/forecast/aa/cog/cog_air_temperature_2m_2026-12-07T000000Z.tif",
        "data/x.tif",
        "data/./a/../b.tif",
    ],
)
def test_local_paths_under_data_are_served_from_swi(url):
    assert main.DatasetPathParams(url) == f"file:///swi/{url}"


@pytest.mark.parametrize(
    "url, detail",
    [
        (
            "https://example.com/a.tif",
            "Remote URLs are not allowed. Only local paths are supported.",
        ),
        (
            "http://localhost/a.tif",
            "Remote URLs are not allowed. Only local paths are supported.",
        ),
        ("/etc/passwd", "Invalid path. Only paths starting with 'data/' are allowed."),
        ("static/a.tif", "Invalid path. Only paths starting with 'data/' are allowed."),
        ("data", "Invalid path. Only paths starting with 'data/' are allowed."),
        (
            "data/../etc/passwd",
            "Invalid path. Path traversal or absolute paths are not allowed.",
        ),
        (
            "data/a/../../main.py",
            "Invalid path. Path traversal or absolute paths are not allowed.",
        ),
        (
            "data/../../etc/passwd",
            "Invalid path. Path traversal or absolute paths are not allowed.",
        ),
    ],
)
def test_other_paths_are_rejected(url, detail):
    with pytest.raises(HTTPException) as error:
        main.DatasetPathParams(url)
    assert (error.value.status_code, error.value.detail) == (400, detail)


@pytest.mark.xfail(
    strict=True,
    reason="bug: the normalized path is checked with startswith('data') without a slash, so "
    "'data/../database/x' (normalized 'database/x') escapes to a sibling of /swi/data",
)
def test_a_sibling_folder_starting_with_data_is_rejected():
    with pytest.raises(HTTPException):
        main.DatasetPathParams("data/../database/secret.tif")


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


def test_missing_dataset_is_a_handled_error(client):
    # titiler's exception handlers turn rasterio's "cannot open" into a JSON 500 (its default
    # mapping for RasterioIOError), not a crash; the path is resolved under /swi
    response = client.get("/info", params={"url": "data/forecast/missing.tif"})
    assert response.status_code == 500
    assert (
        response.json()["detail"]
        == "/swi/data/forecast/missing.tif: No such file or directory"
    )


@pytest.fixture
def cog(tmp_path):
    path = tmp_path / "data" / "t2m.tif"
    path.parent.mkdir()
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


def test_info_and_tile_of_a_local_cog(client, cog, tmp_path, monkeypatch):
    # Serve tmp_path/data as if it were /swi/data, through the app's own validation
    def local(url):
        return main.DatasetPathParams(url).replace("file:///swi", str(tmp_path))

    main.app.dependency_overrides[main.DatasetPathParams] = local
    try:
        info = client.get("/info", params={"url": "data/t2m.tif"})
        assert info.status_code == 200
        assert (info.json()["width"], info.json()["height"]) == (256, 256)
        assert info.json()["dtype"] == "float32"

        stats = client.get("/statistics", params={"url": "data/t2m.tif"}).json()
        assert stats["b1"]["min"] == pytest.approx(-20.0)
        assert stats["b1"]["max"] == pytest.approx(5.0)

        tile = client.get(
            "/tiles/WebMercatorQuad/5/17/5.png",  # the tile over the COG
            params={
                "url": "data/t2m.tif",
                "rescale": "-20,5",
                "colormap_name": "viridis",
            },
        )
        assert tile.status_code == 200
        outside = client.get(
            "/tiles/WebMercatorQuad/5/0/0.png", params={"url": "data/t2m.tif"}
        )
        assert outside.status_code == 404  # TileOutsideBounds
        assert tile.headers["content-type"] == "image/png"
        assert tile.content[:8] == b"\x89PNG\r\n\x1a\n"

        assert client.get("/info", params={"url": "data/../main.py"}).status_code == 400
    finally:
        main.app.dependency_overrides.clear()
