"""Serving the built frontend and optional access protection (deployment helpers).

* If frontend/dist exists (or INVOICEIQ_FRONTEND_DIST points to a build) the API also serves the UI, so
  one process and one URL run everything - the browser and Server-Sent Events share an origin.
* INVOICEIQ_ACCESS_PASSWORD enables HTTP Basic auth for every request except the health check (for a
  public demo URL). The browser caches the credentials, so fetch() and EventSource keep working.
"""
from __future__ import annotations

import base64
import hmac
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import PROJECT_ROOT, Settings

OPEN_PATHS = ("/api/health",)


class BasicAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, user: str, password: str):
        super().__init__(app)
        self.expected = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    async def dispatch(self, request, call_next):
        if request.url.path in OPEN_PATHS or request.method == "OPTIONS":
            return await call_next(request)
        if not hmac.compare_digest(request.headers.get("authorization", ""), self.expected):
            return Response("Authentication required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="InvoiceIQ demo", charset="UTF-8"'})
        return await call_next(request)


def install_access_control(app: FastAPI, settings: Settings) -> None:
    if settings.access_password:
        app.add_middleware(BasicAuthMiddleware, user=settings.access_user,
                           password=settings.access_password.get_secret_value())


def mount_frontend(app: FastAPI, settings: Settings) -> Path | None:
    dist = (settings.frontend_dist or PROJECT_ROOT / "frontend" / "dist").resolve()
    index = dist / "index.html"
    if not index.is_file():
        return None

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/") or full_path == "api":
            return JSONResponse({"error": {"code": "NOT_FOUND", "message": "Not Found", "details": None}}, status_code=404)
        candidate = (dist / full_path).resolve()
        if full_path and dist in candidate.parents and candidate.is_file():
            cache = "public, max-age=31536000, immutable" if "/assets/" in candidate.as_posix() else "no-cache"
            return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})   # client-side routes

    return dist
