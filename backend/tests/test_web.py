"""Deployment helpers: the API serves the built UI (one URL) and optional HTTP Basic protection."""
from __future__ import annotations

import base64

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.main import create_app
from conftest import make_settings


def _dist(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (d / "assets" / "app-123.js").write_text("console.log(1)", encoding="utf-8")
    return d


def test_ui_is_served_with_client_side_routes(tmp_path, seeded):
    app = create_app(make_settings(tmp_path, frontend_dist=_dist(tmp_path)))
    with TestClient(app) as c:
        assert "id=root" in c.get("/").text
        assert "id=root" in c.get("/runs/some-run-id").text            # deep link -> SPA
        js = c.get("/assets/app-123.js")
        assert js.status_code == 200 and "immutable" in js.headers["cache-control"]
        assert c.get("/../backend/app/config.py").status_code in (200, 404) and "SecretStr" not in c.get("/../backend/app/config.py").text
        r = c.get("/api/does-not-exist")
        assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
        assert c.get("/api/health").json()["status"] == "ok"
    app.state.engine.dispose()


def test_access_password_protects_everything_but_health(tmp_path, seeded):
    app = create_app(make_settings(tmp_path, access_password=SecretStr("s3cret"), frontend_dist=_dist(tmp_path)))
    good = {"Authorization": "Basic " + base64.b64encode(b"demo:s3cret").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"demo:wrong").decode()}
    with TestClient(app) as c:
        assert c.get("/api/health").status_code == 200
        for path in ("/", "/api/runs", "/api/vendors", "/api/runs/x/events?stream=true"):
            r = c.get(path)
            assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
        assert c.get("/api/vendors", headers=bad).status_code == 401
        assert c.get("/api/vendors", headers=good).status_code == 200
        assert "id=root" in c.get("/", headers=good).text
    app.state.engine.dispose()
