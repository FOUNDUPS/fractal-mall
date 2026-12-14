"""Bounded loopback HTTP server (WSP 91) for the standalone Fractal Mall Engine + WAVE module."""

import json
import mimetypes
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence
from urllib.parse import parse_qs, urlsplit

from .context import AccessControl, WaveRoomStore, build_reddog_context
from .registry import EngineRegistry
from .wave.access import WaveAccessController
from .wave.contracts import (
    WaveAction,
    WaveAuthDenied,
    WaveError,
    WaveInvalidOperation,
    WaveletDelta,
    WaveletName,
    SourceAnchor,
)
from .wave.kitchen import KitchenWaveWorkflow
from .wave.service import WaveService
from .wave.store import SQLiteWaveStore


VIEWER_DIR = Path(__file__).resolve().parent / "viewer"
ALLOWED_VIEWER_FILES = {
    "/": VIEWER_DIR / "index.html",
    "/index.html": VIEWER_DIR / "index.html",
    "/engine.css": VIEWER_DIR / "engine.css",
    "/engine.js": VIEWER_DIR / "engine.js",
    "/wave_panel.css": VIEWER_DIR / "wave_panel.css",
    "/wave_panel.js": VIEWER_DIR / "wave_panel.js",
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


def _norm_audience(raw: str) -> str:
    val = (raw or "public").strip()
    if val == "private":
        return "private_principal"
    return val


def _parse_int(raw: Any, label: str, *, default: Optional[int] = None) -> int:
    if raw is None or raw == "":
        if default is not None:
            return default
        raise WaveInvalidOperation(f"Missing {label}.")
    if isinstance(raw, bool):
        raise WaveInvalidOperation(f"Invalid {label}.")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise WaveInvalidOperation(f"Invalid {label}.") from exc


def _build_room_view_payload(
    *,
    service: WaveService,
    principal: Optional[str],
    name: WaveletName,
    open_res: Mapping[str, Any],
    resource_owner_tenant: Optional[str] = None,
) -> Dict[str, Any]:
    snap = open_res.get("snapshot") or {}
    can_write = False
    if principal:
        try:
            service._auth.authorize_wave_action(
                principal_id=principal,
                name=name,
                action=WaveAction.POST_BLIP,
                resource_owner_tenant=resource_owner_tenant,
            )
            can_write = True
        except WaveAuthDenied:
            can_write = False
    ver = int(snap.get("version", 0))
    return {
        "authorized": True,
        "policy_revision": open_res.get("policy_revision", service._auth.policy_revision),
        "reference_only": bool(open_res.get("reference_only", False)),
        "canWrite": can_write,
        "readOnly": not can_write,
        "wavelet": open_res.get("wavelet") or name.to_dict(),
        "version": ver,
        "live_version": ver,
        "history_hash": snap.get("history_hash", ""),
        "participants": list(snap.get("participants") or ()),
        "blips": dict(snap.get("blips") or {}),
        "threads": dict(snap.get("threads") or {}),
        "attachments": list(snap.get("attachments") or ()),
        "gadgets": dict(snap.get("gadgets") or {}),
    }


class EngineServerState:
    """Thread-safe container holding zero-tenant engine registry, access, WAVE service, and media blobs."""

    def __init__(
        self,
        registry: Optional[EngineRegistry] = None,
        access_control: Optional[AccessControl] = None,
        *,
        wave_db_path: Path | str = ":memory:",
        denied_storage_prefixes: Sequence[str] = (),
    ) -> None:
        self.registry = registry or EngineRegistry()
        self.access_control = access_control or AccessControl()
        self.wave_db = SQLiteWaveStore(wave_db_path, denied_prefixes=denied_storage_prefixes)
        self.wave_store = WaveRoomStore(store=self.wave_db)
        self.wave_auth = WaveAccessController(self.wave_db)
        self.wave_service = WaveService(self.wave_db, self.wave_auth)
        self.kitchen_workflow = KitchenWaveWorkflow(wave_db_path)
        self._media_map: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self.wave_db.close()
        self.kitchen_workflow.close()

    def register_media_from_mapped(self, mapped: Mapping[str, Any]) -> None:
        repo_root = Path(mapped["repo_root"]).resolve()
        tiles = ((mapped.get("graph") or {}).get("tiles") or {}).values()
        url_to_tile: Dict[str, str] = {}
        for t in tiles:
            meta = t.get("metadata") or {}
            murl = meta.get("media_url")
            if isinstance(murl, str) and murl:
                url_to_tile[murl] = t["tile_id"]
        with self._lock:
            for item in (mapped.get("media_blobs") or {}).values():
                self._media_map[item["url"]] = {
                    "kind": "git_blob",
                    "repo_root": repo_root,
                    "object_id": item["object_id"],
                    "tile_id": url_to_tile.get(item["url"]),
                }

    def register_media_file(self, url_path: str, file_path: Path, *, tile_id: Optional[str] = None) -> None:
        if not url_path.startswith("/media/"):
            raise ValueError("media URL must live under /media/")
        resolved = Path(file_path).resolve()
        if not resolved.is_file():
            raise ValueError(f"missing media file: {resolved}")
        with self._lock:
            self._media_map[url_path] = {"kind": "file", "file_path": resolved, "tile_id": tile_id}

    def media_tile_id(self, url_path: str) -> Optional[str]:
        with self._lock:
            entry = self._media_map.get(url_path)
            return entry.get("tile_id") if entry else None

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
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, status: int, data: bytes, content_type: str, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self, max_bytes: int = 65536) -> Optional[Dict[str, Any]]:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_json(400, {"error": "invalid_content_length"})
                return None
            if length <= 0 or length > max_bytes:
                self._send_json(400, {"error": "invalid_payload_size"})
                return None
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "invalid_json"})
                return None
            if not isinstance(payload, dict):
                self._send_json(400, {"error": "invalid_json_object"})
                return None
            return payload

        def _serve_media(self, path: str, *, principal: Optional[str]) -> None:
            tile_id = state.media_tile_id(path)
            if tile_id and not state.access_control.can_read_tile(state.registry, principal, tile_id):
                self._send_json(403, {"authorized": False, "error": "DENIED_OR_UNAVAILABLE"})
                return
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
                try:
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else total - 1
                except ValueError:
                    self._send_json(400, {"error": "invalid_range_header"})
                    return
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

        def _wavelet_from_params(self, params: Mapping[str, Any]) -> WaveletName:
            tenant_id = str(params.get("tenant_id") or "")
            resource_id = str(params.get("context_resource_id") or params.get("resource_id") or "")
            audience_policy = _norm_audience(str(params.get("audience_policy") or params.get("audience") or "public"))
            thread_id = str(params.get("thread_id") or "main")
            return WaveletName(
                tenant_id=tenant_id,
                context_resource_id=resource_id,
                audience_policy=audience_policy,
                thread_id=thread_id,
            )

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
                self._serve_media(path, principal=principal)
                return
            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "booted": state.registry.is_booted,
                    "revision": state.registry.revision,
                    "wave_policy_revision": state.wave_auth.policy_revision,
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

            try:
                if path == "/api/wave/room":
                    flat = {k: (v[0] if v else "") for k, v in qs.items()}
                    name = self._wavelet_from_params(flat)
                    owner_tenant = flat.get("resource_owner_tenant") or None
                    open_res = state.wave_service.open_room(principal, name, resource_owner_tenant=owner_tenant)
                    self._send_json(
                        200,
                        _build_room_view_payload(
                            service=state.wave_service,
                            principal=principal,
                            name=name,
                            open_res=open_res,
                            resource_owner_tenant=owner_tenant,
                        ),
                    )
                    return

                if path == "/api/wave/playback":
                    flat = {k: (v[0] if v else "") for k, v in qs.items()}
                    name = self._wavelet_from_params(flat)
                    owner_tenant = flat.get("resource_owner_tenant") or None
                    try:
                        target_ver = int(flat.get("version") or "0")
                    except ValueError:
                        raise WaveInvalidOperation("Invalid version parameter.")
                    live_res = state.wave_service.open_room(principal, name, resource_owner_tenant=owner_tenant)
                    live_ver = int((live_res.get("snapshot") or {}).get("version", 0))
                    pb_res = state.wave_service.playback(
                        principal, name, target_ver, resource_owner_tenant=owner_tenant
                    )
                    payload = _build_room_view_payload(
                        service=state.wave_service,
                        principal=principal,
                        name=name,
                        open_res=pb_res,
                        resource_owner_tenant=owner_tenant,
                    )
                    payload["live_version"] = live_ver
                    payload["isPlayback"] = target_ver < live_ver
                    self._send_json(200, payload)
                    return

                if path == "/api/wave/catchup":
                    flat = {k: (v[0] if v else "") for k, v in qs.items()}
                    name = self._wavelet_from_params(flat)
                    owner_tenant = flat.get("resource_owner_tenant") or None
                    try:
                        since_ver = int(flat.get("since_version") or "0")
                    except ValueError:
                        raise WaveInvalidOperation("Invalid since_version parameter.")
                    self._send_json(
                        200,
                        state.wave_service.catch_up(
                            principal, name, since_ver, resource_owner_tenant=owner_tenant
                        ),
                    )
                    return

                if path == "/api/wave/search":
                    q = (qs.get("q") or [""])[0]
                    raw_cands = (qs.get("candidates") or [""])[0]
                    owner_tenant = (qs.get("resource_owner_tenant") or [""])[0] or None
                    candidates = []
                    if raw_cands:
                        for uri in raw_cands.split(","):
                            u = uri.strip()
                            if u:
                                candidates.append(WaveletName.from_uri(u))
                    elif principal:
                        for grant in state.wave_auth.list_active_grants_for_principal(principal):
                            candidates.append(WaveletName.from_uri(grant["wavelet_uri"]))
                    self._send_json(
                        200,
                        state.wave_service.scoped_search(
                            principal, q, candidates, resource_owner_tenant=owner_tenant
                        ),
                    )
                    return

                if path == "/api/wave/draft":
                    flat = {k: (v[0] if v else "") for k, v in qs.items()}
                    name = self._wavelet_from_params(flat)
                    anchor_key = flat.get("anchor_key") or "root"
                    owner_tenant = flat.get("resource_owner_tenant") or None
                    draft_body = state.wave_service.read_draft(
                        principal, name, anchor_key, resource_owner_tenant=owner_tenant
                    )
                    self._send_json(200, {"authorized": True, "draft": draft_body, "sent": False})
                    return

                if path == "/api/wave/kitchen":
                    if not principal:
                        raise WaveAuthDenied("Access denied or resource unavailable.")
                    ticket_id = (qs.get("ticket_id") or [""])[0]
                    if not ticket_id:
                        raise WaveInvalidOperation("Missing ticket_id.")
                    self._send_json(200, {"ok": True, "ticket": state.kitchen_workflow.get_ticket_state(ticket_id)})
                    return
            except WaveAuthDenied:
                self._send_json(403, {"authorized": False, "ok": False, "error": "DENIED_OR_UNAVAILABLE", "reason": "Access denied or resource unavailable."})
                return
            except WaveError as exc:
                self._send_json(exc.http_status, {"authorized": False, "ok": False, "error": exc.code, "reason": str(exc)})
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            parsed = urlsplit(self.path)
            path = parsed.path
            payload = self._read_json_body()
            if payload is None:
                return

            if path == "/api/wave-draft":
                principal = payload.get("principal") or self.headers.get("X-Mall-Principal")
                tenant_id = payload.get("tenant_id", "")
                resource_id = payload.get("resource_id", "")
                audience = payload.get("audience", "")
                lookup = state.access_control.get_tile(state.registry, principal, resource_id) if principal else {"authorized": False}
                if not principal or not lookup["authorized"] or lookup["tile"].get("owner_namespace") != tenant_id:
                    self._send_json(403, {"authorized": False, "saved": False})
                    return
                try:
                    saved = state.wave_store.save_draft(principal, tenant_id, resource_id, audience, payload.get("body", ""))
                except (ValueError, WaveInvalidOperation) as exc:
                    self._send_json(400, {"authorized": False, "saved": False, "error": str(exc)})
                    return
                self._send_json(200, saved)
                return

            principal = payload.get("principal") or self.headers.get("X-Mall-Principal") or None

            try:
                if path == "/api/wave/draft":
                    name = self._wavelet_from_params(payload)
                    anchor_key = str(payload.get("anchor_key") or "root")
                    owner_tenant = payload.get("resource_owner_tenant") or None
                    saved = state.wave_service.save_draft(
                        principal,
                        name,
                        anchor_key,
                        payload.get("body", ""),
                        resource_owner_tenant=owner_tenant,
                    )
                    self._send_json(200, saved)
                    return

                if path == "/api/wave/delta":
                    name = self._wavelet_from_params(payload)
                    owner_tenant = payload.get("resource_owner_tenant") or None
                    raw_anchor = payload.get("source_anchor")
                    anchor = None
                    if isinstance(raw_anchor, Mapping):
                        anchor = SourceAnchor(
                            foundup_id=str(raw_anchor.get("foundup_id") or name.tenant_id),
                            tile_id=str(raw_anchor.get("tile_id") or name.context_resource_id),
                            level=_parse_int(raw_anchor.get("level"), "source_anchor.level", default=0),
                            source_revision=raw_anchor.get("source_revision"),
                            anchor_ref=raw_anchor.get("anchor_ref"),
                        )
                    delta = WaveletDelta(
                        wavelet_name=name,
                        base_version=_parse_int(payload.get("base_version"), "base_version", default=0),
                        actor_id=str(principal or ""),
                        actor_kind=str(payload.get("actor_kind") or "human"),
                        client_op_id=str(payload.get("client_op_id") or ""),
                        ops=tuple(payload.get("ops") or ()),
                        source_anchor=anchor,
                    )
                    receipt = state.wave_service.submit_delta(
                        principal, delta, resource_owner_tenant=owner_tenant
                    )
                    open_res = state.wave_service.open_room(
                        principal, name, resource_owner_tenant=owner_tenant
                    )
                    room_payload = _build_room_view_payload(
                        service=state.wave_service,
                        principal=principal,
                        name=name,
                        open_res=open_res,
                        resource_owner_tenant=owner_tenant,
                    )
                    self._send_json(200, {"ok": True, "receipt": receipt, "room": room_payload})
                    return

                if path == "/api/wave/kitchen":
                    if not principal:
                        raise WaveAuthDenied("Access denied or resource unavailable.")
                    ticket = state.kitchen_workflow.submit_command(
                        command=str(payload.get("command") or ""),
                        ticket_id=str(payload.get("ticket_id") or ""),
                        actor_principal_id=str(principal),
                        actor_agent_id=str(payload.get("actor_agent_id") or principal),
                        actor_session_id=str(payload.get("actor_session_id") or "http_session"),
                        expected_revision=_parse_int(payload.get("expected_revision"), "expected_revision", default=0),
                        idempotency_key=str(payload.get("idempotency_key") or ""),
                        payload=payload.get("payload") or {},
                    )
                    self._send_json(200, {"ok": True, "ticket": ticket})
                    return
            except WaveAuthDenied:
                self._send_json(403, {"authorized": False, "ok": False, "error": "DENIED_OR_UNAVAILABLE", "reason": "Access denied or resource unavailable."})
                return
            except WaveError as exc:
                self._send_json(exc.http_status, {"authorized": False, "ok": False, "error": exc.code, "reason": str(exc)})
                return

            self._send_json(404, {"error": "not_found"})

    class _BoundedLoopbackServer(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            _, exc, _ = sys.exc_info()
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
