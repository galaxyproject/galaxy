import pytest
from fastapi import (
    FastAPI,
    Request,
)
from routes import Mapper
from starlette.testclient import TestClient

from galaxy.webapps.base.api import build_route_name_index
from galaxy.webapps.galaxy.api import (
    fix_url_for,
    GalaxyASGIRequest,
    UrlBuilder,
)


@pytest.mark.parametrize(
    "qualified, expected_url",
    [
        (True, "https://galaxy.example.org/wsgi_only?id=1"),
        (False, "/wsgi_only?id=1"),
    ],
)
def test_url_of_route_not_registered_with_fastapi(qualified, expected_url):
    app = FastAPI()

    @app.get("/built_url")
    def built_url(request: Request) -> str:
        fix_url_for(Mapper(), GalaxyASGIRequest(request))
        return UrlBuilder(request)("/wsgi_only", id="1", qualified=qualified)

    app.state.route_name_index = build_route_name_index(app)

    response = TestClient(app, base_url="https://galaxy.example.org").get("/built_url")

    assert response.json() == expected_url
