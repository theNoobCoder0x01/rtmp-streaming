"""Public file serving and optional anonymous HLS viewer identification."""

import ipaddress
from pathlib import Path
import re
import secrets
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool


COOKIE_NAME = "stream_viewer"
BROWSER_ID = re.compile(r"[A-Za-z0-9_-]{43}")


class PublicViewer:
    def __init__(self, html_root="/usr/local/nginx/html"):
        self.html_root = Path(html_root).resolve()
        self.on_hls_request = None

    @staticmethod
    def browser_id(request):
        candidate = request.cookies.get(COOKIE_NAME, "")
        return candidate if BROWSER_ID.fullmatch(candidate) else None

    async def protect_internal(self, request: Request, call_next):
        # Public viewing must not expose RTMP callbacks or trust forged IP headers.
        if request.url.path.startswith("/internal/"):
            try:
                local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
            except ValueError:
                local = False
            if not local or request.headers.get("x-internal-rtmp") != "1":
                return Response(status_code=404)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def serve_file(self, request: Request, file_path: str):
        if file_path == "stat":
            return Response(headers={"X-Accel-Redirect": "/_stream_stats"})
        parts = file_path.split("/")
        if any(part in (".", "..") for part in parts) or "\\" in file_path or "\x00" in file_path:
            return Response(status_code=404)
        if parts[0] in {"hls", "hls1", "hls2", "hls3", "hls4", "hls5"}:
            if len(parts) < 2 or Path(file_path).suffix not in (".m3u8", ".ts"):
                return Response(status_code=404)
            if self.on_hls_request and request.method == "GET":
                await self.on_hls_request(request, file_path, self.browser_id(request))
            return Response(headers={"X-Accel-Redirect": "/_stream_hls/" + quote(file_path, safe="/")})
        path = (self.html_root / (file_path or "index.html")).resolve()
        try:
            relative = path.relative_to(self.html_root.resolve())
        except ValueError:
            return Response(status_code=404)
        if not path.is_file():
            return Response(status_code=404)
        if path.suffix == ".html":
            document = await run_in_threadpool(path.read_text)
            response = HTMLResponse(document)
            # This cookie identifies a browser for monitoring only. It never
            # grants access. Clients that decline cookies still receive media.
            if request.method == "GET" and not self.browser_id(request):
                response.set_cookie(COOKIE_NAME, secrets.token_urlsafe(32),
                                    httponly=True, samesite="lax",
                                    secure=request.url.scheme == "https")
            return response
        return Response(headers={"X-Accel-Redirect": "/_stream_files/" + quote(relative.as_posix(), safe="/")})

    def install(self, app):
        app.middleware("http")(self.protect_internal)
        # Install after the API so this fallback cannot hide its routes.
        app.add_api_route("/{file_path:path}", self.serve_file, methods=["GET", "HEAD"])
