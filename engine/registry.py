"""B2 Standalone atomic registry, route reconciliation, and visibility projection."""

import copy
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from .contracts import ROOT_TILE_ID, SHELL_ROUTES, GRAPH_SCHEMA_VERSION, make_root_tile, normalize_package


class EngineRegistry:
    """Zero-tenant standalone Mall registry with atomic commit/rollback and strict public projection."""

    def __init__(self) -> None:
        self._revision = 0
        self._packages: Dict[str, Any] = {}
        self._snapshot = self._compose([])

    @property
    def is_booted(self) -> bool:
        return True

    @property
    def revision(self) -> int:
        return self._revision

    def snapshot(self) -> Dict[str, Any]:
        return copy.deepcopy(self._snapshot)

    def _compose(self, packages: Iterable[Any]) -> Dict[str, Any]:
        tiles: Dict[str, Dict[str, Any]] = {ROOT_TILE_ID: make_root_tile()}
        catalog: List[Dict[str, Any]] = []
        routes: Dict[str, Dict[str, Any]] = {route: {"kind": "shell", "target": route} for route in SHELL_ROUTES}
        hosts: Dict[str, str] = {}
        manifests: Dict[str, Dict[str, Any]] = {}

        for package in packages:
            manifest, pkg_tiles = normalize_package(package)
            fid = manifest["foundup_id"]
            if fid in manifests:
                raise ValueError(f"duplicate foundup_id in batch: {fid!r}")

            route = manifest["route"]
            if route in routes:
                raise ValueError(f"conflicting route {route!r} for {fid!r}")

            for host in manifest.get("allowed_hosts", []):
                if host in hosts:
                    raise ValueError(f"conflicting host {host!r} already assigned to {hosts[host]!r}")
                hosts[host] = fid

            for tid in pkg_tiles:
                if tid in tiles:
                    raise ValueError(f"duplicate tile_id across packages: {tid!r}")

            manifests[fid] = manifest
            routes[route] = {"kind": "foundup", "foundup_id": fid, "root_tile_id": f"tile:{fid}:root"}
            tiles.update(pkg_tiles)

        # Verify containment acyclicity, populate children_tile_ids, and validate cross-links.
        for tid, tile in tiles.items():
            if tid == ROOT_TILE_ID:
                continue
            visited: Set[str] = set()
            cursor: Optional[str] = tid
            while cursor and cursor != ROOT_TILE_ID:
                if cursor in visited or cursor not in tiles:
                    raise ValueError(f"invalid or cyclic containment starting at {tid!r}")
                visited.add(cursor)
                cursor = tiles[cursor]["parent_tile_id"]
            if cursor != ROOT_TILE_ID:
                raise ValueError(f"tile {tid!r} does not reach {ROOT_TILE_ID}")

            parent_id = tile["parent_tile_id"]
            if tid not in tiles[parent_id]["children_tile_ids"]:
                tiles[parent_id]["children_tile_ids"].append(tid)

            for link in tile["dag_edges"]["cross_links"]:
                if link not in tiles:
                    raise ValueError(f"dangling cross_link {link!r} on {tid!r}")
                target_tile = tiles[link]
                if tile["visibility_scope"] == "public" and target_tile["visibility_scope"] != "public":
                    raise ValueError(f"public tile {tid!r} cannot link directly to non-public {link!r}")

        tiles[ROOT_TILE_ID]["children_tile_ids"].sort()
        for fid in sorted(manifests):
            m = manifests[fid]
            catalog.append({
                "foundup_id": fid,
                "name": m["name"],
                "version": m["version"],
                "tier": m["tier"],
                "lifecycle_stage": m["lifecycle_stage"],
                "category": m.get("category", "research"),
                "route": m["route"],
                "root_tile_id": f"tile:{fid}:root",
                "is_invite_only": bool(m.get("is_invite_only", False)),
            })

        return {
            "schema_version": GRAPH_SCHEMA_VERSION,
            "scope": "private_full",
            "revision": self._revision + 1 if manifests else 0,
            "root_tile_id": ROOT_TILE_ID,
            "manifests": manifests,
            "catalog": catalog,
            "routes": routes,
            "hosts": hosts,
            "tiles": tiles,
        }

    def stage_and_commit(self, packages: Iterable[Any], expected_revision: Optional[int] = None) -> Dict[str, Any]:
        """Validate the complete package set atomically; leave prior snapshot untouched on error."""
        if expected_revision is not None and expected_revision != self._revision:
            raise ValueError(f"stale revision {expected_revision} != current {self._revision}")
        pkg_list = list(packages)
        candidate = self._compose(pkg_list)
        next_rev = self._revision + 1 if pkg_list else self._revision + (1 if self._packages else 0)
        candidate["revision"] = next_rev

        stored: Dict[str, Any] = {}
        for pkg in pkg_list:
            m, _ = normalize_package(pkg)
            stored[m["foundup_id"]] = copy.deepcopy(pkg)

        self._packages = stored
        self._revision = next_rev
        self._snapshot = candidate
        return self.snapshot()

    def add_package(self, package: Any, expected_revision: Optional[int] = None) -> Dict[str, Any]:
        manifest, _ = normalize_package(package)
        fid = manifest["foundup_id"]
        if fid in self._packages:
            raise ValueError(f"package already registered: {fid!r}")
        combined = list(self._packages.values()) + [package]
        return self.stage_and_commit(combined, expected_revision=expected_revision)

    def remove_package(self, foundup_id: str, expected_revision: Optional[int] = None) -> Dict[str, Any]:
        if foundup_id not in self._packages:
            raise ValueError(f"unknown foundup_id: {foundup_id!r}")
        remaining = [pkg for fid, pkg in sorted(self._packages.items()) if fid != foundup_id]
        return self.stage_and_commit(remaining, expected_revision=expected_revision)

    def resolve_route(self, route: str) -> Dict[str, Any]:
        normalized = route if route in SHELL_ROUTES else route.rstrip("/") + "/"
        entry = self._snapshot["routes"].get(normalized) or self._snapshot["routes"].get(route)
        if not entry:
            return {"kind": "not_found", "target": route}
        return copy.deepcopy(entry)

    def project_for_grants(self, granted_tile_ids: Optional[Set[str]] = None) -> Dict[str, Any]:
        """Project ONLY public tiles plus any explicitly granted private/member tile IDs."""
        grants = set(granted_tile_ids or ())
        src_tiles = self._snapshot["tiles"]
        visible_ids: Set[str] = {
            tid for tid, tile in src_tiles.items()
            if tile["visibility_scope"] == "public" or tid in grants
        }
        visible_tiles: Dict[str, Dict[str, Any]] = {}
        for tid in sorted(visible_ids):
            tile = copy.deepcopy(src_tiles[tid])
            tile["children_tile_ids"] = [c for c in tile["children_tile_ids"] if c in visible_ids]
            tile["dag_edges"]["cross_links"] = [x for x in tile["dag_edges"]["cross_links"] if x in visible_ids]
            visible_tiles[tid] = tile

        visible_catalog = [
            copy.deepcopy(entry)
            for entry in self._snapshot["catalog"]
            if entry["root_tile_id"] in visible_ids and not entry["is_invite_only"]
        ]
        # Prune invite-only routes from unauthenticated public catalog, keep authorized route objects when root visible.
        visible_routes = {
            r: copy.deepcopy(info)
            for r, info in self._snapshot["routes"].items()
            if info["kind"] == "shell" or info.get("root_tile_id") in visible_ids
        }
        return {
            "schema_version": GRAPH_SCHEMA_VERSION,
            "scope": "public_mall" if not grants else "scoped_mall",
            "revision": self._revision,
            "root_tile_id": ROOT_TILE_ID,
            "catalog": visible_catalog,
            "routes": visible_routes,
            "tiles": visible_tiles,
        }

    def project_public(self) -> Dict[str, Any]:
        return self.project_for_grants(granted_tile_ids=None)

    def reconcile_ids(self) -> Dict[str, Any]:
        """Compare approved manifest IDs, catalog-emitted IDs, and public visible IDs."""
        approved = [fid for fid, m in sorted(self._snapshot["manifests"].items()) if not m.get("is_invite_only", False)]
        emitted = [c["foundup_id"] for c in self._snapshot["catalog"] if not c.get("is_invite_only", False)]
        pub = self.project_public()
        visible = [
            pub["tiles"][tid]["owner_namespace"]
            for tid in pub["tiles"][ROOT_TILE_ID]["children_tile_ids"]
            if tid in pub["tiles"]
        ]
        dupes = sorted({x for x in visible if visible.count(x) > 1})
        return {
            "approved_ids": approved,
            "emitted_ids": emitted,
            "visible_ids": visible,
            "missing": sorted(set(approved) - set(visible)),
            "extra": sorted(set(visible) - set(approved)),
            "duplicates": dupes,
        }
