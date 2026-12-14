"""Quarantined secure attachment pipeline for wave.v1 (stdlib-only).

Zero-tenant portable boundary: pure Python standard library implementation with
magic-byte MIME verification, header-only image dimension parsing (no pixel
decompression), active-markup/executable rejection, fail-closed scanner port,
non-app-origin asset URL enforcement, short-lived HMAC-SHA256 download tokens,
immediate payload zeroing on deletion/purge, and security response headers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import struct
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

from .contracts import (
    MAX_ATTACHMENT_BYTES,
    WaveAction,
    WaveAuthDenied,
    WaveAuthPort,
    WaveBoundaryViolation,
    WaveInvalidOperation,
    WaveletName,
    assert_no_prototype_keys,
    canonical_json,
    sha256_hex,
)

MAX_IMAGE_WIDTH = 4096
MAX_IMAGE_HEIGHT = 4096
MAX_IMAGE_PIXELS = 12_000_000
MAX_DOWNLOAD_TOKEN_TTL_SECONDS = 60
DEFAULT_RETENTION_SECONDS = 86400
MAX_FILENAME_LENGTH = 128

ALLOWED_ATTACHMENT_MIMES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/webp",
        "application/pdf",
        "text/plain",
        "application/json",
    }
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
_PDF_SIGNATURE = b"%PDF-"
_ELF_SIGNATURE = b"\x7fELF"
_PE_MZ_SIGNATURE = b"MZ"
_ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

_JPEG_SOF_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)

_ACTIVE_MARKUP_RE = re.compile(
    r"<\s*(?:script|svg|html)\b|<!\s*doctype\s+html\b",
    re.IGNORECASE,
)

_SAFE_FILENAME_CHAR_RE = re.compile(r"[^A-Za-z0-9._-]")
_DEFAULT_APP_ORIGINS = ("https://app.invalid", "http://app.invalid")
_OPAQUE_DENIED_MSG = "Access denied or resource unavailable."


@runtime_checkable
class AttachmentScannerPort(Protocol):
    """Port for scanning staged attachment payloads before promotion to READY."""

    def scan(
        self,
        raw_bytes: bytes,
        *,
        detected_mime: str,
        sha256_digest: str,
    ) -> Mapping[str, Any]:
        """Return {'verdict': 'CLEAN'|'INFECTED'|'SUSPICIOUS'|'ERROR', 'detail': str}."""
        ...


@dataclass(frozen=True, slots=True)
class AttachmentRecord:
    """Immutable metadata view of a staged, quarantined, ready, deleted, or expired attachment."""

    attachment_id: str
    wavelet_uri: str
    tenant_id: str
    principal_id: str
    filename: str
    claimed_mime: str
    detected_mime: Optional[str]
    size_bytes: int
    sha256_digest: str
    width: Optional[int]
    height: Optional[int]
    status: str
    scanner_verdict: Optional[str]
    scanner_detail: Optional[str]
    rejection_reason: Optional[str]
    created_at: float
    expires_at: float
    deleted: bool = False
    deleted_at: Optional[float] = None
    policy_revision: int = 0
    resource_owner_tenant: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "attachment_id": self.attachment_id,
            "wavelet_uri": self.wavelet_uri,
            "tenant_id": self.tenant_id,
            "principal_id": self.principal_id,
            "filename": self.filename,
            "claimed_mime": self.claimed_mime,
            "detected_mime": self.detected_mime,
            "size_bytes": self.size_bytes,
            "sha256_digest": self.sha256_digest,
            "width": self.width,
            "height": self.height,
            "status": self.status,
            "scanner_verdict": self.scanner_verdict,
            "scanner_detail": self.scanner_detail,
            "rejection_reason": self.rejection_reason,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "deleted": self.deleted,
            "deleted_at": self.deleted_at,
            "policy_revision": self.policy_revision,
            "resource_owner_tenant": self.resource_owner_tenant,
        }


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment:
        raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
    padding = "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode((segment + padding).encode("ascii"))
    except Exception as exc:
        raise WaveAuthDenied(_OPAQUE_DENIED_MSG) from exc


def _normalize_origin(url: str) -> Tuple[str, str]:
    if not isinstance(url, str) or not url.strip():
        raise WaveInvalidOperation("Origin URL must be a non-empty string.")
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http") or not parsed.netloc:
        raise WaveInvalidOperation("Asset base URL must use http(s) with an explicit host.")
    if parsed.username or parsed.password:
        raise WaveInvalidOperation("Credentials in asset base URL are forbidden.")
    if parsed.query or parsed.fragment:
        raise WaveInvalidOperation("Query and fragment are forbidden in asset base URL.")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise WaveInvalidOperation("Asset base URL missing hostname.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise WaveInvalidOperation("Invalid port in asset base URL.") from exc
    if port is None:
        port_str = ""
    elif (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        port_str = ""
    else:
        port_str = f":{port}"
    return scheme, f"{hostname}{port_str}"


def sanitize_filename(filename: Any) -> str:
    """Strip path traversal and control characters, returning a safe basename."""
    if not isinstance(filename, str):
        raise WaveInvalidOperation("Attachment filename must be a string.")
    cleaned_chars: List[str] = []
    for ch in filename:
        code = ord(ch)
        if code < 32 or code == 127 or (0xD800 <= code <= 0xDFFF):
            continue
        cleaned_chars.append(ch)
    cleaned = "".join(cleaned_chars).replace("\\", "/")
    segments = [seg.strip() for seg in cleaned.split("/") if seg.strip() and seg.strip() not in (".", "..")]
    if not segments:
        raise WaveInvalidOperation("Attachment filename resolves to an empty basename.")
    basename = segments[-1].lstrip(".")
    if not basename:
        raise WaveInvalidOperation("Attachment filename must not be dot-only.")
    safe = _SAFE_FILENAME_CHAR_RE.sub("_", basename)
    safe = safe.lstrip(".")
    if not safe:
        raise WaveInvalidOperation("Attachment filename contains no safe characters.")
    if len(safe) > MAX_FILENAME_LENGTH:
        if "." in safe:
            stem, ext = safe.rsplit(".", 1)
            ext_suffix = f".{ext[:16]}"
            keep = max(1, MAX_FILENAME_LENGTH - len(ext_suffix))
            safe = f"{stem[:keep]}{ext_suffix}"
        else:
            safe = safe[:MAX_FILENAME_LENGTH]
    return safe


def _normalize_claimed_mime(claimed_mime: Any) -> str:
    if not isinstance(claimed_mime, str) or not claimed_mime.strip():
        raise WaveInvalidOperation("claimed_mime must be a non-empty string.")
    parts = [p.strip() for p in claimed_mime.split(";")]
    base = parts[0].lower()
    if base not in ALLOWED_ATTACHMENT_MIMES:
        raise WaveInvalidOperation(f"Unsupported or disallowed MIME type: {base!r}.")
    for param in parts[1:]:
        if not param:
            continue
        lowered = param.lower()
        if lowered.startswith("charset="):
            charset = lowered.split("=", 1)[1].strip().strip('"').strip("'")
            if charset not in ("utf-8", "utf8"):
                raise WaveInvalidOperation(f"Unsupported charset parameter: {charset!r}.")
    return base


def _validate_image_dimensions(width: int, height: int) -> Tuple[int, int]:
    if width <= 0 or height <= 0:
        raise WaveInvalidOperation("Image dimensions must be positive.")
    if width > MAX_IMAGE_WIDTH or height > MAX_IMAGE_HEIGHT:
        raise WaveInvalidOperation(
            f"Image dimensions {width}x{height} exceed {MAX_IMAGE_WIDTH}x{MAX_IMAGE_HEIGHT}."
        )
    if width * height > MAX_IMAGE_PIXELS:
        raise WaveInvalidOperation(
            f"Image pixel count {width * height} exceeds cap {MAX_IMAGE_PIXELS}."
        )
    return width, height


def _parse_png_dimensions(raw_bytes: bytes) -> Tuple[int, int]:
    if len(raw_bytes) < 29:
        raise WaveInvalidOperation("Truncated PNG header.")
    ihdr_len, chunk_type = struct.unpack(">I4s", raw_bytes[8:16])
    if ihdr_len != 13 or chunk_type != b"IHDR":
        raise WaveInvalidOperation("Invalid PNG IHDR chunk.")
    width, height = struct.unpack(">II", raw_bytes[16:24])
    return _validate_image_dimensions(width, height)


def _parse_jpeg_dimensions(raw_bytes: bytes) -> Tuple[int, int]:
    offset = 2
    length = len(raw_bytes)
    while offset < length:
        if raw_bytes[offset] != 0xFF:
            raise WaveInvalidOperation("Invalid JPEG marker framing.")
        while offset < length and raw_bytes[offset] == 0xFF:
            offset += 1
        if offset >= length:
            break
        marker = raw_bytes[offset]
        offset += 1
        if marker == 0x00:
            continue
        if marker == 0xD9:
            break
        if marker == 0x01 or (0xD0 <= marker <= 0xD7) or marker == 0xD8:
            continue
        if marker == 0xDA:
            break
        if offset + 2 > length:
            raise WaveInvalidOperation("Truncated JPEG marker segment.")
        (seg_len,) = struct.unpack(">H", raw_bytes[offset : offset + 2])
        if seg_len < 2 or offset + seg_len > length:
            raise WaveInvalidOperation("Invalid JPEG marker segment length.")
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7:
                raise WaveInvalidOperation("Truncated JPEG SOF segment.")
            height, width = struct.unpack(">HH", raw_bytes[offset + 3 : offset + 7])
            return _validate_image_dimensions(width, height)
        offset += seg_len
    raise WaveInvalidOperation("JPEG missing SOF dimension header.")


def _parse_webp_dimensions(raw_bytes: bytes) -> Tuple[int, int]:
    if len(raw_bytes) < 20 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WEBP":
        raise WaveInvalidOperation("Invalid WebP RIFF container.")
    offset = 12
    length = len(raw_bytes)
    while offset + 8 <= length:
        chunk_id = raw_bytes[offset : offset + 4]
        (chunk_size,) = struct.unpack("<I", raw_bytes[offset + 4 : offset + 8])
        data_start = offset + 8
        if data_start + chunk_size > length:
            raise WaveInvalidOperation("Truncated WebP chunk.")
        chunk_data = raw_bytes[data_start : data_start + chunk_size]
        if chunk_id == b"VP8 ":
            if len(chunk_data) < 10:
                raise WaveInvalidOperation("Truncated WebP VP8 header.")
            if (chunk_data[0] & 0x01) != 0:
                raise WaveInvalidOperation("WebP VP8 payload is not a keyframe.")
            if chunk_data[3:6] != b"\x9d\x01\x2a":
                raise WaveInvalidOperation("Invalid WebP VP8 start code.")
            raw_w, raw_h = struct.unpack("<HH", chunk_data[6:10])
            return _validate_image_dimensions(raw_w & 0x3FFF, raw_h & 0x3FFF)
        if chunk_id == b"VP8L":
            if len(chunk_data) < 5 or chunk_data[0] != 0x2F:
                raise WaveInvalidOperation("Invalid WebP VP8L header.")
            (bits,) = struct.unpack("<I", chunk_data[1:5])
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return _validate_image_dimensions(width, height)
        if chunk_id == b"VP8X":
            if len(chunk_data) < 10:
                raise WaveInvalidOperation("Truncated WebP VP8X header.")
            width = int.from_bytes(chunk_data[4:7], "little") + 1
            height = int.from_bytes(chunk_data[7:10], "little") + 1
            return _validate_image_dimensions(width, height)
        offset = data_start + chunk_size + (chunk_size & 1)
    raise WaveInvalidOperation("WebP missing VP8/VP8L/VP8X dimension chunk.")


def _reject_disguised_prefix(raw_bytes: bytes) -> None:
    if raw_bytes.startswith(_ELF_SIGNATURE):
        raise WaveInvalidOperation("Executable ELF payload rejected.")
    if raw_bytes.startswith(_PE_MZ_SIGNATURE):
        raise WaveInvalidOperation("Executable PE/MZ payload rejected.")
    if raw_bytes.startswith(_ZIP_SIGNATURES):
        raise WaveInvalidOperation("Archive ZIP payload rejected.")

    sample = raw_bytes[:512]
    if sample.startswith(b"\xef\xbb\xbf"):
        sample = sample[3:]
    sample_text = sample.decode("utf-8", errors="ignore").lstrip(" \t\r\n")
    if _ACTIVE_MARKUP_RE.match(sample_text):
        raise WaveInvalidOperation("Disguised HTML/SVG active markup rejected.")


def _validate_plain_text(raw_bytes: bytes) -> None:
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WaveInvalidOperation("text/plain payload must be valid strict UTF-8.") from exc
    for ch in text:
        code = ord(ch)
        if code == 0 or (code < 32 and ch not in ("\n", "\r", "\t")) or code == 0x7F:
            raise WaveInvalidOperation("text/plain payload contains forbidden control or null bytes.")
        if 0xD800 <= code <= 0xDFFF:
            raise WaveInvalidOperation("text/plain payload contains lone surrogates.")
    if _ACTIVE_MARKUP_RE.search(text):
        raise WaveInvalidOperation("text/plain payload contains forbidden HTML/SVG active markup.")


def _reject_json_constant(constant: str) -> Any:
    raise WaveInvalidOperation(f"Non-standard JSON constant {constant!r} is forbidden.")


def _validate_json_payload(raw_bytes: bytes) -> None:
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WaveInvalidOperation("application/json payload must be valid strict UTF-8.") from exc
    if "\x00" in text:
        raise WaveInvalidOperation("application/json payload must not contain null bytes.")
    stripped = text.lstrip("\ufeff \t\r\n")
    if stripped.startswith("<"):
        raise WaveInvalidOperation("Disguised HTML/SVG markup rejected for application/json.")
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except WaveInvalidOperation:
        raise
    except Exception as exc:
        raise WaveInvalidOperation("Invalid JSON payload.") from exc
    assert_no_prototype_keys(parsed)


def inspect_attachment_payload(
    raw_bytes: bytes,
    *,
    claimed_mime: str,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
) -> Tuple[str, Optional[int], Optional[int]]:
    """Inspect magic bytes, headers, and structural bounds without image decompression."""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise WaveInvalidOperation("Attachment payload must be bytes.")
    payload = bytes(raw_bytes)
    if not payload:
        raise WaveInvalidOperation("Attachment payload must not be empty.")
    if len(payload) > max_bytes:
        raise WaveInvalidOperation(f"Attachment size {len(payload)} exceeds max {max_bytes} bytes.")

    normalized_claimed = _normalize_claimed_mime(claimed_mime)
    _reject_disguised_prefix(payload)

    detected_mime: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None

    if payload.startswith(_PNG_SIGNATURE):
        detected_mime = "image/png"
        width, height = _parse_png_dimensions(payload)
    elif payload.startswith(_JPEG_SIGNATURE):
        detected_mime = "image/jpeg"
        width, height = _parse_jpeg_dimensions(payload)
    elif payload.startswith(b"RIFF") and len(payload) >= 12 and payload[8:12] == b"WEBP":
        detected_mime = "image/webp"
        width, height = _parse_webp_dimensions(payload)
    elif payload.startswith(_PDF_SIGNATURE):
        if len(payload) < 8:
            raise WaveInvalidOperation("Truncated PDF header.")
        detected_mime = "application/pdf"

    if detected_mime is not None:
        if detected_mime != normalized_claimed:
            raise WaveInvalidOperation(
                f"Claimed MIME {normalized_claimed!r} does not match detected magic MIME {detected_mime!r}."
            )
        return detected_mime, width, height

    if normalized_claimed in ("image/png", "image/jpeg", "image/webp", "application/pdf"):
        raise WaveInvalidOperation(
            f"Payload magic bytes do not match claimed binary MIME {normalized_claimed!r}."
        )

    if normalized_claimed == "application/json":
        _validate_json_payload(payload)
        return "application/json", None, None

    _validate_plain_text(payload)
    return "text/plain", None, None


def _build_security_headers(record: AttachmentRecord) -> Dict[str, str]:
    assert record.detected_mime is not None
    return {
        "Content-Type": record.detected_mime,
        "Content-Disposition": f'attachment; filename="{record.filename}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
        "Digest": f"sha-256={record.sha256_digest}",
        "Cache-Control": "private, no-store",
    }


class AttachmentQuarantinePipeline:
    """Quarantined attachment staging, scanning, signed download, and purge pipeline."""

    def __init__(
        self,
        *,
        signing_secret: Optional[bytes] = None,
        app_origins: Sequence[str] = _DEFAULT_APP_ORIGINS,
        time_provider: Callable[[], float] = time.time,
        max_bytes: int = MAX_ATTACHMENT_BYTES,
    ) -> None:
        if signing_secret is None:
            self._signing_secret = secrets.token_bytes(32)
        else:
            if not isinstance(signing_secret, bytes) or len(signing_secret) < 16:
                raise WaveInvalidOperation("signing_secret must be bytes of length >= 16.")
            self._signing_secret = signing_secret
        self._app_origins = frozenset(_normalize_origin(origin) for origin in app_origins)
        self._time_provider = time_provider
        self._max_bytes = int(max_bytes)
        self._lock = threading.RLock()
        self._records: Dict[str, AttachmentRecord] = {}
        self._payloads: Dict[str, bytearray] = {}

    def _current_now(self, now: Optional[float]) -> float:
        return float(self._time_provider()) if now is None else float(now)

    def _coerce_wavelet(self, wavelet_name: WaveletName | str) -> WaveletName:
        if isinstance(wavelet_name, WaveletName):
            return wavelet_name
        if isinstance(wavelet_name, str):
            return WaveletName.from_uri(wavelet_name)
        raise WaveInvalidOperation("wavelet_name must be a WaveletName or wave:// URI string.")

    def _store_failed_record(self, record: AttachmentRecord) -> None:
        with self._lock:
            self._records[record.attachment_id] = record
            buf = self._payloads.pop(record.attachment_id, None)
            if buf is not None:
                for i in range(len(buf)):
                    buf[i] = 0

    def stage_upload(
        self,
        raw_bytes: bytes,
        *,
        filename: str,
        claimed_mime: str,
        wavelet_name: WaveletName | str,
        principal_id: str,
        scanner: AttachmentScannerPort,
        auth: WaveAuthPort,
        retention_seconds: int | float = DEFAULT_RETENTION_SECONDS,
        now: Optional[float] = None,
        resource_owner_tenant: Optional[str] = None,
    ) -> AttachmentRecord:
        """Authorize, validate magic/headers, scan payload, and promote only CLEAN uploads to READY."""
        name = self._coerce_wavelet(wavelet_name)
        auth_result = auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.ADD_ATTACHMENT,
            resource_owner_tenant=resource_owner_tenant,
        )
        policy_revision = int(auth_result.get("policy_revision", 0))

        if (
            isinstance(retention_seconds, bool)
            or not isinstance(retention_seconds, (int, float))
            or math.isnan(float(retention_seconds))
            or math.isinf(float(retention_seconds))
            or float(retention_seconds) <= 0
        ):
            raise WaveInvalidOperation("retention_seconds must be a positive finite number.")

        current_now = self._current_now(now)
        attachment_id = f"att_{uuid.uuid4().hex}"
        expires_at = current_now + float(retention_seconds)

        if not isinstance(raw_bytes, (bytes, bytearray)):
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename="rejected",
                claimed_mime=str(claimed_mime),
                detected_mime=None,
                size_bytes=0,
                sha256_digest="",
                width=None,
                height=None,
                status="REJECTED",
                scanner_verdict=None,
                scanner_detail=None,
                rejection_reason="Attachment payload must be bytes.",
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise WaveInvalidOperation("Attachment payload must be bytes.")

        payload = bytes(raw_bytes)
        digest = sha256_hex(payload) if len(payload) <= self._max_bytes else ""

        try:
            safe_name = sanitize_filename(filename)
            detected_mime, width, height = inspect_attachment_payload(
                payload,
                claimed_mime=claimed_mime,
                max_bytes=self._max_bytes,
            )
        except WaveInvalidOperation as exc:
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename="rejected",
                claimed_mime=str(claimed_mime),
                detected_mime=None,
                size_bytes=len(payload),
                sha256_digest=digest,
                width=None,
                height=None,
                status="REJECTED",
                scanner_verdict=None,
                scanner_detail=None,
                rejection_reason=str(exc),
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise

        if scanner is None:
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename=safe_name,
                claimed_mime=str(claimed_mime),
                detected_mime=detected_mime,
                size_bytes=len(payload),
                sha256_digest=digest,
                width=width,
                height=height,
                status="QUARANTINED",
                scanner_verdict="ERROR",
                scanner_detail="Scanner unavailable.",
                rejection_reason="Attachment scanner unavailable.",
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise WaveInvalidOperation("Attachment scanner unavailable; payload quarantined.")

        try:
            scan_result = scanner.scan(
                payload,
                detected_mime=detected_mime,
                sha256_digest=digest,
            )
        except Exception as exc:
            verdict_label = "TIMEOUT" if isinstance(exc, TimeoutError) else "ERROR"
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename=safe_name,
                claimed_mime=str(claimed_mime),
                detected_mime=detected_mime,
                size_bytes=len(payload),
                sha256_digest=digest,
                width=width,
                height=height,
                status="QUARANTINED",
                scanner_verdict=verdict_label,
                scanner_detail=str(exc),
                rejection_reason=f"Scanner failure ({verdict_label}): {exc}",
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise WaveInvalidOperation("Attachment scan failed; payload quarantined.") from exc

        if not isinstance(scan_result, Mapping):
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename=safe_name,
                claimed_mime=str(claimed_mime),
                detected_mime=detected_mime,
                size_bytes=len(payload),
                sha256_digest=digest,
                width=width,
                height=height,
                status="QUARANTINED",
                scanner_verdict="ERROR",
                scanner_detail="Scanner returned non-mapping response.",
                rejection_reason="Malformed scanner response.",
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise WaveInvalidOperation("Malformed scanner response; payload quarantined.")

        verdict = scan_result.get("verdict")
        detail = str(scan_result.get("detail", ""))
        if verdict != "CLEAN":
            record = AttachmentRecord(
                attachment_id=attachment_id,
                wavelet_uri=name.uri,
                tenant_id=name.tenant_id,
                principal_id=principal_id,
                filename=safe_name,
                claimed_mime=str(claimed_mime),
                detected_mime=detected_mime,
                size_bytes=len(payload),
                sha256_digest=digest,
                width=width,
                height=height,
                status="QUARANTINED",
                scanner_verdict=str(verdict),
                scanner_detail=detail,
                rejection_reason=f"Scanner rejected payload with verdict {verdict!r}.",
                created_at=current_now,
                expires_at=expires_at,
                deleted=False,
                policy_revision=policy_revision,
                resource_owner_tenant=resource_owner_tenant,
            )
            self._store_failed_record(record)
            raise WaveInvalidOperation(f"Attachment quarantined by scanner verdict {verdict!r}.")

        ready_record = AttachmentRecord(
            attachment_id=attachment_id,
            wavelet_uri=name.uri,
            tenant_id=name.tenant_id,
            principal_id=principal_id,
            filename=safe_name,
            claimed_mime=str(claimed_mime),
            detected_mime=detected_mime,
            size_bytes=len(payload),
            sha256_digest=digest,
            width=width,
            height=height,
            status="READY",
            scanner_verdict="CLEAN",
            scanner_detail=detail,
            rejection_reason=None,
            created_at=current_now,
            expires_at=expires_at,
            deleted=False,
            policy_revision=policy_revision,
            resource_owner_tenant=resource_owner_tenant,
        )
        with self._lock:
            self._records[attachment_id] = ready_record
            self._payloads[attachment_id] = bytearray(payload)
        return ready_record

    def get_record(self, attachment_id: str) -> Optional[AttachmentRecord]:
        with self._lock:
            return self._records.get(attachment_id)

    def list_records(self, wavelet_uri: Optional[str] = None) -> List[AttachmentRecord]:
        with self._lock:
            items = list(self._records.values())
        if wavelet_uri is not None:
            items = [rec for rec in items if rec.wavelet_uri == wavelet_uri]
        return sorted(items, key=lambda r: (r.created_at, r.attachment_id))

    def _require_ready_record(self, attachment_id: str, current_now: float) -> Tuple[AttachmentRecord, bytes]:
        with self._lock:
            rec = self._records.get(attachment_id)
            buf = self._payloads.get(attachment_id)
            if rec is None or buf is None or rec.deleted or rec.status != "READY":
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
            if current_now >= rec.expires_at:
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
            raw = bytes(buf)
        if sha256_hex(raw) != rec.sha256_digest:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
        return rec, raw

    def authorize_proxy_download(
        self,
        attachment_id: str,
        *,
        principal_id: Optional[str],
        auth: WaveAuthPort,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Authorize and return raw bytes + security headers with immediate revocation enforcement."""
        current_now = self._current_now(now)
        with self._lock:
            rec = self._records.get(attachment_id)
        if rec is None:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        name = WaveletName.from_uri(rec.wavelet_uri)
        auth_result = auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_ATTACHMENT,
            resource_owner_tenant=rec.resource_owner_tenant,
        )
        live_rec, raw = self._require_ready_record(attachment_id, current_now)
        return {
            "attachment_id": live_rec.attachment_id,
            "body": raw,
            "headers": _build_security_headers(live_rec),
            "sha256_digest": live_rec.sha256_digest,
            "detected_mime": live_rec.detected_mime,
            "filename": live_rec.filename,
            "size_bytes": live_rec.size_bytes,
            "policy_revision": int(auth_result.get("policy_revision", 0)),
        }

    def issue_signed_download(
        self,
        attachment_id: str,
        *,
        principal_id: Optional[str],
        auth: WaveAuthPort,
        asset_base_url: str = "https://assets.invalid",
        ttl_seconds: int | float = MAX_DOWNLOAD_TOKEN_TTL_SECONDS,
        now: Optional[float] = None,
        app_origin: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Mint a non-app-origin asset URL + short-lived (<= 60s) HMAC-SHA256 download token.

        Security model note: authenticated proxy downloads check revocation
        immediately, while a minted signed bearer URL cannot be revoked before
        its short <= 60s expiry unless verified via token-jti/policy_revision
        check at the asset endpoint.
        """
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or math.isnan(float(ttl_seconds))
            or math.isinf(float(ttl_seconds))
        ):
            raise WaveInvalidOperation("ttl_seconds must be a finite numeric value.")

        asset_origin = _normalize_origin(asset_base_url)
        forbidden_origins = set(self._app_origins)
        if app_origin is not None:
            forbidden_origins.add(_normalize_origin(app_origin))
        if asset_origin in forbidden_origins:
            raise WaveBoundaryViolation(
                "Signed attachment URL must target a distinct non-app origin."
            )

        current_now = self._current_now(now)
        with self._lock:
            rec = self._records.get(attachment_id)
        if rec is None:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        name = WaveletName.from_uri(rec.wavelet_uri)
        auth_result = auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_ATTACHMENT,
            resource_owner_tenant=rec.resource_owner_tenant,
        )
        live_rec, _raw = self._require_ready_record(attachment_id, current_now)

        clamped_ttl = max(1.0, min(float(MAX_DOWNLOAD_TOKEN_TTL_SECONDS), float(ttl_seconds)))
        exp = current_now + clamped_ttl
        policy_revision = int(auth_result.get("policy_revision", 0))
        claims = {
            "attachment_id": live_rec.attachment_id,
            "principal_id": principal_id,
            "wavelet_uri": live_rec.wavelet_uri,
            "policy_revision": policy_revision,
            "exp": exp,
            "sha256_digest": live_rec.sha256_digest,
            "jti": secrets.token_hex(16),
        }
        payload_b64 = _b64url_encode(canonical_json(claims).encode("utf-8"))
        sig = hmac.new(
            self._signing_secret,
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        token = f"{payload_b64}.{_b64url_encode(sig)}"
        base_clean = asset_base_url.strip().rstrip("/")
        url = f"{base_clean}/attachments/{live_rec.attachment_id}?token={urllib.parse.quote(token, safe='._-')}"
        return {
            "attachment_id": live_rec.attachment_id,
            "url": url,
            "token": token,
            "expires_at": exp,
            "ttl_seconds": clamped_ttl,
            "policy_revision": policy_revision,
            "sha256_digest": live_rec.sha256_digest,
        }

    def verify_signed_download(
        self,
        token: str,
        *,
        auth: Optional[WaveAuthPort] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Verify HMAC-SHA256 download token, expiry, deletion, and optional live auth/policy_revision.

        Authenticated proxy checks revocation immediately, while a minted signed
        bearer URL cannot be revoked before its short <= 60s expiry unless verified
        via token-jti/policy_revision check at the asset endpoint (pass `auth` to
        enforce live READ_ATTACHMENT, cross-tenant isolation, and policy_revision).
        """
        if not isinstance(token, str) or token.count(".") != 1:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            self._signing_secret,
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        try:
            claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except Exception as exc:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG) from exc
        if not isinstance(claims, Mapping):
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        required_fields = (
            "attachment_id",
            "principal_id",
            "wavelet_uri",
            "policy_revision",
            "exp",
            "sha256_digest",
        )
        for field in required_fields:
            if field not in claims:
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        current_now = self._current_now(now)
        try:
            exp = float(claims["exp"])
            token_policy_rev = int(claims["policy_revision"])
        except (TypeError, ValueError) as exc:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG) from exc
        if current_now >= exp:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        attachment_id = str(claims["attachment_id"])
        rec, raw = self._require_ready_record(attachment_id, current_now)
        if rec.wavelet_uri != str(claims["wavelet_uri"]):
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
        if not hmac.compare_digest(rec.sha256_digest, str(claims["sha256_digest"])):
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        if auth is not None:
            name = WaveletName.from_uri(rec.wavelet_uri)
            auth_result = auth.authorize_wave_action(
                principal_id=str(claims["principal_id"]),
                name=name,
                action=WaveAction.READ_ATTACHMENT,
                resource_owner_tenant=rec.resource_owner_tenant,
            )
            live_policy_rev = int(auth_result.get("policy_revision", 0))
            if live_policy_rev != token_policy_rev:
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        return {
            "attachment_id": rec.attachment_id,
            "body": raw,
            "headers": _build_security_headers(rec),
            "sha256_digest": rec.sha256_digest,
            "detected_mime": rec.detected_mime,
            "filename": rec.filename,
            "size_bytes": rec.size_bytes,
            "policy_revision": token_policy_rev,
        }

    def delete_attachment(
        self,
        attachment_id: str,
        *,
        principal_id: Optional[str],
        auth: WaveAuthPort,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Authorize deletion and zero the stored payload bytes immediately."""
        current_now = self._current_now(now)
        with self._lock:
            rec = self._records.get(attachment_id)
        if rec is None:
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        name = WaveletName.from_uri(rec.wavelet_uri)
        auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.ADD_ATTACHMENT,
            resource_owner_tenant=rec.resource_owner_tenant,
        )

        with self._lock:
            rec = self._records.get(attachment_id)
            if rec is None:
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
            buf = self._payloads.pop(attachment_id, None)
            if buf is not None:
                for i in range(len(buf)):
                    buf[i] = 0
            deleted_rec = AttachmentRecord(
                attachment_id=rec.attachment_id,
                wavelet_uri=rec.wavelet_uri,
                tenant_id=rec.tenant_id,
                principal_id=rec.principal_id,
                filename=rec.filename,
                claimed_mime=rec.claimed_mime,
                detected_mime=rec.detected_mime,
                size_bytes=rec.size_bytes,
                sha256_digest=rec.sha256_digest,
                width=rec.width,
                height=rec.height,
                status="DELETED",
                scanner_verdict=rec.scanner_verdict,
                scanner_detail=rec.scanner_detail,
                rejection_reason=rec.rejection_reason,
                created_at=rec.created_at,
                expires_at=rec.expires_at,
                deleted=True,
                deleted_at=current_now,
                policy_revision=rec.policy_revision,
                resource_owner_tenant=rec.resource_owner_tenant,
            )
            self._records[attachment_id] = deleted_rec
        return {
            "deleted": True,
            "attachment_id": attachment_id,
            "deleted_at": current_now,
        }

    def purge_expired(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Zero and remove all expired READY payloads immediately."""
        current_now = self._current_now(now)
        purged_ids: List[str] = []
        with self._lock:
            for att_id, rec in list(self._records.items()):
                if current_now < rec.expires_at:
                    continue
                buf = self._payloads.pop(att_id, None)
                had_live_payload = buf is not None
                if buf is not None:
                    for i in range(len(buf)):
                        buf[i] = 0
                if rec.status == "READY" or had_live_payload:
                    self._records[att_id] = AttachmentRecord(
                        attachment_id=rec.attachment_id,
                        wavelet_uri=rec.wavelet_uri,
                        tenant_id=rec.tenant_id,
                        principal_id=rec.principal_id,
                        filename=rec.filename,
                        claimed_mime=rec.claimed_mime,
                        detected_mime=rec.detected_mime,
                        size_bytes=rec.size_bytes,
                        sha256_digest=rec.sha256_digest,
                        width=rec.width,
                        height=rec.height,
                        status="EXPIRED",
                        scanner_verdict=rec.scanner_verdict,
                        scanner_detail=rec.scanner_detail,
                        rejection_reason=rec.rejection_reason,
                        created_at=rec.created_at,
                        expires_at=rec.expires_at,
                        deleted=True,
                        deleted_at=current_now,
                        policy_revision=rec.policy_revision,
                        resource_owner_tenant=rec.resource_owner_tenant,
                    )
                    purged_ids.append(att_id)
        return {
            "purged_count": len(purged_ids),
            "purged_ids": sorted(purged_ids),
            "checked_at": current_now,
        }
