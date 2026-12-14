"""Phase 4 WAVE edge security guard, CORS/Origin, CSRF, quotas, and SSE stream bounds.

Pure Python standard library implementation with zero external dependencies and
zero tenant-specific identifiers. Enforces fail-closed HTTPS/proxy rules, strict
origin allowlisting, constant-time CSRF checks, bounded payload/JSON/catch-up
windows, server-keyed sliding-window quotas, bounded SSE stream tracking, and
recursive audit log redaction.
"""

from __future__ import annotations

import hmac
import json
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

from .contracts import (
    MAX_JSON_DEPTH,
    MAX_JSON_ITEMS,
    MAX_OT_LAG,
    WaveAuthDenied,
    WaveError,
    WaveInvalidOperation,
    assert_no_prototype_keys,
)

_UNSET = object()

SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MUTATING_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ALLOWED_SEC_FETCH_SITES = frozenset({"same-origin", "same-site"})

SENSITIVE_EXACT_KEYS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "set_cookie",
        "token",
        "secret",
        "password",
        "draft",
        "body",
        "signing_key",
        "signing-key",
    }
)
SENSITIVE_KEY_SUFFIXES = (
    "_token",
    "-token",
    "_secret",
    "-secret",
    "_password",
    "-password",
    "_cookie",
    "-cookie",
    "_draft",
    "-draft",
    "_body",
    "-body",
    "_signing_key",
    "-signing-key",
)
SENSITIVE_KEY_PREFIXES = (
    "authorization_",
    "authorization-",
    "cookie_",
    "cookie-",
    "secret_",
    "secret-",
    "password_",
    "password-",
    "signing_key_",
    "signing-key-",
)

_JWT_EYJ_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")
_JWT_GENERIC_RE = re.compile(r"\b[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")

_CSRF_COOKIE_NAMES = ("__Host-csrf", "__host-csrf", "csrf_token", "xsrf-token", "wave_csrf")


class WaveRateLimitError(WaveError):
    code = "RATE_LIMITED"
    http_status = 429


class WaveCapacityError(WaveError):
    code = "STREAM_CAPACITY_EXCEEDED"
    http_status = 503


class WavePayloadTooLargeError(WaveError):
    code = "PAYLOAD_TOO_LARGE"
    http_status = 413


def _validate_positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise WaveInvalidOperation(f"{label} must be a positive integer.")
    return value


def _validate_allowed_origin(origin: Any) -> str:
    if not isinstance(origin, str) or not origin:
        raise WaveInvalidOperation("Allowed origin must be a non-empty string.")
    if "*" in origin:
        raise WaveInvalidOperation("Wildcard origins are forbidden.")
    for ch in origin:
        if ch.isspace() or ord(ch) < 32 or ord(ch) == 127:
            raise WaveInvalidOperation("Origin must not contain whitespace or control characters.")
    if "?" in origin or "#" in origin or "@" in origin:
        raise WaveInvalidOperation("Origin must not contain query, fragment, or authority credentials.")
    if not origin.startswith("https://"):
        raise WaveInvalidOperation("Allowed origin must use strict lowercase https:// scheme.")
    parts = urlsplit(origin)
    if parts.scheme != "https" or not parts.netloc or not parts.hostname:
        raise WaveInvalidOperation("Invalid HTTPS origin.")
    if parts.username is not None or parts.password is not None:
        raise WaveInvalidOperation("Origin must not include authority credentials.")
    if parts.path != "" or parts.query != "" or parts.fragment != "":
        raise WaveInvalidOperation("Origin must not contain path, query, or fragment.")
    if parts.netloc.endswith(":"):
        raise WaveInvalidOperation("Origin must not end with an empty port separator.")
    try:
        _ = parts.port
    except ValueError as exc:
        raise WaveInvalidOperation("Invalid port in origin.") from exc
    if origin != f"https://{parts.netloc}":
        raise WaveInvalidOperation("Origin must match canonical https://host[:port] format.")
    return origin


@dataclass(frozen=True, slots=True)
class WaveEdgePolicy:
    """Immutable edge security and capacity policy for hosted WAVE endpoints."""

    allowed_origins: Tuple[str, ...] = ()
    require_tls: bool = True
    trusted_proxy: bool = False
    max_body_bytes: int = 65536
    max_history_limit: int = 200
    max_ot_catchup: int = MAX_OT_LAG
    rate_limit_requests: int = 60
    rate_limit_window_seconds: int = 60
    max_streams_per_principal: int = 4
    max_total_streams: int = 256

    def __post_init__(self) -> None:
        if isinstance(self.allowed_origins, (str, bytes)) or not isinstance(self.allowed_origins, Sequence):
            raise WaveInvalidOperation("allowed_origins must be a sequence of HTTPS origin strings.")
        validated_origins = tuple(_validate_allowed_origin(item) for item in self.allowed_origins)
        object.__setattr__(self, "allowed_origins", validated_origins)

        if not isinstance(self.require_tls, bool):
            raise WaveInvalidOperation("require_tls must be a boolean.")
        if not isinstance(self.trusted_proxy, bool):
            raise WaveInvalidOperation("trusted_proxy must be a boolean.")

        _validate_positive_int(self.max_body_bytes, "max_body_bytes")
        _validate_positive_int(self.max_history_limit, "max_history_limit")
        _validate_positive_int(self.max_ot_catchup, "max_ot_catchup")
        _validate_positive_int(self.rate_limit_requests, "rate_limit_requests")
        _validate_positive_int(self.rate_limit_window_seconds, "rate_limit_window_seconds")
        _validate_positive_int(self.max_streams_per_principal, "max_streams_per_principal")
        _validate_positive_int(self.max_total_streams, "max_total_streams")


class SlidingWindowQuota:
    """Thread-safe sliding-window rate limiter keyed strictly by (principal_id, tenant_id).

    Never inspects forwarded IP headers or caller-supplied rate-limit overrides.
    """

    def __init__(
        self,
        limit: int = 60,
        window_seconds: float = 60.0,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        _validate_positive_int(limit, "limit")
        if (
            isinstance(window_seconds, bool)
            or not isinstance(window_seconds, (int, float))
            or window_seconds <= 0
        ):
            raise WaveInvalidOperation("window_seconds must be a positive number.")
        self._limit = limit
        self._window_seconds = float(window_seconds)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: Dict[Tuple[str, str], deque[float]] = {}

    @staticmethod
    def _validate_identity(principal_id: Any, tenant_id: Any) -> Tuple[str, str]:
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise WaveAuthDenied("Server-verified principal_id is required for quota tracking.")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise WaveAuthDenied("Server-verified tenant_id is required for quota tracking.")
        return principal_id, tenant_id

    def _evict_expired(self, bucket: deque[float], now: float) -> None:
        cutoff = now - self._window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def consume(self, principal_id: str, tenant_id: str, *, cost: int = 1) -> int:
        key = self._validate_identity(principal_id, tenant_id)
        _validate_positive_int(cost, "cost")
        with self._lock:
            now = float(self._clock())
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = deque()
                self._buckets[key] = bucket
            else:
                self._evict_expired(bucket, now)
            if len(bucket) + cost > self._limit:
                if not bucket:
                    self._buckets.pop(key, None)
                raise WaveRateLimitError(
                    f"Rate limit exceeded for principal={key[0]!r} tenant={key[1]!r}."
                )
            for _ in range(cost):
                bucket.append(now)
            return self._limit - len(bucket)

    def remaining(self, principal_id: str, tenant_id: str) -> int:
        key = self._validate_identity(principal_id, tenant_id)
        with self._lock:
            now = float(self._clock())
            bucket = self._buckets.get(key)
            if bucket is None:
                return self._limit
            self._evict_expired(bucket, now)
            if not bucket:
                self._buckets.pop(key, None)
                return self._limit
            return max(0, self._limit - len(bucket))

    def reset(self, principal_id: Optional[str] = None, tenant_id: Optional[str] = None) -> None:
        with self._lock:
            if principal_id is None and tenant_id is None:
                self._buckets.clear()
                return
            if principal_id is not None and tenant_id is not None:
                self._buckets.pop((principal_id, tenant_id), None)
                return
            keys_to_remove = [
                key
                for key in self._buckets
                if (principal_id is None or key[0] == principal_id)
                and (tenant_id is None or key[1] == tenant_id)
            ]
            for key in keys_to_remove:
                self._buckets.pop(key, None)


class StreamConnectionTracker:
    """Thread-safe bounded tracker for active SSE stream connections."""

    def __init__(self, max_streams_per_principal: int = 4, max_total_streams: int = 256) -> None:
        _validate_positive_int(max_streams_per_principal, "max_streams_per_principal")
        _validate_positive_int(max_total_streams, "max_total_streams")
        self._max_per_principal = max_streams_per_principal
        self._max_total = max_total_streams
        self._lock = threading.Lock()
        self._streams_by_id: Dict[str, str] = {}
        self._principal_streams: Dict[str, Set[str]] = {}

    def acquire_stream(self, principal_id: str, stream_id: str) -> None:
        if not isinstance(principal_id, str) or not principal_id.strip():
            raise WaveAuthDenied("Server-verified principal_id is required to acquire stream.")
        if not isinstance(stream_id, str) or not stream_id.strip():
            raise WaveInvalidOperation("stream_id must be a non-empty string.")
        with self._lock:
            if stream_id in self._streams_by_id:
                raise WaveInvalidOperation(f"Stream {stream_id!r} is already active.")
            if len(self._streams_by_id) >= self._max_total:
                raise WaveCapacityError("Global active SSE stream capacity exceeded.")
            principal_set = self._principal_streams.get(principal_id)
            if principal_set is not None and len(principal_set) >= self._max_per_principal:
                raise WaveCapacityError("Per-principal active SSE stream capacity exceeded.")
            self._streams_by_id[stream_id] = principal_id
            if principal_set is None:
                principal_set = set()
                self._principal_streams[principal_id] = principal_set
            principal_set.add(stream_id)

    def release_stream(self, stream_id: str) -> bool:
        if not isinstance(stream_id, str) or not stream_id:
            return False
        with self._lock:
            principal_id = self._streams_by_id.pop(stream_id, None)
            if principal_id is None:
                return False
            principal_set = self._principal_streams.get(principal_id)
            if principal_set is not None:
                principal_set.discard(stream_id)
                if not principal_set:
                    self._principal_streams.pop(principal_id, None)
            return True

    def active_count(self) -> int:
        with self._lock:
            return len(self._streams_by_id)

    def active_for_principal(self, principal_id: str) -> int:
        with self._lock:
            return len(self._principal_streams.get(principal_id, ()))

    @contextmanager
    def stream_session(self, principal_id: str, stream_id: str) -> Iterator[None]:
        self.acquire_stream(principal_id, stream_id)
        try:
            yield
        finally:
            self.release_stream(stream_id)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    if lowered in SENSITIVE_EXACT_KEYS:
        return True
    if lowered.endswith(SENSITIVE_KEY_SUFFIXES) or lowered.startswith(SENSITIVE_KEY_PREFIXES):
        return True
    return False


def _redact_text_substrings(value: str) -> str:
    redacted = _JWT_EYJ_RE.sub("REDACTED", value)
    redacted = _JWT_GENERIC_RE.sub("REDACTED", redacted)
    redacted = _BEARER_RE.sub("REDACTED", redacted)
    return redacted


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                out[key_str] = "REDACTED"
            else:
                out[key_str] = _redact_value(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return _redact_text_substrings(value)
    return value


def redact_audit_event(event: Mapping[str, Any]) -> Dict[str, Any]:
    """Recursively redact sensitive keys and JWT/bearer substrings from an audit event."""
    if not isinstance(event, Mapping):
        raise WaveInvalidOperation("Audit event must be a mapping.")
    result = _redact_value(event)
    assert isinstance(result, dict)
    return result


def _normalize_headers(headers: Optional[Mapping[str, Any]]) -> Dict[str, List[str]]:
    normalized: Dict[str, List[str]] = {}
    if headers is None:
        return normalized
    if not isinstance(headers, Mapping):
        raise WaveInvalidOperation("headers must be a mapping.")
    for raw_name, raw_value in headers.items():
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise WaveAuthDenied("Invalid header name.")
        key = raw_name.strip().lower()
        values: Sequence[Any]
        if isinstance(raw_value, (list, tuple)):
            values = raw_value
        else:
            values = (raw_value,)
        bucket = normalized.setdefault(key, [])
        for item in values:
            if not isinstance(item, str):
                raise WaveAuthDenied(f"Header {key!r} value must be a string.")
            for ch in item:
                if ch in ("\r", "\n", "\x00"):
                    raise WaveAuthDenied(f"Illegal control character in header {key!r}.")
            bucket.append(item)
    return normalized


def _single_header(headers: Mapping[str, List[str]], name: str) -> Optional[str]:
    values = headers.get(name)
    if not values:
        return None
    if len(values) > 1:
        raise WaveAuthDenied(f"Duplicate {name!r} headers are forbidden.")
    return values[0]


def _parse_cookie_header(cookie_headers: Sequence[str]) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for header_val in cookie_headers:
        for segment in header_val.split(";"):
            part = segment.strip()
            if not part or "=" not in part:
                continue
            name, val = part.split("=", 1)
            cname = name.strip()
            cval = val.strip()
            if len(cval) >= 2 and cval[0] == '"' and cval[-1] == '"':
                cval = cval[1:-1]
            if cname:
                cookies[cname] = cval
    return cookies


class WaveEdgeGuard:
    """Host-agnostic edge security facade for WAVE HTTP/SSE endpoints."""

    def __init__(
        self,
        policy: Optional[WaveEdgePolicy] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.policy = policy if policy is not None else WaveEdgePolicy()
        self._allowed_origins = frozenset(self.policy.allowed_origins)
        self.quota = SlidingWindowQuota(
            limit=self.policy.rate_limit_requests,
            window_seconds=self.policy.rate_limit_window_seconds,
            clock=clock,
        )
        self.streams = StreamConnectionTracker(
            max_streams_per_principal=self.policy.max_streams_per_principal,
            max_total_streams=self.policy.max_total_streams,
        )

    def security_headers(self, origin: Optional[str] = None) -> Dict[str, str]:
        headers: Dict[str, str] = {
            "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
        }
        if isinstance(origin, str) and origin in self._allowed_origins:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Vary"] = "Origin"
        return headers

    def _resolve_scheme(self, scheme: str, norm_headers: Mapping[str, List[str]]) -> str:
        effective = (scheme or "").strip().lower()
        if self.policy.trusted_proxy:
            forwarded = _single_header(norm_headers, "x-forwarded-proto")
            if forwarded is not None:
                if "," in forwarded or any(ch.isspace() for ch in forwarded.strip()):
                    raise WaveAuthDenied("Ambiguous X-Forwarded-Proto header.")
                effective = forwarded.strip().lower()
        if self.policy.require_tls and effective != "https":
            raise WaveAuthDenied("HTTPS transport is required.")
        if effective not in ("http", "https"):
            raise WaveAuthDenied("Unsupported transport scheme.")
        return effective

    def _validate_origin(
        self,
        method: str,
        norm_headers: Mapping[str, List[str]],
        cross_origin: Optional[bool],
    ) -> Optional[str]:
        origin = _single_header(norm_headers, "origin")
        sec_fetch_site = _single_header(norm_headers, "sec-fetch-site")
        sfs_lower = sec_fetch_site.strip().lower() if sec_fetch_site is not None else None
        is_cross_origin = bool(cross_origin) or (sfs_lower == "cross-site")

        if origin is not None:
            if not origin or "*" in origin or "," in origin or any(ch.isspace() for ch in origin):
                raise WaveAuthDenied("Invalid Origin header.")
            if origin not in self._allowed_origins:
                raise WaveAuthDenied("Origin is not allowlisted.")
            return origin

        if method in MUTATING_HTTP_METHODS or is_cross_origin:
            raise WaveAuthDenied("Origin header is required for mutating or cross-origin requests.")
        return None

    def _validate_csrf(
        self,
        method: str,
        norm_headers: Mapping[str, List[str]],
        *,
        has_session_cookie: Optional[bool],
        csrf_cookie_token: Optional[str],
        csrf_header_token: Optional[str],
    ) -> bool:
        if method not in MUTATING_HTTP_METHODS:
            return False

        cookie_headers = norm_headers.get("cookie", ())
        parsed_cookies = _parse_cookie_header(cookie_headers) if cookie_headers else {}
        cookie_present = bool(has_session_cookie) or bool(parsed_cookies) or bool(csrf_cookie_token)
        if not cookie_present:
            return False

        sec_fetch_site = _single_header(norm_headers, "sec-fetch-site")
        sfs_lower = sec_fetch_site.strip().lower() if sec_fetch_site is not None else None
        sfs_ok = sfs_lower in ALLOWED_SEC_FETCH_SITES

        header_tok = csrf_header_token
        if header_tok is None:
            header_tok = _single_header(norm_headers, "x-csrf-token")
            if header_tok is None:
                header_tok = _single_header(norm_headers, "x-xsrf-token")

        cookie_tok = csrf_cookie_token
        if cookie_tok is None and parsed_cookies:
            lowered_cookies = {k.lower(): v for k, v in parsed_cookies.items()}
            for cname in _CSRF_COOKIE_NAMES:
                if cname in lowered_cookies:
                    cookie_tok = lowered_cookies[cname]
                    break

        token_ok = (
            isinstance(header_tok, str)
            and isinstance(cookie_tok, str)
            and bool(header_tok.strip())
            and bool(cookie_tok.strip())
            and hmac.compare_digest(header_tok.encode("utf-8"), cookie_tok.encode("utf-8"))
        )

        # Reject an explicitly supplied mismatched token even if Sec-Fetch-Site matches.
        if header_tok is not None and not token_ok:
            raise WaveAuthDenied("CSRF token mismatch.")
        if not sfs_ok and not token_ok:
            raise WaveAuthDenied("CSRF validation failed for cookie-authenticated mutation.")
        return True

    def _validate_payload_and_bounds(
        self,
        norm_headers: Mapping[str, List[str]],
        *,
        body_bytes: Optional[bytes | bytearray | str],
        content_length: Optional[int],
        json_payload: Any,
        parse_json: bool,
        history_limit: Optional[int],
        ot_catchup: Optional[int],
    ) -> None:
        header_len_raw = _single_header(norm_headers, "content-length")
        header_len: Optional[int] = None
        if header_len_raw is not None:
            stripped = header_len_raw.strip()
            if not stripped.isdigit():
                raise WaveInvalidOperation("Invalid Content-Length header.")
            header_len = int(stripped)

        declared_len = content_length if content_length is not None else header_len
        if declared_len is not None:
            if type(declared_len) is not int or declared_len < 0:
                raise WaveInvalidOperation("content_length must be a non-negative integer.")
            if declared_len > self.policy.max_body_bytes:
                raise WavePayloadTooLargeError(
                    f"Declared payload length {declared_len} exceeds max {self.policy.max_body_bytes}."
                )

        body_size: Optional[int] = None
        if body_bytes is not None:
            if isinstance(body_bytes, (bytes, bytearray)):
                body_size = len(body_bytes)
            elif isinstance(body_bytes, str):
                body_size = len(body_bytes.encode("utf-8"))
            else:
                raise WaveInvalidOperation("body_bytes must be bytes, bytearray, or str.")
            if body_size > self.policy.max_body_bytes:
                raise WavePayloadTooLargeError(
                    f"Payload size {body_size} exceeds max {self.policy.max_body_bytes}."
                )

        if declared_len is not None and body_size is not None and declared_len != body_size:
            raise WaveInvalidOperation("Content-Length does not match actual payload size.")

        payload_to_check = json_payload
        if payload_to_check is _UNSET and parse_json and body_bytes is not None:
            try:
                raw_text = (
                    body_bytes.decode("utf-8")
                    if isinstance(body_bytes, (bytes, bytearray))
                    else body_bytes
                )
                payload_to_check = json.loads(raw_text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise WaveInvalidOperation("Malformed JSON payload.") from exc

        if payload_to_check is not _UNSET:
            assert_no_prototype_keys(payload_to_check)

        if history_limit is not None:
            if type(history_limit) is not int or history_limit <= 0 or history_limit > self.policy.max_history_limit:
                raise WaveInvalidOperation(
                    f"history_limit must be in 1..{self.policy.max_history_limit}."
                )

        if ot_catchup is not None:
            if type(ot_catchup) is not int or ot_catchup < 0 or ot_catchup > self.policy.max_ot_catchup:
                raise WaveInvalidOperation(
                    f"ot_catchup must be in 0..{self.policy.max_ot_catchup}."
                )

    def validate_request(
        self,
        method: str = "GET",
        *,
        scheme: str = "https",
        headers: Optional[Mapping[str, Any]] = None,
        body_bytes: Optional[bytes | bytearray | str] = None,
        content_length: Optional[int] = None,
        json_payload: Any = _UNSET,
        parse_json: bool = False,
        history_limit: Optional[int] = None,
        ot_catchup: Optional[int] = None,
        has_session_cookie: Optional[bool] = None,
        csrf_cookie_token: Optional[str] = None,
        csrf_header_token: Optional[str] = None,
        cross_origin: Optional[bool] = None,
        principal_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not isinstance(method, str) or not method.strip():
            raise WaveInvalidOperation("HTTP method must be a non-empty string.")
        norm_method = method.strip().upper()
        if norm_method not in SAFE_HTTP_METHODS and norm_method not in MUTATING_HTTP_METHODS:
            raise WaveInvalidOperation(f"Unsupported HTTP method: {norm_method!r}.")

        norm_headers = _normalize_headers(headers)
        effective_scheme = self._resolve_scheme(scheme, norm_headers)
        validated_origin = self._validate_origin(norm_method, norm_headers, cross_origin)
        csrf_checked = self._validate_csrf(
            norm_method,
            norm_headers,
            has_session_cookie=has_session_cookie,
            csrf_cookie_token=csrf_cookie_token,
            csrf_header_token=csrf_header_token,
        )
        self._validate_payload_and_bounds(
            norm_headers,
            body_bytes=body_bytes,
            content_length=content_length,
            json_payload=json_payload,
            parse_json=parse_json,
            history_limit=history_limit,
            ot_catchup=ot_catchup,
        )

        quota_remaining: Optional[int] = None
        if principal_id is not None or tenant_id is not None:
            quota_remaining = self.quota.consume(principal_id or "", tenant_id or "")

        return {
            "method": norm_method,
            "scheme": effective_scheme,
            "origin": validated_origin,
            "csrf_checked": csrf_checked,
            "quota_remaining": quota_remaining,
            "max_json_depth": MAX_JSON_DEPTH,
            "max_json_items": MAX_JSON_ITEMS,
        }

    def check_quota(self, principal_id: str, tenant_id: str, *, cost: int = 1) -> int:
        return self.quota.consume(principal_id, tenant_id, cost=cost)

    def acquire_stream(self, principal_id: str, stream_id: str) -> None:
        self.streams.acquire_stream(principal_id, stream_id)

    def release_stream(self, stream_id: str) -> bool:
        return self.streams.release_stream(stream_id)

    @contextmanager
    def stream_session(self, principal_id: str, stream_id: str) -> Iterator[None]:
        with self.streams.stream_session(principal_id, stream_id):
            yield

    @staticmethod
    def redact_audit_event(event: Mapping[str, Any]) -> Dict[str, Any]:
        return redact_audit_event(event)
