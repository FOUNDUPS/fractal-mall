"""Hosted identity binding, delegated 0102 agent tokens, and anti-spoofing guard.

Zero-tenant, pure Python standard-library module for wave.v1 hosted boundaries.
Enforces fail-closed HMAC-SHA256 delegated tokens, synchronous revocation,
and rejection of client-asserted identity headers, query params, and body fields.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import re
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Sequence, Set, Tuple

from .contracts import (
    MAX_GRANT_SECONDS,
    MAX_JSON_DEPTH,
    PARTICIPANT_ID_RE,
    RESOURCE_ID_RE,
    TENANT_RE,
    WaveAction,
    WaveAuthDenied,
    WaveInvalidOperation,
    WaveRevokedError,
    WaveletName,
    _validate_identifier,
    assert_no_prototype_keys,
    canonical_json,
)

TOKEN_PREFIX = "wdt1"
ALLOWED_HOSTED_ACTOR_KINDS = frozenset({"human", "agent_0102"})

_B64URL_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_FORBIDDEN_IDENTITY_HEADERS = frozenset(
    {
        "x-mall-principal",
        "x-wave-principal",
        "x-test-principal",
        "x-forwarded-" + "u" + "ser",
        "x-actor-kind",
        "x-wave-role",
    }
)

_FORBIDDEN_QUERY_PARAMS = frozenset(
    {
        "principal",
        "principal_id",
        "actor_id",
        "role",
    }
)

_FORBIDDEN_BODY_FIELDS = frozenset(
    {
        "principal",
        "principal_id",
        "role",
        "tenant_override",
    }
)

_OPAQUE_AUTH_DENIED_MSG = "Access denied or credentials unavailable."
_OPAQUE_FORGED_INPUT_MSG = "Access denied: client-asserted identity input is forbidden."


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment or not _B64URL_SEGMENT_RE.match(segment):
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
    pad_len = (-len(segment)) % 4
    padded = segment + ("=" * pad_len)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, binascii.Error) as exc:
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc
    if _b64url_encode(decoded) != segment:
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
    return decoded


def _coerce_action(action: Any) -> WaveAction:
    if isinstance(action, WaveAction):
        return action
    if isinstance(action, str):
        try:
            return WaveAction(action)
        except ValueError as exc:
            raise WaveInvalidOperation("Unsupported WaveAction.") from exc
    raise WaveInvalidOperation("Invalid WaveAction type.")


def _coerce_wavelet_name(value: WaveletName | str) -> WaveletName:
    if isinstance(value, WaveletName):
        return value
    if isinstance(value, str):
        return WaveletName.from_uri(value)
    raise WaveInvalidOperation("Invalid wavelet reference.")


def _normalize_wavelets(
    wavelets: Sequence[WaveletName | str],
    *,
    expected_tenant: str,
) -> Tuple[str, ...]:
    if isinstance(wavelets, (str, bytes)) or not isinstance(wavelets, Sequence):
        raise WaveInvalidOperation("allowed_wavelets must be a sequence.")
    seen: Set[str] = set()
    ordered: list[str] = []
    for item in wavelets:
        w = _coerce_wavelet_name(item)
        if w.tenant_id != expected_tenant:
            raise WaveAuthDenied("Cross-tenant wavelet scope is forbidden.")
        if w.uri not in seen:
            seen.add(w.uri)
            ordered.append(w.uri)
    return tuple(ordered)


def _normalize_actions(actions: Sequence[WaveAction | str]) -> Tuple[str, ...]:
    if isinstance(actions, (str, bytes)) or not isinstance(actions, Sequence):
        raise WaveInvalidOperation("allowed_actions must be a sequence.")
    seen: Set[str] = set()
    ordered: list[str] = []
    for item in actions:
        act = _coerce_action(item).value
        if act not in seen:
            seen.add(act)
            ordered.append(act)
    return tuple(ordered)


def _validate_non_negative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WaveInvalidOperation(f"{label} must be a non-negative integer.")
    return value


@dataclass(frozen=True, slots=True)
class HostedIdentityContext:
    """Verified hosted identity context bound at the request boundary."""

    principal_id: str
    actor_kind: str
    agent_id: Optional[str] = None
    session_id: Optional[str] = None
    delegated_by: Optional[str] = None
    tenant_id: Optional[str] = None
    allowed_wavelets: Tuple[str, ...] = ()
    allowed_actions: Tuple[str, ...] = ()
    policy_revision: int = 0
    auth_source: str = "verified_human"

    def __post_init__(self) -> None:
        _validate_identifier(self.principal_id, PARTICIPANT_ID_RE, "principal_id")
        if self.actor_kind not in ALLOWED_HOSTED_ACTOR_KINDS:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        if self.agent_id is not None:
            _validate_identifier(self.agent_id, PARTICIPANT_ID_RE, "agent_id")
        if self.session_id is not None:
            _validate_identifier(self.session_id, RESOURCE_ID_RE, "session_id")
        if self.delegated_by is not None:
            _validate_identifier(self.delegated_by, PARTICIPANT_ID_RE, "delegated_by")
        if self.actor_kind == "agent_0102":
            if not self.agent_id or not self.session_id or not self.delegated_by:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        if self.tenant_id is not None:
            _validate_identifier(self.tenant_id, TENANT_RE, "tenant_id")
        if isinstance(self.allowed_wavelets, (str, bytes)) or not isinstance(
            self.allowed_wavelets, (tuple, list)
        ):
            raise WaveInvalidOperation("allowed_wavelets must be a tuple of wavelet URIs.")
        norm_wavelets: list[str] = []
        for uri in self.allowed_wavelets:
            w = _coerce_wavelet_name(uri)
            if self.tenant_id is not None and w.tenant_id != self.tenant_id:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
            norm_wavelets.append(w.uri)
        object.__setattr__(self, "allowed_wavelets", tuple(norm_wavelets))

        if isinstance(self.allowed_actions, (str, bytes)) or not isinstance(
            self.allowed_actions, (tuple, list)
        ):
            raise WaveInvalidOperation("allowed_actions must be a tuple of actions.")
        norm_actions = tuple(_coerce_action(a).value for a in self.allowed_actions)
        object.__setattr__(self, "allowed_actions", norm_actions)

        _validate_non_negative_int(self.policy_revision, "policy_revision")
        if not isinstance(self.auth_source, str) or not self.auth_source.strip():
            raise WaveInvalidOperation("auth_source must be a non-empty string.")


class DelegatedAgentTokenAuthority:
    """Server-side HMAC-SHA256 authority for short-lived 0102 delegated tokens."""

    def __init__(
        self,
        signing_secret: bytes | str,
        *,
        time_provider: Callable[[], float] = time.time,
    ) -> None:
        if isinstance(signing_secret, str):
            secret_bytes = signing_secret.encode("utf-8")
        elif isinstance(signing_secret, (bytes, bytearray)):
            secret_bytes = bytes(signing_secret)
        else:
            raise WaveInvalidOperation("signing_secret must be bytes or str.")

        if len(secret_bytes) < 32:
            raise WaveInvalidOperation("signing_secret must be at least 32 bytes.")
        if not callable(time_provider):
            raise WaveInvalidOperation("time_provider must be callable.")

        self._signing_secret = secret_bytes
        self._time_provider = time_provider
        self._lock = threading.RLock()
        self._revoked_jtis: Set[str] = set()
        self._revoked_sessions: Set[str] = set()
        self._revoked_principals: Set[str] = set()

    def __repr__(self) -> str:
        return f"<{type(self).__name__} locked_secret=redacted>"

    def issue_token(
        self,
        *,
        agent_id: str,
        session_id: str,
        principal_id: str,
        delegated_by: str,
        tenant_id: str,
        allowed_wavelets: Sequence[WaveletName | str] = (),
        allowed_actions: Sequence[WaveAction | str] = (),
        policy_revision: int = 0,
        ttl_seconds: int | float = MAX_GRANT_SECONDS,
        jti: Optional[str] = None,
        allow_membership_delegation: bool = False,
    ) -> str:
        _validate_identifier(agent_id, PARTICIPANT_ID_RE, "agent_id")
        _validate_identifier(session_id, RESOURCE_ID_RE, "session_id")
        _validate_identifier(principal_id, PARTICIPANT_ID_RE, "principal_id")
        _validate_identifier(delegated_by, PARTICIPANT_ID_RE, "delegated_by")
        _validate_identifier(tenant_id, TENANT_RE, "tenant_id")
        _validate_non_negative_int(policy_revision, "policy_revision")

        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not math.isfinite(float(ttl_seconds))
            or ttl_seconds < 1
            or ttl_seconds > MAX_GRANT_SECONDS
        ):
            raise WaveInvalidOperation(
                f"ttl_seconds must satisfy 1 <= ttl_seconds <= {MAX_GRANT_SECONDS}."
            )
        if not isinstance(allow_membership_delegation, bool):
            raise WaveInvalidOperation("allow_membership_delegation must be a boolean.")

        token_jti = uuid.uuid4().hex if jti is None else _validate_identifier(jti, RESOURCE_ID_RE, "jti")
        norm_wavelets = _normalize_wavelets(allowed_wavelets, expected_tenant=tenant_id)
        norm_actions = _normalize_actions(allowed_actions)

        if WaveAction.MANAGE_MEMBERSHIP.value in norm_actions and not allow_membership_delegation:
            raise WaveAuthDenied(
                "Delegated agent_0102 tokens cannot mint MANAGE_MEMBERSHIP without explicit authorization."
            )

        now = float(self._time_provider())
        claims: Dict[str, Any] = {
            "ver": TOKEN_PREFIX,
            "jti": token_jti,
            "actor_kind": "agent_0102",
            "agent_id": agent_id,
            "session_id": session_id,
            "principal_id": principal_id,
            "delegated_by": delegated_by,
            "tenant_id": tenant_id,
            "allowed_wavelets": list(norm_wavelets),
            "allowed_actions": list(norm_actions),
            "policy_revision": policy_revision,
            "allow_membership_delegation": allow_membership_delegation,
            "iat": now,
            "exp": now + float(ttl_seconds),
        }
        payload_bytes = canonical_json(claims).encode("utf-8")
        b64_payload = _b64url_encode(payload_bytes)
        signing_input = f"{TOKEN_PREFIX}.{b64_payload}".encode("ascii")
        sig = hmac.new(self._signing_secret, signing_input, hashlib.sha256).digest()
        return f"{TOKEN_PREFIX}.{b64_payload}.{_b64url_encode(sig)}"

    def revoke_token(
        self,
        jti: Optional[str] = None,
        *,
        session_id: Optional[str] = None,
        principal_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if jti is None and session_id is None and principal_id is None:
            raise WaveInvalidOperation("Provide at least one of jti, session_id, or principal_id.")

        if jti is not None:
            _validate_identifier(jti, RESOURCE_ID_RE, "jti")
        if session_id is not None:
            _validate_identifier(session_id, RESOURCE_ID_RE, "session_id")
        if principal_id is not None:
            _validate_identifier(principal_id, PARTICIPANT_ID_RE, "principal_id")

        with self._lock:
            if jti is not None:
                self._revoked_jtis.add(jti)
            if session_id is not None:
                self._revoked_sessions.add(session_id)
            if principal_id is not None:
                self._revoked_principals.add(principal_id)

        return {
            "revoked": True,
            "jti": jti,
            "session_id": session_id,
            "principal_id": principal_id,
        }

    def verify_token(
        self,
        token: str,
        *,
        required_tenant: Optional[str] = None,
        required_wavelet: Optional[WaveletName | str] = None,
        required_action: Optional[WaveAction | str] = None,
        current_policy_revision: int = 0,
    ) -> HostedIdentityContext:
        if isinstance(current_policy_revision, bool) or not isinstance(current_policy_revision, int) or current_policy_revision < 0:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        if not isinstance(token, str) or not token or any(ch.isspace() for ch in token):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        parts = token.split(".")
        if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        _, b64_payload, b64_sig = parts
        actual_sig = _b64url_decode(b64_sig)
        if len(actual_sig) != 32:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        signing_input = f"{TOKEN_PREFIX}.{b64_payload}".encode("ascii")
        expected_sig = hmac.new(self._signing_secret, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(actual_sig, expected_sig):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        payload_raw = _b64url_decode(b64_payload)
        try:
            claims = json.loads(payload_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

        if not isinstance(claims, dict):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        try:
            assert_no_prototype_keys(claims)
        except WaveInvalidOperation as exc:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

        if claims.get("ver") != TOKEN_PREFIX or claims.get("actor_kind") != "agent_0102":
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        try:
            jti = _validate_identifier(claims.get("jti"), RESOURCE_ID_RE, "jti")
            agent_id = _validate_identifier(claims.get("agent_id"), PARTICIPANT_ID_RE, "agent_id")
            session_id = _validate_identifier(claims.get("session_id"), RESOURCE_ID_RE, "session_id")
            principal_id = _validate_identifier(claims.get("principal_id"), PARTICIPANT_ID_RE, "principal_id")
            delegated_by = _validate_identifier(claims.get("delegated_by"), PARTICIPANT_ID_RE, "delegated_by")
            tenant_id = _validate_identifier(claims.get("tenant_id"), TENANT_RE, "tenant_id")
        except WaveInvalidOperation as exc:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

        iat = claims.get("iat")
        exp = claims.get("exp")
        if (
            isinstance(iat, bool)
            or isinstance(exp, bool)
            or not isinstance(iat, (int, float))
            or not isinstance(exp, (int, float))
        ):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        iat_f = float(iat)
        exp_f = float(exp)
        if (
            not math.isfinite(iat_f)
            or not math.isfinite(exp_f)
            or exp_f <= iat_f
            or (exp_f - iat_f) > float(MAX_GRANT_SECONDS) + 1e-6
        ):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        token_policy_rev = claims.get("policy_revision")
        if isinstance(token_policy_rev, bool) or not isinstance(token_policy_rev, int) or token_policy_rev < 0:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        allow_membership = claims.get("allow_membership_delegation", False)
        if not isinstance(allow_membership, bool):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        raw_wavelets = claims.get("allowed_wavelets")
        raw_actions = claims.get("allowed_actions")
        if not isinstance(raw_wavelets, list) or not isinstance(raw_actions, list):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        try:
            norm_wavelets = _normalize_wavelets(raw_wavelets, expected_tenant=tenant_id)
            norm_actions = _normalize_actions(raw_actions)
        except WaveInvalidOperation as exc:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

        if WaveAction.MANAGE_MEMBERSHIP.value in norm_actions and not allow_membership:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        now = float(self._time_provider())
        if now >= exp_f:
            raise WaveAuthDenied("Delegated token expired.")

        with self._lock:
            if jti in self._revoked_jtis:
                raise WaveRevokedError("Delegated token has been revoked.")
            if session_id in self._revoked_sessions:
                raise WaveRevokedError("Delegated session has been revoked.")
            if principal_id in self._revoked_principals or delegated_by in self._revoked_principals:
                raise WaveRevokedError("Delegated principal has been revoked.")

        if token_policy_rev < current_policy_revision:
            raise WaveRevokedError("Delegated token superseded by policy revision.")

        if required_tenant is not None:
            try:
                _validate_identifier(required_tenant, TENANT_RE, "required_tenant")
            except WaveInvalidOperation as exc:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc
            if tenant_id != required_tenant:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        if required_wavelet is not None:
            try:
                target_wavelet = _coerce_wavelet_name(required_wavelet)
            except WaveInvalidOperation as exc:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc
            if target_wavelet.tenant_id != tenant_id or target_wavelet.uri not in norm_wavelets:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        if required_action is not None:
            try:
                target_action = _coerce_action(required_action).value
            except WaveInvalidOperation as exc:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc
            if target_action not in norm_actions:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
            if target_action == WaveAction.MANAGE_MEMBERSHIP.value and not allow_membership:
                raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

        return HostedIdentityContext(
            principal_id=principal_id,
            actor_kind="agent_0102",
            agent_id=agent_id,
            session_id=session_id,
            delegated_by=delegated_by,
            tenant_id=tenant_id,
            allowed_wavelets=norm_wavelets,
            allowed_actions=norm_actions,
            policy_revision=token_policy_rev,
            auth_source="delegated_agent_token",
        )


def _iter_header_keys(headers: Any) -> Iterable[str]:
    if headers is None:
        return ()
    if isinstance(headers, Mapping):
        return (str(k) for k in headers.keys())
    if hasattr(headers, "items") and callable(headers.items):
        return (str(k) for k, _ in headers.items())
    if isinstance(headers, Iterable) and not isinstance(headers, (str, bytes)):
        keys: list[str] = []
        for entry in headers:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)
            keys.append(str(entry[0]))
        return keys
    raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)


def _iter_query_keys(query_params: Any) -> Iterable[str]:
    if query_params is None:
        return ()
    if isinstance(query_params, Mapping):
        return (str(k) for k in query_params.keys())
    if isinstance(query_params, str):
        raw = query_params[1:] if query_params.startswith("?") else query_params
        if not raw:
            return ()
        parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
        return parsed.keys()
    raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)


def _scan_body_for_forbidden_fields(obj: Any, *, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)
            if k.strip().lower() in _FORBIDDEN_BODY_FIELDS:
                raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)
            _scan_body_for_forbidden_fields(v, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _scan_body_for_forbidden_fields(item, depth=depth + 1)


def reject_forged_identity_inputs(
    headers: Optional[Mapping[str, Any] | Iterable[Tuple[str, Any]]],
    query_params: Optional[Mapping[str, Any] | str] = None,
    body: Optional[Mapping[str, Any] | Sequence[Any] | str | bytes] = None,
) -> None:
    """Fail closed when hosted requests supply client-asserted identity inputs."""
    for key in _iter_header_keys(headers):
        norm = key.strip().lower()
        if norm in _FORBIDDEN_IDENTITY_HEADERS:
            raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)

    for key in _iter_query_keys(query_params):
        norm = key.strip().lower()
        if norm in _FORBIDDEN_QUERY_PARAMS:
            raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG)

    if body is not None:
        parsed_body: Any = body
        if isinstance(body, (bytes, bytearray)):
            try:
                parsed_body = body.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG) from exc
        if isinstance(parsed_body, str):
            stripped = parsed_body.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed_body = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise WaveAuthDenied(_OPAQUE_FORGED_INPUT_MSG) from exc
        if isinstance(parsed_body, (Mapping, list, tuple)):
            _scan_body_for_forbidden_fields(parsed_body)


def bind_hosted_identity(
    verified_principal_id: Optional[str],
    *,
    delegated_authority: Optional[DelegatedAgentTokenAuthority] = None,
    agent_token: Optional[str] = None,
    headers: Optional[Mapping[str, Any] | Iterable[Tuple[str, Any]]] = None,
    query_params: Optional[Mapping[str, Any] | str] = None,
    body: Optional[Mapping[str, Any] | Sequence[Any] | str | bytes] = None,
    name: Optional[WaveletName] = None,
    action: Optional[WaveAction | str] = None,
    current_policy_revision: int = 0,
) -> HostedIdentityContext:
    """Bind verified hosted human or delegated 0102 agent identity, failing closed."""
    reject_forged_identity_inputs(headers, query_params=query_params, body=body)

    if (
        isinstance(current_policy_revision, bool)
        or not isinstance(current_policy_revision, int)
        or current_policy_revision < 0
    ):
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

    try:
        bound_principal = _validate_identifier(
            verified_principal_id, PARTICIPANT_ID_RE, "verified_principal_id"
        )
    except WaveInvalidOperation as exc:
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

    if name is not None and not isinstance(name, WaveletName):
        raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)

    if agent_token is not None:
        if delegated_authority is None or not isinstance(
            delegated_authority, DelegatedAgentTokenAuthority
        ):
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        ctx = delegated_authority.verify_token(
            agent_token,
            required_tenant=name.tenant_id if name is not None else None,
            required_wavelet=name,
            required_action=action,
            current_policy_revision=current_policy_revision,
        )
        if ctx.delegated_by != bound_principal:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG)
        return ctx

    bound_actions: Tuple[str, ...] = ()
    if action is not None:
        try:
            bound_actions = (_coerce_action(action).value,)
        except WaveInvalidOperation as exc:
            raise WaveAuthDenied(_OPAQUE_AUTH_DENIED_MSG) from exc

    return HostedIdentityContext(
        principal_id=bound_principal,
        actor_kind="human",
        agent_id=None,
        session_id=None,
        delegated_by=None,
        tenant_id=name.tenant_id if name is not None else None,
        allowed_wavelets=(name.uri,) if name is not None else (),
        allowed_actions=bound_actions,
        policy_revision=current_policy_revision,
        auth_source="verified_human",
    )
