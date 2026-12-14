"""B1 Git-pinned repository mapper using declared layout adapters (never executes input code)."""

import fnmatch
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .contracts import GRAPH_SCHEMA_VERSION, IDENTIFIER_RE, ROOT_TILE_ID, validate_manifest


HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
SLUG_BAD_RE = re.compile(r"[^a-z0-9_]+")


def _git(repo_root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo_root), *args])


def _slugify(value: str, fallback: str = "item") -> str:
    slug = SLUG_BAD_RE.sub("_", value.lower()).strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"{fallback}_{slug}" if slug else fallback
    return slug[:64]


def _extract_markdown_chapters(text: str) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    headings: List[Tuple[int, str]] = []
    for idx, line in enumerate(lines, start=1):
        match = HEADING_RE.match(line)
        if match:
            headings.append((idx, match.group(1).strip()))
    chapters: List[Dict[str, Any]] = []
    for pos, (start_line, title) in enumerate(headings):
        end_line = headings[pos + 1][0] - 1 if pos + 1 < len(headings) else len(lines)
        section_lines = lines[start_line - 1 : end_line]
        body = "\n".join(section_lines).strip()
        chapters.append({
            "chapter_id": f"ch_{pos + 1}_{_slugify(title, 'sec')[:24]}",
            "index": pos + 1,
            "title": title,
            "start_line": start_line,
            "end_line": end_line,
            "body": body,
            "excerpt": body[:160],
        })
    return chapters


def _inventory_commit(repo_root: Path, revision: str) -> Tuple[str, List[Dict[str, str]]]:
    commit = _git(repo_root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode("ascii").strip()
    entries: List[Dict[str, str]] = []
    for record in _git(repo_root, "ls-tree", "-rz", "--full-tree", commit).split(b"\0"):
        if not record:
            continue
        meta, raw_path = record.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        if kind != "blob":
            continue
        entries.append({"path": os.fsdecode(raw_path), "mode": mode, "type": kind, "object_id": oid})
    entries.sort(key=lambda item: item["path"])
    return commit, entries


def _read_blob(repo_root: Path, object_id: str) -> bytes:
    return _git(repo_root, "cat-file", "blob", object_id)


def _match_rule(path: str, adapter: Mapping[str, Any]) -> Tuple[Optional[Mapping[str, Any]], bool]:
    for pattern in adapter.get("private_globs", ()):
        if fnmatch.fnmatch(path, pattern):
            return {"name": "private_boundary", "visibility": "private", "surfaces": ["document"]}, True
    for rule in adapter.get("rules", ()):
        pattern = rule.get("glob", "")
        if pattern and fnmatch.fnmatch(path, pattern):
            return rule, False
    return None, False


def map_repository(
    repo_root: Path,
    revision: str,
    layout_adapter: Mapping[str, Any],
    manifest_override: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Scan a single committed Git tree via layout_adapter into a private fractal_tile_graph.v1 package."""
    repo_path = Path(repo_root).resolve()
    commit, entries = _inventory_commit(repo_path, revision)
    by_path = {entry["path"]: entry for entry in entries}

    if manifest_override is not None:
        manifest = validate_manifest(manifest_override)
    else:
        manifest_rel = str(layout_adapter.get("manifest_path", "foundup_manifest.json"))
        if manifest_rel not in by_path:
            raise ValueError(f"declared manifest missing at commit {commit}: {manifest_rel}")
        manifest_raw = json.loads(_read_blob(repo_path, by_path[manifest_rel]["object_id"]).decode("utf-8"))
        manifest = validate_manifest(manifest_raw)

    owner = manifest["foundup_id"]
    root_id = f"tile:{owner}:root"
    resource_id_overrides: Mapping[str, str] = layout_adapter.get("resource_ids") or {}
    cross_links_by_path: Mapping[str, List[str]] = layout_adapter.get("cross_links_by_path") or {}
    denied_embed_paths = set(layout_adapter.get("denied_embed_paths") or ())

    tiles: Dict[str, Dict[str, Any]] = {
        root_id: {
            "tile_id": root_id,
            "display_name": manifest["name"],
            "parent_tile_id": ROOT_TILE_ID,
            "tile_kind": "system_cube",
            "owner_namespace": owner,
            "visibility_scope": "public",
            "children_tile_ids": [],
            "chapters": [],
            "metadata": {
                "summary": manifest.get("description") or f"{manifest['name']} package",
                "body": manifest.get("description") or f"{manifest['name']} package",
                "fixture_surfaces": [],
            },
            "source_pin": {"repo": str(repo_path), "commit": commit, "path": None, "object_id": None, "sha256": None},
            "dag_edges": {
                "cross_links": [],
                "imports_tiles": [],
                "used_by_foundups": [],
                "reusable_candidates": [],
                "oss_candidates": [],
                "collection_refs": [],
            },
        }
    }

    ignore_globs = tuple(layout_adapter.get("ignore_globs") or ("foundup_manifest.json", "layout_adapter.json"))
    uncovered_paths: List[str] = []
    mapped_paths: List[str] = []
    private_paths: List[str] = []
    seen_tile_ids = {root_id}

    for entry in entries:
        rel_path = entry["path"]
        if any(fnmatch.fnmatch(rel_path, pat) for pat in ignore_globs):
            continue
        rule, is_private = _match_rule(rel_path, layout_adapter)
        if rule is None:
            uncovered_paths.append(rel_path)
            continue

        group_key = _slugify(str(rule.get("group_key", "private" if is_private else "items")), "grp")
        group_id = f"tile:{owner}:grp_{group_key}"
        if group_id not in tiles:
            tiles[group_id] = {
                "tile_id": group_id,
                "display_name": str(rule.get("group_label", "Private Records" if is_private else group_key.title())),
                "parent_tile_id": root_id,
                "tile_kind": "system_cube",
                "owner_namespace": owner,
                "visibility_scope": "private" if is_private else str(rule.get("group_visibility", rule.get("visibility", "public"))),
                "children_tile_ids": [],
                "chapters": [],
                "metadata": {
                    "summary": str(rule.get("group_label", group_key)),
                    "body": str(rule.get("group_label", group_key)),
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
            seen_tile_ids.add(group_id)

        blob = _read_blob(repo_path, entry["object_id"])
        digest = hashlib.sha256(blob).hexdigest()
        explicit_id = resource_id_overrides.get(rel_path)
        if explicit_id:
            if not IDENTIFIER_RE.fullmatch(explicit_id):
                raise ValueError(f"invalid explicit resource_id {explicit_id!r} for {rel_path}")
            leaf_suffix = explicit_id
        else:
            leaf_suffix = _slugify(rel_path, "src")

        tile_id = f"tile:{owner}:{leaf_suffix}"
        if tile_id in seen_tile_ids:
            raise ValueError(f"duplicate mapped tile_id: {tile_id}")
        seen_tile_ids.add(tile_id)

        visibility = "private" if is_private else str(rule.get("visibility", "public"))
        surfaces = list(rule.get("surfaces") or ["document"])
        is_media = bool(rule.get("media_path"))
        is_denied_embed = rel_path in denied_embed_paths or bool(rule.get("denied_embed"))

        text_body = ""
        chapters: List[Dict[str, Any]] = []
        if not is_media:
            text_body = blob.decode("utf-8", errors="replace")
            if rule.get("extract_chapters"):
                chapters = _extract_markdown_chapters(text_body)

        metadata: Dict[str, Any] = {
            "summary": text_body.splitlines()[0][:160] if text_body else rel_path,
            "body": text_body,
            "fixture_surfaces": surfaces,
            "source_path": rel_path,
        }
        if is_media:
            metadata["media_url"] = f"/media/{owner}/{rel_path}"
            metadata["media_kind"] = "audio" if "audio" in surfaces else "video"
        if is_denied_embed:
            metadata["denied_embed"] = True
            metadata["embed_provider"] = str(rule.get("embed_provider", "restricted_embed"))
            metadata["fallback_note"] = str(rule.get("fallback_note", "External embed blocked by provider minimum size or origin policy."))

        links = list(cross_links_by_path.get(rel_path, rule.get("cross_links", [])))

        tiles[tile_id] = {
            "tile_id": tile_id,
            "display_name": Path(rel_path).name,
            "parent_tile_id": group_id,
            "tile_kind": str(rule.get("tile_kind", "module")),
            "owner_namespace": owner,
            "visibility_scope": visibility,
            "children_tile_ids": [],
            "chapters": chapters,
            "metadata": metadata,
            "source_pin": {
                "repo": str(repo_path),
                "commit": commit,
                "path": rel_path,
                "object_id": entry["object_id"],
                "sha256": digest,
            },
            "dag_edges": {
                "cross_links": links,
                "imports_tiles": [],
                "used_by_foundups": [],
                "reusable_candidates": [],
                "oss_candidates": [],
                "collection_refs": [],
            },
        }
        mapped_paths.append(rel_path)
        if is_private:
            private_paths.append(rel_path)

    for key, row in tiles.items():
        if key == root_id:
            continue
        parent = row["parent_tile_id"]
        tiles[parent]["children_tile_ids"].append(key)

    for row in tiles.values():
        row["children_tile_ids"].sort()

    graph = {
        "schema_version": GRAPH_SCHEMA_VERSION,
        "scope": "private_mapped",
        "root_tile_id": root_id,
        "tiles": tiles,
    }
    return {
        "manifest": manifest,
        "graph": graph,
        "commit": commit,
        "mapped_paths": mapped_paths,
        "private_paths": private_paths,
        "uncovered_paths": uncovered_paths,
        "media_blobs": {
            p: {
                "object_id": by_path[p]["object_id"],
                "url": f"/media/{owner}/{p}",
            }
            for p in mapped_paths
            if (tiles[f"tile:{owner}:{resource_id_overrides.get(p) or _slugify(p, 'src')}"]["metadata"].get("media_url"))
        },
        "repo_root": str(repo_path),
    }


def diff_identity(prev_mapped: Mapping[str, Any], next_mapped: Mapping[str, Any]) -> Dict[str, Any]:
    """Compare two mapped graph snapshots for identity continuity, edits, renames, and deletions."""
    def leaf_index(mapped: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for tid, tile in mapped["graph"]["tiles"].items():
            pin = tile.get("source_pin")
            if pin and pin.get("path"):
                out[tid] = {
                    "tile_id": tid,
                    "path": pin["path"],
                    "object_id": pin["object_id"],
                    "sha256": pin["sha256"],
                }
        return out

    prev_tiles = leaf_index(prev_mapped)
    next_tiles = leaf_index(next_mapped)

    unchanged: List[str] = []
    edited: List[Dict[str, str]] = []
    removed_ids = sorted(set(prev_tiles) - set(next_tiles))
    added_ids = sorted(set(next_tiles) - set(prev_tiles))

    for tid in sorted(set(prev_tiles) & set(next_tiles)):
        if prev_tiles[tid]["sha256"] == next_tiles[tid]["sha256"]:
            unchanged.append(tid)
        else:
            edited.append({
                "tile_id": tid,
                "path": next_tiles[tid]["path"],
                "prev_sha256": prev_tiles[tid]["sha256"],
                "next_sha256": next_tiles[tid]["sha256"],
            })

    removed_by_sha = {prev_tiles[tid]["sha256"]: prev_tiles[tid] for tid in removed_ids}
    renamed: List[Dict[str, Any]] = []
    matched_removed = set()
    matched_added = set()
    for tid in added_ids:
        cur = next_tiles[tid]
        prev_match = removed_by_sha.get(cur["sha256"])
        if prev_match and prev_match["tile_id"] not in matched_removed:
            matched_removed.add(prev_match["tile_id"])
            matched_added.add(tid)
            renamed.append({
                "from_path": prev_match["path"],
                "to_path": cur["path"],
                "prev_tile_id": prev_match["tile_id"],
                "next_tile_id": tid,
                "object_id": cur["object_id"],
                "sha256": cur["sha256"],
                "review_required": True,
            })

    deleted = [prev_tiles[tid] for tid in removed_ids if tid not in matched_removed]
    added = [next_tiles[tid] for tid in added_ids if tid not in matched_added]

    return {
        "prev_commit": prev_mapped["commit"],
        "next_commit": next_mapped["commit"],
        "unchanged": unchanged,
        "edited": edited,
        "renamed": renamed,
        "added": added,
        "deleted": deleted,
        "duplicate_tile_ids": [],
    }
