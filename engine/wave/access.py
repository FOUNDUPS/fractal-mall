"""Fail-closed WAVE authorization controller implementing WaveAuthPort.

Supports durable grant storage via SQLiteWaveStore, monotonic policy_revision,
bounded grant TTLs, cross-tenant reference_only enforcement, and immediate revocation.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from .contracts import (
    ALLOWED_ROLES,
    MAX_GRANT_SECONDS,
    PARTICIPANT_ID_RE,
    TENANT_RE,
    WaveAction,
    WaveAuthDenied,
    WaveInvalidOperation,
    WaveRevokedError,
    WaveletName,
    _validate_identifier,
)
from .store import SQLiteWaveStore

ALL_WAVE_ACTIONS = frozenset(WaveAction)

CURATOR_ACTIONS = ALL_WAVE_ACTIONS - frozenset({WaveAction.MANAGE_MEMBERSHIP})

CONTRIBUTOR_BASE_ACTIONS = frozenset(
    {
        WaveAction.READ_ROOM,
        WaveAction.READ_DELTAS,
        WaveAction.READ_HISTORY,
        WaveAction.READ_DRAFT,
        WaveAction.READ_ATTACHMENT,
        WaveAction.WRITE_DRAFT,
        WaveAction.SEARCH,
        WaveAction.POST_BLIP,
        WaveAction.ADD_ATTACHMENT,
        WaveAction.SUBSCRIBE,
        WaveAction.EXPORT,
    }
)

STAKEHOLDER_BASE_ACTIONS = frozenset(
    {
        WaveAction.READ_ROOM,
        WaveAction.READ_DELTAS,
        WaveAction.READ_HISTORY,
        WaveAction.READ_DRAFT,
        WaveAction.READ_ATTACHMENT,
        WaveAction.WRITE_DRAFT,
        WaveAction.SEARCH,
        WaveAction.SUBSCRIBE,
    }
)

PUBLIC_VISITOR_ACTIONS = frozenset(
    {
        WaveAction.READ_ROOM,
        WaveAction.READ_DELTAS,
        WaveAction.READ_HISTORY,
        WaveAction.READ_ATTACHMENT,
        WaveAction.SEARCH,
        WaveAction.SUBSCRIBE,
    }
)

REFERENCE_ONLY_ACTIONS = frozenset(
    {
        WaveAction.READ_ROOM,
        WaveAction.READ_DELTAS,
        WaveAction.READ_HISTORY,
        WaveAction.READ_ATTACHMENT,
        WaveAction.SEARCH,
        WaveAction.SUBSCRIBE,
    }
)

_OPAQUE_DENIED_MSG = "Access denied or resource unavailable."


def _coerce_action(action: WaveAction | str) -> WaveAction:
    if isinstance(action, WaveAction):
        return action
    if isinstance(action, str):
        try:
            return WaveAction(action)
        except ValueError as exc:
            raise WaveInvalidOperation(f"Unsupported WaveAction: {action!r}.") from exc
    raise WaveInvalidOperation("Invalid WaveAction type.")


class WaveAccessController:
    """Role-based, TTL-bounded, fail-closed WAVE authorization controller."""

    def __init__(
        self,
        store: Optional[SQLiteWaveStore] = None,
        *,
        time_provider: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._time_provider = time_provider
        self._lock = threading.RLock()
        self._policy_revision = 0
        self._grants: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

        if self._store is not None:
            self._sync_from_store()

    def _sync_from_store(self) -> None:
        if self._store is None:
            return
        loaded_grants, max_rev = self._store.load_grants()
        refreshed: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for g in loaded_grants:
            key = (str(g["principal_id"]), str(g["tenant_id"]), str(g["wavelet_uri"]))
            refreshed[key] = dict(g)
        self._grants = refreshed
        if max_rev > self._policy_revision:
            self._policy_revision = max_rev

    def _next_revision(self) -> int:
        if self._store is not None and hasattr(self._store, "next_policy_revision"):
            rev = int(self._store.next_policy_revision())
            if rev > self._policy_revision:
                self._policy_revision = rev
            return self._policy_revision
        self._policy_revision += 1
        return self._policy_revision

    @property
    def policy_revision(self) -> int:
        with self._lock:
            self._sync_from_store()
            return self._policy_revision

    def grant(
        self,
        *,
        principal_id: str,
        tenant_id: str,
        wavelet_uri: str,
        role: str,
        ttl_seconds: int | float = MAX_GRANT_SECONDS,
        can_reply_inline: bool = False,
        resource_owner_tenant: Optional[str] = None,
        delegated_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        _validate_identifier(principal_id, PARTICIPANT_ID_RE, "principal_id")
        _validate_identifier(tenant_id, TENANT_RE, "tenant_id")
        WaveletName.from_uri(wavelet_uri)
        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise WaveInvalidOperation("Invalid role.")
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or ttl_seconds <= 0
            or ttl_seconds > MAX_GRANT_SECONDS
        ):
            raise WaveInvalidOperation(
                f"ttl_seconds must satisfy 0 < ttl_seconds <= {MAX_GRANT_SECONDS}."
            )
        if resource_owner_tenant is not None:
            _validate_identifier(resource_owner_tenant, TENANT_RE, "resource_owner_tenant")
        if delegated_by is not None:
            _validate_identifier(delegated_by, PARTICIPANT_ID_RE, "delegated_by")

        with self._lock:
            self._sync_from_store()
            now = float(self._time_provider())
            revision = self._next_revision()
            record: Dict[str, Any] = {
                "grant_id": uuid.uuid4().hex,
                "principal_id": principal_id,
                "tenant_id": tenant_id,
                "wavelet_uri": wavelet_uri,
                "role": role,
                "can_reply_inline": bool(can_reply_inline),
                "resource_owner_tenant": resource_owner_tenant,
                "delegated_by": delegated_by,
                "granted_at": now,
                "expires_at": now + float(ttl_seconds),
                "revoked_at": None,
                "policy_revision": revision,
            }
            key = (principal_id, tenant_id, wavelet_uri)
            self._grants[key] = record
            if self._store is not None:
                self._store.upsert_grant(record)
                self._store.append_audit_log(
                    event_type="GRANT_ISSUED",
                    principal_id=principal_id,
                    tenant_id=tenant_id,
                    wavelet_uri=wavelet_uri,
                    policy_revision=revision,
                    detail={
                        "role": role,
                        "can_reply_inline": bool(can_reply_inline),
                        "resource_owner_tenant": resource_owner_tenant,
                        "delegated_by": delegated_by,
                        "expires_at": record["expires_at"],
                    },
                )
            return dict(record)

    def revoke(
        self,
        *,
        principal_id: str,
        tenant_id: Optional[str] = None,
        wavelet_uri: Optional[str] = None,
    ) -> Dict[str, Any]:
        _validate_identifier(principal_id, PARTICIPANT_ID_RE, "principal_id")
        if tenant_id is not None:
            _validate_identifier(tenant_id, TENANT_RE, "tenant_id")
        if wavelet_uri is not None:
            WaveletName.from_uri(wavelet_uri)

        with self._lock:
            self._sync_from_store()
            now = float(self._time_provider())
            revision = self._next_revision()

            revoked_uris: List[str] = []
            revoked_count = 0
            for (pid, tid, uri), rec in self._grants.items():
                if pid != principal_id:
                    continue
                if tenant_id is not None and tid != tenant_id:
                    continue
                if wavelet_uri is not None and uri != wavelet_uri:
                    continue
                if rec.get("revoked_at") is None:
                    rec["revoked_at"] = now
                    rec["policy_revision"] = revision
                    revoked_count += 1
                    revoked_uris.append(uri)

            if self._store is not None:
                self._store.mark_grants_revoked(
                    principal_id=principal_id,
                    tenant_id=tenant_id,
                    wavelet_uri=wavelet_uri,
                    revoked_at=now,
                    policy_revision=revision,
                )
                if wavelet_uri is not None:
                    self._store.clear_drafts(principal_id=principal_id, wavelet_uri=wavelet_uri)
                elif tenant_id is None:
                    self._store.clear_drafts(principal_id=principal_id, wavelet_uri=None)
                else:
                    for uri in revoked_uris:
                        self._store.clear_drafts(principal_id=principal_id, wavelet_uri=uri)

                self._store.append_audit_log(
                    event_type="GRANT_REVOKED",
                    principal_id=principal_id,
                    tenant_id=tenant_id,
                    wavelet_uri=wavelet_uri,
                    policy_revision=revision,
                    detail={"revoked_count": revoked_count, "revoked_uris": sorted(set(revoked_uris))},
                )

            return {
                "revoked": True,
                "principal_id": principal_id,
                "tenant_id": tenant_id,
                "wavelet_uri": wavelet_uri,
                "revoked_count": revoked_count,
                "revoked_uris": sorted(set(revoked_uris)),
                "policy_revision": revision,
            }

    def _is_grant_active(self, record: Optional[Dict[str, Any]], now: float) -> Tuple[bool, bool]:
        """Return (is_active, was_revoked)."""
        if record is None:
            return False, False
        if record.get("revoked_at") is not None:
            return False, True
        if now >= float(record["expires_at"]):
            return False, False
        return True, False

    def _has_active_tenant_grant(self, principal_id: str, tenant_id: str, now: float) -> Tuple[bool, bool]:
        saw_revoked = False
        for (pid, tid, _uri), rec in self._grants.items():
            if pid != principal_id or tid != tenant_id:
                continue
            active, revoked = self._is_grant_active(rec, now)
            if active:
                return True, False
            if revoked:
                saw_revoked = True
        return False, saw_revoked

    def _role_permits(
        self,
        *,
        role: str,
        can_reply_inline: bool,
        principal_id: str,
        name: WaveletName,
        action: WaveAction,
        target_author_id: Optional[str],
    ) -> bool:
        if role == "owner":
            return True
        if role == "curator":
            return action in CURATOR_ACTIONS
        if role == "contributor":
            if action in CONTRIBUTOR_BASE_ACTIONS:
                return True
            if action == WaveAction.EDIT_BLIP:
                return target_author_id is not None and target_author_id == principal_id
            return False
        if role == "stakeholder":
            if action in STAKEHOLDER_BASE_ACTIONS:
                return True
            if can_reply_inline:
                if action == WaveAction.POST_BLIP:
                    return True
                if action == WaveAction.EDIT_BLIP:
                    return target_author_id is not None and target_author_id == principal_id
            return False
        if role == "public_visitor":
            if name.audience_policy != "public":
                return False
            return action in PUBLIC_VISITOR_ACTIONS
        return False

    def authorize_wave_action(
        self,
        *,
        principal_id: Optional[str],
        name: WaveletName,
        action: WaveAction | str,
        resource_owner_tenant: Optional[str] = None,
        target_author_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        wave_action = _coerce_action(action)
        if resource_owner_tenant is not None:
            _validate_identifier(resource_owner_tenant, TENANT_RE, "resource_owner_tenant")

        if not isinstance(principal_id, str) or not principal_id or not PARTICIPANT_ID_RE.match(principal_id):
            raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

        with self._lock:
            self._sync_from_store()
            now = float(self._time_provider())
            primary = self._grants.get((principal_id, name.tenant_id, name.uri))
            active, was_revoked = self._is_grant_active(primary, now)
            if not active:
                if was_revoked:
                    raise WaveRevokedError(_OPAQUE_DENIED_MSG)
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

            assert primary is not None
            granted_owner_tenant = primary.get("resource_owner_tenant")
            if (
                granted_owner_tenant is not None
                and resource_owner_tenant is not None
                and resource_owner_tenant != granted_owner_tenant
            ):
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

            effective_owner_tenant = (
                resource_owner_tenant
                if resource_owner_tenant is not None
                else granted_owner_tenant
            )
            reference_only = False
            if effective_owner_tenant is not None and effective_owner_tenant != name.tenant_id:
                explicit_xref = granted_owner_tenant == effective_owner_tenant
                has_owner_grant, owner_revoked = self._has_active_tenant_grant(
                    principal_id,
                    effective_owner_tenant,
                    now,
                )
                if owner_revoked:
                    raise WaveRevokedError(_OPAQUE_DENIED_MSG)
                if not explicit_xref and not has_owner_grant:
                    raise WaveAuthDenied(_OPAQUE_DENIED_MSG)
                reference_only = True
                if wave_action not in REFERENCE_ONLY_ACTIONS:
                    raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

            role = str(primary["role"])
            can_reply_inline = bool(primary.get("can_reply_inline", False))
            if not self._role_permits(
                role=role,
                can_reply_inline=can_reply_inline,
                principal_id=principal_id,
                name=name,
                action=wave_action,
                target_author_id=target_author_id,
            ):
                raise WaveAuthDenied(_OPAQUE_DENIED_MSG)

            return {
                "authorized": True,
                "principal_id": principal_id,
                "tenant_id": name.tenant_id,
                "wavelet_uri": name.uri,
                "action": wave_action.value,
                "role": role,
                "reference_only": reference_only,
                "policy_revision": self._policy_revision,
            }

    def is_active(self, principal_id: str, tenant_id: str, wavelet_uri: str) -> bool:
        with self._lock:
            self._sync_from_store()
            now = float(self._time_provider())
            rec = self._grants.get((principal_id, tenant_id, wavelet_uri))
            active, _ = self._is_grant_active(rec, now)
            return active

    def has_wavelet_grants(self, wavelet_uri: str) -> bool:
        WaveletName.from_uri(wavelet_uri)
        with self._lock:
            self._sync_from_store()
            return any(uri == wavelet_uri for (_pid, _tid, uri) in self._grants)

    def list_active_grants_for_principal(self, principal_id: str) -> List[Dict[str, Any]]:
        if not isinstance(principal_id, str) or not principal_id:
            return []
        with self._lock:
            self._sync_from_store()
            now = float(self._time_provider())
            out: List[Dict[str, Any]] = []
            for (pid, _tid, _uri), rec in sorted(self._grants.items()):
                if pid != principal_id:
                    continue
                active, _ = self._is_grant_active(rec, now)
                if active:
                    out.append(dict(rec))
            return out
