"""B6 Multi-tenant access control, unified WaveRoomStore compatibility seam, and Red Dog scoped context."""

import copy
from typing import Any, Dict, List, Optional, Set, Tuple

from .contracts import ROOT_TILE_ID
from .registry import EngineRegistry
from .wave.contracts import (
    AUDIENCE_POLICIES,
    MAX_DRAFT_CHARS,
    WaveInvalidOperation,
    WaveletName,
)
from .wave.store import SQLiteWaveStore


class AccessControl:
    """Per-(principal, tenant, tile) authorization store with fail-closed revocation."""

    def __init__(self) -> None:
        self._grants: Dict[Tuple[str, str], Set[str]] = {}

    def grant(self, principal_id: str, tenant_id: str, tile_id: str) -> None:
        if not principal_id or not tenant_id or not tile_id:
            raise ValueError("principal_id, tenant_id, and tile_id are required")
        self._grants.setdefault((principal_id, tenant_id), set()).add(tile_id)

    def revoke(self, principal_id: str, tenant_id: str, tile_id: Optional[str] = None) -> None:
        key = (principal_id, tenant_id)
        if key not in self._grants:
            return
        if tile_id is None:
            del self._grants[key]
        else:
            self._grants[key].discard(tile_id)
            if not self._grants[key]:
                del self._grants[key]

    def granted_tiles_for(self, principal_id: Optional[str]) -> Set[str]:
        if not principal_id:
            return set()
        out: Set[str] = set()
        for (pid, _tenant), tids in self._grants.items():
            if pid == principal_id:
                out.update(tids)
        return out

    def can_read_tile(
        self,
        registry: EngineRegistry,
        principal_id: Optional[str],
        tile_id: str,
    ) -> bool:
        grants = self.granted_tiles_for(principal_id)
        projected = registry.project_for_grants(grants)
        return tile_id in projected["tiles"]

    def get_tile(
        self,
        registry: EngineRegistry,
        principal_id: Optional[str],
        tile_id: str,
    ) -> Dict[str, Any]:
        grants = self.granted_tiles_for(principal_id)
        projected = registry.project_for_grants(grants)
        tile = projected["tiles"].get(tile_id)
        if not tile:
            return {
                "authorized": False,
                "status": "DENIED_OR_UNAVAILABLE",
                "tile_id": tile_id,
                "reason": "Tile is private, revoked, or unavailable for current principal.",
            }
        return {"authorized": True, "revision": projected["revision"], "tile": tile}

    def search(
        self,
        registry: EngineRegistry,
        principal_id: Optional[str],
        query: str,
        scope_tile_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        grants = self.granted_tiles_for(principal_id)
        projected = registry.project_for_grants(grants)
        tiles = projected["tiles"]
        needle = (query or "").strip().lower()

        if scope_tile_id and scope_tile_id not in tiles:
            return {"authorized": False, "revision": projected["revision"], "results": [], "total": 0}

        allowed_pool: Set[str] = set()
        if scope_tile_id:
            stack = [scope_tile_id]
            while stack:
                cur = stack.pop()
                if cur in allowed_pool or cur not in tiles:
                    continue
                allowed_pool.add(cur)
                stack.extend(tiles[cur]["children_tile_ids"])
        else:
            allowed_pool = set(tiles.keys())

        matches: List[Dict[str, Any]] = []
        for tid in sorted(allowed_pool):
            if tid == ROOT_TILE_ID:
                continue
            tile = tiles[tid]
            haystack_parts = [
                tile["tile_id"],
                tile["display_name"],
                tile["owner_namespace"],
                tile["metadata"].get("summary", ""),
                tile["metadata"].get("body", ""),
            ]
            for ch in tile.get("chapters", []):
                haystack_parts.append(ch.get("title", ""))
                haystack_parts.append(ch.get("body", ""))
            haystack = "\n".join(str(part) for part in haystack_parts).lower()
            if not needle or needle in haystack:
                matches.append({
                    "tile_id": tile["tile_id"],
                    "display_name": tile["display_name"],
                    "owner_namespace": tile["owner_namespace"],
                    "parent_tile_id": tile["parent_tile_id"],
                    "tile_kind": tile["tile_kind"],
                    "visibility_scope": tile["visibility_scope"],
                    "snippet": tile["metadata"].get("summary", "")[:140],
                })
        return {
            "authorized": True,
            "revision": projected["revision"],
            "query": needle,
            "scope_tile_id": scope_tile_id,
            "results": matches,
            "total": len(matches),
        }


_LEGACY_AUDIENCE_ALIASES: Dict[str, str] = {
    "stewards": "steward",
    "private": "private_principal",
}


class WaveRoomStore:
    """Compatibility wrapper over SQLiteWaveStore (single room-partitioned WAVE draft store)."""

    def __init__(self, store: Optional[SQLiteWaveStore] = None) -> None:
        self._store = store if store is not None else SQLiteWaveStore(":memory:")
        self._owns_store = store is None

    def close(self) -> None:
        if self._owns_store:
            self._store.close()

    @staticmethod
    def normalize_audience(audience: str) -> str:
        if not isinstance(audience, str) or not audience.strip():
            raise ValueError("audience is required")
        cleaned = audience.strip()
        mapped = _LEGACY_AUDIENCE_ALIASES.get(cleaned, cleaned)
        if mapped not in AUDIENCE_POLICIES:
            raise WaveInvalidOperation(f"Unsupported WAVE audience policy: {audience!r}.")
        return mapped

    @classmethod
    def resolve_wavelet(
        cls,
        tenant_id: str,
        resource_id: str,
        audience: str,
        *,
        thread_id: str = "main",
    ) -> WaveletName:
        if not tenant_id or not resource_id or not audience:
            raise ValueError("tenant_id, resource_id, and audience are required")
        return WaveletName(
            tenant_id=tenant_id,
            context_resource_id=resource_id,
            audience_policy=cls.normalize_audience(audience),
            thread_id=thread_id,
        )

    def save_draft(
        self,
        principal_id: str,
        tenant_id: str,
        resource_id: str,
        audience: str,
        body: str,
        *,
        thread_id: str = "main",
        anchor_key: str = "root",
    ) -> Dict[str, Any]:
        if not principal_id or not tenant_id or not resource_id or not audience:
            raise ValueError("principal_id, tenant_id, resource_id, and audience are required")
        wavelet = self.resolve_wavelet(tenant_id, resource_id, audience, thread_id=thread_id)
        clipped = str(body)[:MAX_DRAFT_CHARS]
        self._store.save_draft(
            principal_id=principal_id,
            wavelet_uri=wavelet.uri,
            anchor_key=anchor_key,
            body=clipped,
        )
        return {
            "saved": True,
            "sent": False,
            "room": {
                "tenant_id": tenant_id,
                "resource_id": resource_id,
                "audience": audience,
                "wavelet_uri": wavelet.uri,
            },
        }

    def read_draft(
        self,
        registry: EngineRegistry,
        access_control: AccessControl,
        principal_id: Optional[str],
        tenant_id: str,
        resource_id: str,
        audience: str,
        *,
        thread_id: str = "main",
        anchor_key: str = "root",
    ) -> Dict[str, Any]:
        if not principal_id:
            return {"authorized": False, "draft": "", "sent": False, "reason": "DENIED"}
        lookup = access_control.get_tile(registry, principal_id, resource_id)
        if not lookup["authorized"]:
            return {"authorized": False, "draft": "", "sent": False, "reason": "DENIED"}
        tile = lookup["tile"]
        if tile.get("owner_namespace") != tenant_id:
            return {"authorized": False, "draft": "", "sent": False, "reason": "DENIED"}
        wavelet = self.resolve_wavelet(tenant_id, resource_id, audience, thread_id=thread_id)
        draft_text = self._store.read_draft(
            principal_id=principal_id,
            wavelet_uri=wavelet.uri,
            anchor_key=anchor_key,
        )
        return {
            "authorized": True,
            "draft": draft_text,
            "sent": False,
            "room": {
                "tenant_id": tenant_id,
                "resource_id": resource_id,
                "audience": audience,
                "wavelet_uri": wavelet.uri,
            },
        }

    def clear_draft(
        self,
        principal_id: str,
        tenant_id: str,
        resource_id: str,
        audience: str,
        *,
        thread_id: str = "main",
    ) -> None:
        if not principal_id or not tenant_id or not resource_id or not audience:
            raise ValueError("principal_id, tenant_id, resource_id, and audience are required")
        wavelet = self.resolve_wavelet(tenant_id, resource_id, audience, thread_id=thread_id)
        self._store.clear_drafts(principal_id=principal_id, wavelet_uri=wavelet.uri)


def build_reddog_context(
    principal_id: Optional[str],
    registry: EngineRegistry,
    access_control: AccessControl,
    tile_id: str,
    caller_tile_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Return read-only Red Dog context strictly bounded to authorized tile/caller/actions."""
    lookup = access_control.get_tile(registry, principal_id, tile_id)
    if not lookup["authorized"]:
        return {
            "authorized": False,
            "tile_id": tile_id,
            "revision": registry.revision,
            "caller_tile_id": caller_tile_id if (caller_tile_id and access_control.can_read_tile(registry, principal_id, caller_tile_id)) else None,
            "permitted_actions": ["back"],
            "notice": "Requested resource is redacted or unavailable.",
        }
    tile = lookup["tile"]
    safe_caller = (
        caller_tile_id
        if caller_tile_id and access_control.can_read_tile(registry, principal_id, caller_tile_id)
        else ROOT_TILE_ID
    )
    return {
        "authorized": True,
        "revision": lookup["revision"],
        "tenant_id": tile["owner_namespace"],
        "tile_id": tile["tile_id"],
        "display_name": tile["display_name"],
        "caller_tile_id": safe_caller,
        "source_pin": copy.deepcopy(tile.get("source_pin")),
        "permitted_actions": ["read", "search_scope", "back", "wave_draft"] if principal_id else ["read", "search_scope", "back"],
    }
