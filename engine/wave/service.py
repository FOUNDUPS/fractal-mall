"""Fail-closed WAVE application service coordinating store, auth, and WaveEnginePort.

Zero-tenant standalone implementation. Re-checks WaveAuthPort before every read,
delta submission, playback, export, search hit, draft read, and live event dispatch.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from .access import WaveAccessController
from .contracts import (
    MAX_GRANT_SECONDS,
    WaveAction,
    WaveAuthDenied,
    WaveEnginePort,
    WaveInvalidOperation,
    WaveletDelta,
    WaveletName,
    WaveletSnapshot,
    canonical_json,
    sha256_hex,
)
from .store import SQLiteWaveStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_engine_factory(
    name: WaveletName,
    deltas: Sequence[Mapping[str, Any]],
) -> WaveEnginePort:
    from .model import WaveletEngine

    return WaveletEngine.recover_from_deltas(name, deltas)


@dataclass(slots=True)
class _Subscription:
    sub_id: str
    principal_id: str
    name: WaveletName
    callback: Callable[[Dict[str, Any]], None]
    resource_owner_tenant: Optional[str] = None

    @property
    def wavelet_uri(self) -> str:
        return self.name.uri

    @property
    def tenant_id(self) -> str:
        return self.name.tenant_id


class WaveService:
    """Authorizing coordinator over SQLiteWaveStore, WaveAccessController, and WaveEnginePort."""

    def __init__(
        self,
        store: SQLiteWaveStore,
        auth: WaveAccessController,
        *,
        engine_factory: Optional[
            Callable[[WaveletName, Sequence[Mapping[str, Any]]], WaveEnginePort]
        ] = None,
        time_provider: Callable[[], str] = _utc_now_iso,
    ) -> None:
        self._store = store
        self._auth = auth
        self._engine_factory = engine_factory or _default_engine_factory
        self._time_provider = time_provider
        self._sub_lock = threading.RLock()
        self._subscriptions: Dict[str, _Subscription] = {}

    def _load_engine(self, name: WaveletName) -> WaveEnginePort:
        self._store.ensure_wavelet(name)
        deltas = self._store.load_deltas(name.uri, since_version=0)
        return self._engine_factory(name, deltas)

    def _preliminary_op_action(self, op: Mapping[str, Any]) -> WaveAction:
        raw_kind = str(
            op.get("kind") or op.get("type") or op.get("op") or "post_blip"
        ).strip().lower()
        if raw_kind in ("add_participant", "remove_participant", "manage_membership"):
            return WaveAction.MANAGE_MEMBERSHIP
        if raw_kind in ("set_gadget_state", "set_gadget", "gadget", "update_gadget"):
            return WaveAction.SET_GADGET
        if raw_kind in ("add_attachment_ref", "add_attachment", "attachment"):
            return WaveAction.ADD_ATTACHMENT
        return WaveAction.POST_BLIP

    def _classify_op_action(
        self,
        op: Mapping[str, Any],
        snapshot: WaveletSnapshot,
        created_authors: Mapping[str, str],
    ) -> tuple[WaveAction, Optional[str]]:
        raw_kind = str(
            op.get("kind") or op.get("type") or op.get("op") or "post_blip"
        ).strip().lower()
        if raw_kind in ("add_participant", "remove_participant", "manage_membership"):
            return WaveAction.MANAGE_MEMBERSHIP, None
        if raw_kind in ("edit_blip", "edit_blip_title", "update_blip", "text_op", "edit"):
            blip_id = op.get("blip_id")
            target_author_id: Optional[str] = None
            if isinstance(blip_id, str):
                if blip_id in created_authors:
                    target_author_id = created_authors[blip_id]
                elif blip_id in snapshot.blips:
                    blip = snapshot.blips[blip_id]
                    if isinstance(blip, Mapping):
                        raw_author = blip.get("author_id")
                        if isinstance(raw_author, str) and raw_author:
                            target_author_id = raw_author
            return WaveAction.EDIT_BLIP, target_author_id
        if raw_kind in ("set_gadget_state", "set_gadget", "gadget", "update_gadget"):
            return WaveAction.SET_GADGET, None
        if raw_kind in ("add_attachment_ref", "add_attachment", "attachment"):
            return WaveAction.ADD_ATTACHMENT, None
        return WaveAction.POST_BLIP, None

    def open_room(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        auth_decision = self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_ROOM,
            resource_owner_tenant=resource_owner_tenant,
        )
        engine = self._load_engine(name)
        snap = engine.snapshot()
        return {
            "authorized": True,
            "reference_only": bool(auth_decision.get("reference_only", False)),
            "policy_revision": self._auth.policy_revision,
            "wavelet": name.to_dict(),
            "snapshot": snap.to_dict(),
        }

    def submit_delta(
        self,
        principal_id: Optional[str],
        delta: WaveletDelta,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not principal_id or delta.actor_id != principal_id:
            raise WaveAuthDenied("Access denied or resource unavailable.")

        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=delta.wavelet_name,
            action=WaveAction.READ_ROOM,
            resource_owner_tenant=resource_owner_tenant,
        )
        for op in delta.ops:
            self._auth.authorize_wave_action(
                principal_id=principal_id,
                name=delta.wavelet_name,
                action=self._preliminary_op_action(op),
                resource_owner_tenant=resource_owner_tenant,
            )

        engine = self._load_engine(delta.wavelet_name)
        current_snap = engine.snapshot()

        created_authors: Dict[str, str] = {}
        for op in delta.ops:
            action, target_author_id = self._classify_op_action(op, current_snap, created_authors)
            self._auth.authorize_wave_action(
                principal_id=principal_id,
                name=delta.wavelet_name,
                action=action,
                resource_owner_tenant=resource_owner_tenant,
                target_author_id=target_author_id,
            )
            if action == WaveAction.POST_BLIP:
                new_bid = op.get("reply_blip_id") or op.get("blip_id")
                if isinstance(new_bid, str) and new_bid:
                    created_authors[new_bid] = principal_id

        payload_digest = sha256_hex(canonical_json(delta.to_dict()))
        cached = self._store.get_idempotency_receipt(
            wavelet_uri=delta.wavelet_name.uri,
            actor_id=delta.actor_id,
            client_op_id=delta.client_op_id,
            payload_digest=payload_digest,
        )
        if cached is not None:
            return cached

        now_iso = str(self._time_provider())
        applied = engine.apply_delta(delta, server_time_iso=now_iso)
        if isinstance(applied, Mapping) and isinstance(applied.get("delta"), Mapping):
            delta_record = dict(applied["delta"])
        elif isinstance(applied, Mapping):
            delta_record = dict(applied)
        else:
            delta_record = {}

        delta_record.setdefault("wavelet_uri", delta.wavelet_name.uri)
        delta_record.setdefault("base_version", delta.base_version)
        delta_record.setdefault("actor_id", delta.actor_id)
        delta_record.setdefault("actor_kind", delta.actor_kind)
        delta_record.setdefault("client_op_id", delta.client_op_id)
        delta_record.setdefault("ops", [dict(o) for o in delta.ops])
        delta_record.setdefault("server_time_iso", now_iso)
        if delta.source_anchor is not None:
            delta_record.setdefault("source_anchor", delta.source_anchor.to_dict())

        if isinstance(applied, Mapping) and isinstance(applied.get("snapshot"), Mapping):
            snapshot_record = dict(applied["snapshot"])
        else:
            snapshot_record = engine.snapshot().to_dict()

        receipt = self._store.append_delta_record(
            wavelet_uri=delta.wavelet_name.uri,
            actor_id=delta.actor_id,
            client_op_id=delta.client_op_id,
            payload_digest=payload_digest,
            delta_record=delta_record,
            snapshot_record=snapshot_record,
        )

        self._dispatch_live_event(
            delta.wavelet_name,
            {
                "event": "delta",
                "wavelet_uri": delta.wavelet_name.uri,
                "server_version": receipt["server_version"],
                "history_hash": receipt["history_hash"],
                "actor_id": delta.actor_id,
                "client_op_id": delta.client_op_id,
            },
        )
        return receipt

    def playback(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        target_version: int,
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_HISTORY,
            resource_owner_tenant=resource_owner_tenant,
        )
        engine = self._load_engine(name)
        snap = engine.replay_to_version(target_version)
        return {
            "authorized": True,
            "wavelet": name.to_dict(),
            "target_version": target_version,
            "snapshot": snap.to_dict(),
        }

    def catch_up(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        since_version: int = 0,
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_DELTAS,
            resource_owner_tenant=resource_owner_tenant,
        )
        engine = self._load_engine(name)
        deltas = engine.catch_up(since_version)
        return {
            "authorized": True,
            "wavelet": name.to_dict(),
            "since_version": since_version,
            "deltas": deltas,
        }

    def scoped_search(
        self,
        principal_id: Optional[str],
        query: str,
        candidate_names: Sequence[WaveletName],
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        authorized_by_uri: Dict[str, WaveletName] = {}
        for candidate in candidate_names:
            try:
                self._auth.authorize_wave_action(
                    principal_id=principal_id,
                    name=candidate,
                    action=WaveAction.SEARCH,
                    resource_owner_tenant=resource_owner_tenant,
                )
            except WaveAuthDenied:
                continue
            authorized_by_uri[candidate.uri] = candidate

        if not authorized_by_uri:
            return {"authorized": True, "query": query, "hits": [], "total": 0}

        raw_hits = self._store.search_blips_in_wavelets(
            list(authorized_by_uri.keys()),
            query,
        )
        verified_hits: List[Dict[str, Any]] = []
        for hit in raw_hits:
            hit_uri = hit["wavelet_uri"]
            hit_name = authorized_by_uri.get(hit_uri) or WaveletName.from_uri(hit_uri)
            try:
                self._auth.authorize_wave_action(
                    principal_id=principal_id,
                    name=hit_name,
                    action=WaveAction.SEARCH,
                    resource_owner_tenant=resource_owner_tenant,
                )
            except WaveAuthDenied:
                continue
            verified_hits.append(hit)

        return {
            "authorized": True,
            "query": query,
            "hits": verified_hits,
            "total": len(verified_hits),
        }

    def export_room(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        *,
        sink_target: Optional[str] = None,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.EXPORT,
            resource_owner_tenant=resource_owner_tenant,
        )
        if sink_target is not None:
            self._store.validate_sink(sink_target)
        engine = self._load_engine(name)
        snap = engine.snapshot()
        deltas = self._store.load_deltas(name.uri, since_version=0)
        return {
            "authorized": True,
            "wavelet": name.to_dict(),
            "snapshot": snap.to_dict(),
            "deltas": deltas,
        }

    def save_draft(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        anchor_key: str,
        body: str,
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.WRITE_DRAFT,
            resource_owner_tenant=resource_owner_tenant,
        )
        assert principal_id is not None
        return self._store.save_draft(
            principal_id=principal_id,
            wavelet_uri=name.uri,
            anchor_key=anchor_key,
            body=body,
        )

    def read_draft(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        anchor_key: str,
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> str:
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.READ_DRAFT,
            resource_owner_tenant=resource_owner_tenant,
        )
        assert principal_id is not None
        return self._store.read_draft(
            principal_id=principal_id,
            wavelet_uri=name.uri,
            anchor_key=anchor_key,
        )

    def grant_access(
        self,
        principal_id: str,
        tenant_id: Optional[str] = None,
        wavelet_uri: Optional[str] = None,
        role: Optional[str] = None,
        *,
        name: Optional[WaveletName] = None,
        ttl_seconds: int | float = MAX_GRANT_SECONDS,
        can_reply_inline: bool = False,
        resource_owner_tenant: Optional[str] = None,
        delegated_by: Optional[str] = None,
        granter_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        target_uri = name.uri if name is not None else wavelet_uri
        target_tenant = tenant_id or (name.tenant_id if name is not None else None)
        if not target_uri or not target_tenant or not role:
            raise WaveInvalidOperation("tenant_id, wavelet_uri (or name), and role are required.")

        if granter_id is not None:
            self._auth.authorize_wave_action(
                principal_id=granter_id,
                name=WaveletName.from_uri(target_uri),
                action=WaveAction.MANAGE_MEMBERSHIP,
            )

        return self._auth.grant(
            principal_id=principal_id,
            tenant_id=target_tenant,
            wavelet_uri=target_uri,
            role=role,
            ttl_seconds=ttl_seconds,
            can_reply_inline=can_reply_inline,
            resource_owner_tenant=resource_owner_tenant,
            delegated_by=delegated_by,
        )

    def revoke_access(
        self,
        principal_id: str,
        tenant_id: Optional[str] = None,
        wavelet_uri: Optional[str] = None,
        *,
        name: Optional[WaveletName] = None,
        granter_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        target_uri = name.uri if name is not None else wavelet_uri
        target_tenant = tenant_id or (name.tenant_id if name is not None else None)

        if granter_id is not None:
            if target_uri is None:
                raise WaveInvalidOperation("wavelet_uri or name is required when granter_id is provided.")
            self._auth.authorize_wave_action(
                principal_id=granter_id,
                name=WaveletName.from_uri(target_uri),
                action=WaveAction.MANAGE_MEMBERSHIP,
            )

        result = self._auth.revoke(
            principal_id=principal_id,
            tenant_id=target_tenant,
            wavelet_uri=target_uri,
        )

        if target_uri is not None:
            self._store.clear_drafts(principal_id=principal_id, wavelet_uri=target_uri)
        elif target_tenant is None:
            self._store.clear_drafts(principal_id=principal_id, wavelet_uri=None)
        else:
            for uri in result.get("revoked_uris", ()):
                self._store.clear_drafts(principal_id=principal_id, wavelet_uri=uri)

        to_evict: List[_Subscription] = []
        with self._sub_lock:
            for sub_id, sub in list(self._subscriptions.items()):
                if sub.principal_id != principal_id:
                    continue
                if target_tenant is not None and sub.tenant_id != target_tenant:
                    continue
                if target_uri is not None and sub.wavelet_uri != target_uri:
                    continue
                to_evict.append(self._subscriptions.pop(sub_id))

        for sub in to_evict:
            sub.callback({"event": "revoked", "wavelet_uri": sub.wavelet_uri})

        out = dict(result)
        out["evicted_subscriptions"] = [sub.sub_id for sub in to_evict]
        return out

    def subscribe(
        self,
        principal_id: Optional[str],
        name: WaveletName,
        callback: Callable[[Dict[str, Any]], None],
        *,
        resource_owner_tenant: Optional[str] = None,
    ) -> str:
        if not callable(callback):
            raise WaveInvalidOperation("Subscription callback must be callable.")
        self._auth.authorize_wave_action(
            principal_id=principal_id,
            name=name,
            action=WaveAction.SUBSCRIBE,
            resource_owner_tenant=resource_owner_tenant,
        )
        assert principal_id is not None
        sub_id = uuid.uuid4().hex
        with self._sub_lock:
            self._subscriptions[sub_id] = _Subscription(
                sub_id=sub_id,
                principal_id=principal_id,
                name=name,
                callback=callback,
                resource_owner_tenant=resource_owner_tenant,
            )
        return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        with self._sub_lock:
            return self._subscriptions.pop(sub_id, None) is not None

    def _dispatch_live_event(
        self,
        name: WaveletName,
        payload: Mapping[str, Any],
    ) -> None:
        with self._sub_lock:
            candidates = [
                sub for sub in self._subscriptions.values() if sub.wavelet_uri == name.uri
            ]

        for sub in candidates:
            try:
                self._auth.authorize_wave_action(
                    principal_id=sub.principal_id,
                    name=sub.name,
                    action=WaveAction.SUBSCRIBE,
                    resource_owner_tenant=sub.resource_owner_tenant,
                )
            except WaveAuthDenied:
                with self._sub_lock:
                    removed = self._subscriptions.pop(sub.sub_id, None)
                if removed is not None:
                    removed.callback({"event": "revoked", "wavelet_uri": removed.wavelet_uri})
                continue
            sub.callback(dict(payload))
