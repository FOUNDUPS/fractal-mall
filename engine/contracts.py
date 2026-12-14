"""Shared contracts and normalizers for the standalone Fractal Mall Engine."""

import copy
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple


GRAPH_SCHEMA_VERSION = "fractal_tile_graph.v1"
ROOT_TILE_ID = "tile:mall:root"
IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ROUTE_RE = re.compile(r"^/f/[a-z][a-z0-9_]{0,63}/?$")

ALLOWED_SURFACES = ("code", "document", "canvas", "video", "audio", "tool")
ALLOWED_VISIBILITIES = ("public", "member", "private")

VALID_TIERS = frozenset({
    "F0_DAE", "F1_OPO", "F2_GROWTH", "F3_INFRA", "F4_MEGA", "F5_SYSTEMIC",
})
VALID_STAGES = frozenset({
    "idea", "poc", "soft-proto", "proto", "mvp", "launch",
    "incubating", "externalized", "federated", "active", "staging",
})
SHELL_ROUTES = frozenset({
    "/", "/discover", "/wallet", "/search", "/settings", "/auth/callback",
})


def make_root_tile() -> Dict[str, Any]:
    """Create the empty Mall root tile."""
    return {
        "tile_id": ROOT_TILE_ID,
        "display_name": "Fractal Mall",
        "parent_tile_id": None,
        "tile_kind": "system_cube",
        "owner_namespace": "mall",
        "visibility_scope": "public",
        "children_tile_ids": [],
        "chapters": [],
        "metadata": {
            "summary": "Standalone Fractal Mall root",
            "fixture_surfaces": [],
        },
        "source_pin": None,
        "dag_edges": {
            "cross_links": [],
            "imports_tiles": [],
            "used_by_foundups": [],
            "reusable_candidates": [],
            "oss_candidates": [],
            "collection_refs": [],
        },
    }


def validate_manifest(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and normalize a FoundUp manifest against engine entry rules."""
    if not isinstance(record, Mapping):
        raise ValueError("manifest must be a mapping")
    foundup_id = record.get("foundup_id")
    if not isinstance(foundup_id, str) or not IDENTIFIER_RE.fullmatch(foundup_id):
        raise ValueError(f"invalid foundup_id: {foundup_id!r}")
    if foundup_id == "mall":
        raise ValueError("reserved foundup_id: mall")

    name = record.get("name")
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 160:
        raise ValueError("invalid manifest name")
    version = record.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("invalid manifest version")
    tier = record.get("tier")
    if tier not in VALID_TIERS:
        raise ValueError(f"invalid manifest tier: {tier!r}")
    stage = record.get("lifecycle_stage")
    if stage not in VALID_STAGES:
        raise ValueError(f"invalid manifest lifecycle_stage: {stage!r}")

    route = record.get("route", f"/f/{foundup_id}/")
    if not isinstance(route, str) or not ROUTE_RE.fullmatch(route):
        raise ValueError(f"invalid manifest route: {route!r}")
    normalized_route = route.rstrip("/") + "/"
    if normalized_route != f"/f/{foundup_id}/":
        raise ValueError(f"manifest route {route!r} does not match /f/{foundup_id}/")

    hosts = record.get("allowed_hosts", [])
    if not isinstance(hosts, list) or any(not isinstance(h, str) or not h.strip() for h in hosts):
        raise ValueError("invalid manifest allowed_hosts")

    capabilities = record.get("capabilities", [])
    if not isinstance(capabilities, list) or any(not isinstance(c, str) or not c.strip() for c in capabilities):
        raise ValueError("invalid manifest capabilities")

    normalized = copy.deepcopy(dict(record))
    normalized["route"] = normalized_route
    normalized["allowed_hosts"] = [h.strip().lower() for h in hosts]
    normalized["capabilities"] = list(capabilities)
    normalized.setdefault("category", "research")
    normalized.setdefault("is_invite_only", False)
    return normalized


def validate_tile(
    row: Mapping[str, Any],
    owner: str,
    seen_ids: Optional[set] = None,
) -> Dict[str, Any]:
    """Validate and normalize a single resource or graph tile within an owner namespace."""
    if not isinstance(row, Mapping):
        raise ValueError("tile entry must be a mapping")
    key = row.get("tile_id")
    prefix = f"tile:{owner}:"
    if (
        not isinstance(key, str)
        or not key.startswith(prefix)
        or not IDENTIFIER_RE.fullmatch(key[len(prefix):])
    ):
        raise ValueError(f"invalid or cross-tenant tile_id: {key!r}")
    if seen_ids is not None and key in seen_ids:
        raise ValueError(f"duplicate tile_id: {key!r}")

    owner_ns = row.get("owner_namespace", owner)
    if owner_ns != owner:
        raise ValueError(f"tile owner_namespace mismatch: {owner_ns!r} != {owner!r}")

    parent = row.get("parent_tile_id")
    if key == prefix + "root":
        if parent not in (None, ROOT_TILE_ID):
            raise ValueError("package root tile must attach to root or None")
        parent = ROOT_TILE_ID
    elif not isinstance(parent, str) or not parent.startswith(prefix):
        raise ValueError(f"invalid containment parent {parent!r} for {key!r}")

    label = row.get("display_name")
    if not isinstance(label, str) or not 0 < len(label.strip()) <= 160:
        raise ValueError(f"invalid display_name on {key!r}")

    kind = row.get("tile_kind")
    if kind not in ("system_cube", "module"):
        raise ValueError(f"unsupported tile_kind {kind!r} on {key!r}")

    visibility = row.get("visibility_scope", "public")
    if visibility not in ALLOWED_VISIBILITIES:
        raise ValueError(f"invalid visibility_scope {visibility!r} on {key!r}")

    metadata = copy.deepcopy(dict(row.get("metadata") or {}))
    if "text" in row and "body" not in metadata and "summary" not in metadata:
        metadata["summary"] = row.get("text")
    body = row.get("text", metadata.get("body", metadata.get("summary", "")))
    if not isinstance(body, str) or len(body) > 64000:
        raise ValueError(f"invalid body text on {key!r}")
    metadata.setdefault("summary", body[:240] if body else "")
    if "body" not in metadata:
        metadata["body"] = body

    raw_surfaces = row.get("surfaces", metadata.get("fixture_surfaces", []))
    if not isinstance(raw_surfaces, list) or any(
        not isinstance(s, str) or s not in ALLOWED_SURFACES for s in raw_surfaces
    ):
        raise ValueError(f"unsupported presentation surfaces on {key!r}")
    metadata["fixture_surfaces"] = list(raw_surfaces)

    dag = row.get("dag_edges") or {}
    if not isinstance(dag, Mapping):
        raise ValueError(f"invalid dag_edges on {key!r}")
    links = row.get("cross_links", dag.get("cross_links", []))
    if not isinstance(links, list) or len(links) > 64 or any(not isinstance(x, str) for x in links):
        raise ValueError(f"invalid cross_links on {key!r}")

    chapters = copy.deepcopy(list(row.get("chapters") or []))
    source_pin = copy.deepcopy(row.get("source_pin"))

    return {
        "tile_id": key,
        "display_name": label.strip(),
        "parent_tile_id": parent,
        "tile_kind": kind,
        "owner_namespace": owner,
        "visibility_scope": visibility,
        "children_tile_ids": [],
        "chapters": chapters,
        "metadata": metadata,
        "source_pin": source_pin,
        "dag_edges": {
            "cross_links": list(links),
            "imports_tiles": list(dag.get("imports_tiles", [])),
            "used_by_foundups": list(dag.get("used_by_foundups", [])),
            "reusable_candidates": list(dag.get("reusable_candidates", [])),
            "oss_candidates": list(dag.get("oss_candidates", [])),
            "collection_refs": list(dag.get("collection_refs", [])),
        },
    }


def normalize_package(package: Any) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """Normalize either (manifest, resources_or_graph) or {'manifest': ..., 'graph': ...}."""
    if isinstance(package, tuple) and len(package) == 2:
        manifest_raw, payload_raw = package
    elif isinstance(package, Mapping) and "manifest" in package:
        manifest_raw = package["manifest"]
        payload_raw = package.get("graph") or package.get("resources")
    else:
        raise ValueError("package must be (manifest, payload) or {'manifest': ..., 'graph': ...}")

    manifest = validate_manifest(manifest_raw)
    owner = manifest["foundup_id"]

    if not isinstance(payload_raw, Mapping) or payload_raw.get("schema_version") != GRAPH_SCHEMA_VERSION:
        raise ValueError(f"incompatible or missing schema_version on package {owner!r}")

    rows: List[Mapping[str, Any]]
    if "tiles" in payload_raw and isinstance(payload_raw["tiles"], Mapping):
        rows = [
            row for tile_id, row in payload_raw["tiles"].items()
            if tile_id != ROOT_TILE_ID
        ]
    elif "resources" in payload_raw and isinstance(payload_raw["resources"], list):
        rows = payload_raw["resources"]
    else:
        raise ValueError(f"package {owner!r} missing tiles or resources")

    if not 0 < len(rows) <= 256:
        raise ValueError(f"invalid resource count for package {owner!r}")

    tiles: Dict[str, Dict[str, Any]] = {}
    seen: set = set()
    for row in rows:
        normalized_tile = validate_tile(row, owner, seen)
        seen.add(normalized_tile["tile_id"])
        tiles[normalized_tile["tile_id"]] = normalized_tile

    expected_root = f"tile:{owner}:root"
    if expected_root not in tiles:
        raise ValueError(f"missing package root tile {expected_root!r}")

    return manifest, tiles
