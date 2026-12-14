"""Bounded loopback HTTP server (WSP 91) for the standalone Fractal Mall Engine."""

import json
import mimetypes
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import parse_qs, urlsplit

from .context import AccessControl, WaveRoomStore, build_reddog_context
from .registry import EngineRegistry


VIEWER_DIR = Path(__file__).resolve().parent / "viewer"
ALLOWED_VIEWER_FILES = {
    "/": VIEWER_DIR / "index.html",
    "/index.html": VIEWER_DIR / "index.html",
    "/engine.css": VIEWER_DIR / "engine.css",
    "/engine.js": VIEWER_DIR / "engine.js",
}

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "media-src 'self'; "
    "img-src 'self' data:; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class EngineServerState:
    """Thread-safe container holding zero-tenant engine registry, access, and registered media blobs."""

    def __init__(self, registry: Optional[EngineRegistry] = None, access_control: Optional[AccessControl] = None) -> None:
        self.registry = registry or EngineRegistry()
        self.access_control = access_control or AccessControl()
        self.wave_store = WaveRoomStore()
        self._media_map: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def register_media_from_mapped(self, mapped: Mapping[str, Any]) -> None:
        repo_root = Path(mapped["repo_root"]).resolve()
        with self._lock:
            for item in (mapped.get("media_blobs") or {}).values():
                self._media_map[item["url"]] = {"kind": "git_blob", "repo_root": repo_root, "object_id": item["object_id"]}

    def register_media_file(self, url_path: str, file_path: Path) -> None:
        if not url_path.startswith("/media/"):
            raise ValueError("media URL must live under /media/")
        resolved = Path(file_path).resolve()
        if not resolved.is_file():
            raise ValueError(f"missing media file: {resolved}")
        with self._lock:
            self._media_map[url_path] = {"kind": "file", "file_path": resolved}

    def read_media_bytes(self, url_path: str) -> Optional[bytes]:
        with self._lock:
            entry = self._media_map.get(url_path)
        if not entry:
            return None
        if entry["kind"] == "git_blob":
            return subprocess.check_output(["git", "-C", str(entry["repo_root"]), "cat-file", "blob", entry["object_id"]])
        return entry["file_path"].read_bytes()


def create_engine_server(
    state: EngineServerState,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    max_lifetime_seconds: Optional[float] = 1800.0,
) -> ThreadingHTTPServer:
    """Create a bounded loopback HTTP server with explicit allowlists and finite lifetime guard."""
    if host != "127.0.0.1":
        raise ValueError("standalone engine server binds strictly to 127.0.0.1")

    started_monotonic = time.monotonic()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, status: int, data: bytes, content_type: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _serve_media(self, path: str) -> None:
            data = state.read_media_bytes(path)
            if data is None:
                self._send_json(404, {"error": "media_not_found"})
                return
            ctype, _ = mimetypes.guess_type(path)
            content_type = ctype or "application/octet-stream"
            total = len(data)
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr[6:].split(",", 1)[0].strip()
                start_s, _, end_s = spec.partition("-")
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else total - 1
                if start < 0 or end >= total or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                chunk = data[start : end + 1]
                self._send_bytes(
                    206,
                    chunk,
                    content_type,
                    {"Accept-Ranges": "bytes", "Content-Range": f"bytes {start}-{end}/{total}"},
                )
                return
            self._send_bytes(200, data, content_type, {"Accept-Ranges": "bytes"})

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            principal = (qs.get("principal") or [self.headers.get("X-Mall-Principal") or ""])[0] or None

            if path in ALLOWED_VIEWER_FILES:
                target = ALLOWED_VIEWER_FILES[path]
                ctype, _ = mimetypes.guess_type(str(target))
                self._send_bytes(200, target.read_bytes(), f"{ctype or 'text/plain'}; charset=utf-8")
                return
            if path.startswith("/media/"):
                self._serve_media(path)
                return
            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "booted": state.registry.is_booted,
                    "revision": state.registry.revision,
                    "uptime_seconds": round(time.monotonic() - started_monotonic, 3),
                })
                return
            if path == "/api/graph":
                grants = state.access_control.granted_tiles_for(principal)
                self._send_json(200, state.registry.project_for_grants(grants))
                return
            if path == "/api/tile":
                tile_id = (qs.get("id") or [""])[0]
                res = state.access_control.get_tile(state.registry, principal, tile_id)
                self._send_json(200 if res["authorized"] else 403, res)
                return
            if path == "/api/search":
                q = (qs.get("q") or [""])[0]
                scope_id = (qs.get("scope") or [""])[0] or None
                res = state.access_control.search(state.registry, principal, q, scope_tile_id=scope_id)
                self._send_json(200 if res["authorized"] else 403, res)
                return
            if path == "/api/reddog-context":
                tile_id = (qs.get("tile_id") or [""])[0]
                caller_id = (qs.get("caller_id") or [""])[0] or None
                ctx = build_reddog_context(principal, state.registry, state.access_control, tile_id, caller_id)
                self._send_json(200 if ctx["authorized"] else 403, ctx)
                return
            if path == "/api/wave-draft":
                tenant_id = (qs.get("tenant_id") or [""])[0]
                resource_id = (qs.get("resource_id") or [""])[0]
                audience = (qs.get("audience") or [""])[0]
                if not tenant_id or not resource_id or not audience:
                    self._send_json(400, {"error": "missing_room_params"})
                    return
                res = state.wave_store.read_draft(state.registry, state.access_control, principal, tenant_id, resource_id, audience)
                self._send_json(200 if res["authorized"] else 403, res)
                return
            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            if parsed.path != "/api/wave-draft":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 16384:
                self._send_json(400, {"error": "invalid_payload_size"})
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            principal = payload.get("principal") or self.headers.get("X-Mall-Principal")
            tenant_id = payload.get("tenant_id", "")
            resource_id = payload.get("resource_id", "")
            audience = payload.get("audience", "")
            if not principal or not state.access_control.can_read_tile(state.registry, principal, resource_id):
                self._send_json(403, {"authorized": False, "saved": False})
                return
            saved = state.wave_store.save_draft(principal, tenant_id, resource_id, audience, payload.get("body", ""))
            self._send_json(200, saved)

    class _BoundedLoopbackServer(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            exc_type = sys.exc_info()[0] if "sys" in globals() else None
            if exc_type and issubclass(exc_type, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                return
            import sys as _sys
            _, exc, _ = _sys.exc_info()
            if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                return
            super().handle_error(request, client_address)

    server = _BoundedLoopbackServer((host, port), Handler)
    if max_lifetime_seconds is not None and max_lifetime_seconds > 0:
        timer = threading.Timer(max_lifetime_seconds, server.shutdown)
        timer.daemon = True
        timer.start()
        orig_close = server.server_close

        def _close_with_timer() -> None:
            timer.cancel()
            orig_close()

        server.server_close = _close_with_timer  # type: ignore[method-assign]
    return server
