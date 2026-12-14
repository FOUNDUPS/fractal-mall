"""B0-B7 standalone Fractal Mall Engine unit, security, and G1 portability tests."""

import copy
import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.context import AccessControl, WaveRoomStore, build_reddog_context
from engine.mapper import diff_identity, map_repository
from engine.registry import EngineRegistry
from fixtures.unfamiliar_foundup.build_unfamiliar_repo import (
    apply_b1_mutation_sequence,
    build_unfamiliar_repo,
)


def load_baseline_packages():
    base = ROOT / "fixtures/baseline_packages"
    out = []
    for pkg_dir in sorted(base.iterdir()):
        if not pkg_dir.is_dir():
            continue
        manifest = json.loads((pkg_dir / "foundup_manifest.json").read_text(encoding="utf-8"))
        resources = json.loads((pkg_dir / "resources.json").read_text(encoding="utf-8"))
        out.append((manifest, resources))
    return out


def engine_file_hashes():
    engine_dir = ROOT / "engine"
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(engine_dir.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


class EngineContractTests(unittest.TestCase):
    def test_empty_engine_boot_and_purity(self):
        registry = EngineRegistry()
        self.assertTrue(registry.is_booted)
        self.assertEqual(registry.revision, 0)
        pub = registry.project_public()
        self.assertEqual(pub["tiles"][pub["root_tile_id"]]["children_tile_ids"], [])
        self.assertEqual(pub["catalog"], [])
        self.assertEqual(registry.resolve_route("/f/missing/")["kind"], "not_found")
        self.assertEqual(
            registry.reconcile_ids(),
            {
                "approved_ids": [],
                "emitted_ids": [],
                "visible_ids": [],
                "missing": [],
                "extra": [],
                "duplicates": [],
            },
        )

        # Standalone engine files must remain 100% zero-tenant and free of fixture identifiers.
        word_guard = re.compile(r"\buser\b", re.I)
        forbidden = ("observatory", "workshop", "botanical_atlas", "SECRET_CANARY")
        for rel in engine_file_hashes():
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertFalse(word_guard.search(text), f"forbidden word guard hit in {rel}")
            for marker in forbidden:
                self.assertNotIn(marker, text, f"hardcoded tenant token {marker!r} in {rel}")

    def test_b2_atomic_admission_and_rollback(self):
        packages = load_baseline_packages()
        registry = EngineRegistry()
        registry.stage_and_commit(packages)
        good_snapshot = registry.snapshot()
        good_rev = registry.revision
        self.assertEqual(
            registry.reconcile_ids(),
            {
                "approved_ids": ["observatory", "workshop"],
                "emitted_ids": ["observatory", "workshop"],
                "visible_ids": ["observatory", "workshop"],
                "missing": [],
                "extra": [],
                "duplicates": [],
            },
        )

        # Removal rejected when workshop cross-links into observatory.
        with self.assertRaises(ValueError):
            registry.remove_package("observatory")
        self.assertEqual(registry.snapshot(), good_snapshot)

        mutants = (
            "duplicate",
            "reserved_mall",
            "schema",
            "route_mismatch",
            "host_collision",
            "ownership",
            "cycle",
            "dangling",
            "public_to_private_link",
        )
        for mutant in mutants:
            bad = copy.deepcopy(packages)
            if mutant == "duplicate":
                bad.append(copy.deepcopy(bad[0]))
            elif mutant == "reserved_mall":
                bad[0][0]["foundup_id"] = "mall"
            elif mutant == "schema":
                bad[1][1]["schema_version"] = "bad.v0"
            elif mutant == "route_mismatch":
                bad[0][0]["route"] = "/f/other/"
            elif mutant == "host_collision":
                bad[1][0]["allowed_hosts"] = list(bad[0][0]["allowed_hosts"])
            elif mutant == "ownership":
                bad[1][1]["resources"][1]["tile_id"] = "tile:observatory:rogue"
            elif mutant == "cycle":
                bad[0][1]["resources"][1]["parent_tile_id"] = "tile:observatory:module"
            elif mutant == "dangling":
                bad[1][1]["resources"][1]["cross_links"] = ["tile:observatory:nonexistent"]
            elif mutant == "public_to_private_link":
                bad[1][1]["resources"][2]["cross_links"] = ["tile:workshop:private_key_note"]
            with self.subTest(mutant=mutant):
                with self.assertRaises(ValueError):
                    registry.stage_and_commit(bad, expected_revision=good_rev)
                self.assertEqual(registry.snapshot(), good_snapshot)
                self.assertEqual(registry.revision, good_rev)

        # Stale revision fails atomically.
        with self.assertRaises(ValueError):
            registry.stage_and_commit(packages[:1], expected_revision=good_rev - 1)
        self.assertEqual(registry.snapshot(), good_snapshot)

        # Safe removal once cross-link owner is removed first.
        registry.remove_package("workshop")
        self.assertEqual(len(registry.project_public()["catalog"]), 1)

    def test_b1_mapper_rescan_edit_rename_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            built = build_unfamiliar_repo(Path(tmp) / "unfamiliar")
            repo = built["repo_root"]
            adapter = built["adapter"]
            commit1 = built["initial_commit"]

            mapped1 = map_repository(repo, commit1, adapter)
            mapped1_repeat = map_repository(repo, commit1, adapter)
            self.assertEqual(mapped1, mapped1_repeat)
            self.assertEqual(mapped1["uncovered_paths"], [])
            self.assertEqual(mapped1["private_paths"], ["internal_private/unpublished_coordinates.md"])

            guide = mapped1["graph"]["tiles"]["tile:botanical_atlas:field_guide"]
            self.assertEqual(len(guide["chapters"]), 3)
            self.assertEqual([c["title"] for c in guide["chapters"]], ["Canopy Layers", "Root Symbiosis", "Alpine Spores"])
            self.assertEqual(guide["source_pin"]["commit"], commit1)

            mutated = apply_b1_mutation_sequence(repo)
            commit2 = mutated["mutated_commit"]
            # Also add a new rule for summary.md dynamically? Keep adapter unchanged to test uncovered accounting first:
            mapped2_uncovered = map_repository(repo, commit2, adapter)
            self.assertEqual(mapped2_uncovered["uncovered_paths"], [])
            # Rename overview.md -> summary.md matches rule field_notes/*.md!
            diff = diff_identity(mapped1, mapped2_uncovered)
            self.assertEqual(diff["duplicate_tile_ids"], [])
            self.assertEqual([e["tile_id"] for e in diff["edited"]], ["tile:botanical_atlas:fern_specimen"])
            self.assertEqual(len(diff["renamed"]), 1)
            self.assertEqual(diff["renamed"][0]["from_path"], "field_notes/overview.md")
            self.assertEqual(diff["renamed"][0]["to_path"], "field_notes/summary.md")
            self.assertTrue(diff["renamed"][0]["review_required"])
            self.assertEqual([d["tile_id"] for d in diff["deleted"]], ["tile:botanical_atlas:denied_clip"])
            # Uncommitted scratch file must never appear in graph or uncovered list.
            serialized = json.dumps(mapped2_uncovered)
            self.assertNotIn("UNCOMMITTED_SHOULD_NEVER_APPEAR", serialized)

    def test_b6_and_b7_unfamiliar_portability_access_and_revocation(self):
        pre_hashes = engine_file_hashes()
        packages = load_baseline_packages()
        registry = EngineRegistry()
        registry.stage_and_commit(packages)
        two_pkg_snapshot = registry.snapshot()

        with tempfile.TemporaryDirectory() as tmp:
            built = build_unfamiliar_repo(Path(tmp) / "botanical_atlas")
            mapped = map_repository(built["repo_root"], built["initial_commit"], built["adapter"])
            registry.add_package({"manifest": mapped["manifest"], "graph": mapped["graph"]})

            reconciled = registry.reconcile_ids()
            self.assertEqual(reconciled["missing"], [])
            self.assertEqual(reconciled["extra"], [])
            self.assertEqual(reconciled["duplicates"], [])
            self.assertEqual(reconciled["visible_ids"], ["botanical_atlas", "observatory", "workshop"])
            self.assertEqual(registry.resolve_route("/f/botanical_atlas/")["kind"], "foundup")

            # Verify public projection leaks zero private strings, counts, or tokens.
            public_json = json.dumps(registry.project_public())
            self.assertNotIn("SECRET_CANARY_DO_NOT_LEAK_9481", public_json)
            self.assertNotIn("WORKSHOP_INTERNAL_ONLY_TOKEN_7712", public_json)
            self.assertNotIn("unpublished_coordinates", public_json)

            # B6: Grant & revoke + room-partitioned WAVE + Red Dog scoped context.
            access = AccessControl()
            wave = WaveRoomStore()
            principal = "alice"
            secret_tid = "tile:botanical_atlas:secret_coords"
            workshop_priv = "tile:workshop:private_key_note"

            self.assertFalse(access.can_read_tile(registry, None, secret_tid))
            self.assertEqual(access.search(registry, None, "SECRET_CANARY")["total"], 0)
            self.assertEqual(access.search(registry, None, "WORKSHOP_INTERNAL")["total"], 0)

            access.grant(principal, "botanical_atlas", secret_tid)
            self.assertTrue(access.can_read_tile(registry, principal, secret_tid))
            self.assertEqual(access.search(registry, principal, "SECRET_CANARY")["total"], 1)
            self.assertFalse(access.can_read_tile(registry, principal, workshop_priv))

            wave.save_draft(principal, "botanical_atlas", secret_tid, "stewards", "Draft observation 1")
            self.assertEqual(
                wave.read_draft(registry, access, principal, "botanical_atlas", secret_tid, "stewards")["draft"],
                "Draft observation 1",
            )
            # Separate room/audience has zero cross-leakage.
            self.assertEqual(
                wave.read_draft(registry, access, principal, "botanical_atlas", secret_tid, "public")["draft"],
                "",
            )
            ctx_ok = build_reddog_context(principal, registry, access, secret_tid, "tile:botanical_atlas:field_guide")
            self.assertTrue(ctx_ok["authorized"])
            self.assertEqual(ctx_ok["caller_tile_id"], "tile:botanical_atlas:field_guide")

            # Revoke and recheck read, search, WAVE draft, and Red Dog context.
            access.revoke(principal, "botanical_atlas", secret_tid)
            self.assertFalse(access.can_read_tile(registry, principal, secret_tid))
            self.assertFalse(access.get_tile(registry, principal, secret_tid)["authorized"])
            self.assertEqual(access.search(registry, principal, "SECRET_CANARY")["total"], 0)
            self.assertFalse(wave.read_draft(registry, access, principal, "botanical_atlas", secret_tid, "stewards")["authorized"])
            ctx_revoked = build_reddog_context(principal, registry, access, secret_tid, "tile:botanical_atlas:field_guide")
            self.assertFalse(ctx_revoked["authorized"])
            self.assertNotIn("SECRET_CANARY", json.dumps(ctx_revoked))

            # Clean removal of unfamiliar FoundUp restores exact 2-package graph.
            registry.remove_package("botanical_atlas")
            self.assertEqual(registry.snapshot()["catalog"], two_pkg_snapshot["catalog"])
            self.assertEqual(set(registry.snapshot()["tiles"]), set(two_pkg_snapshot["tiles"]))

            # G1 portability gate: zero engine files changed during unfamiliar attachment/removal.
            self.assertEqual(pre_hashes, engine_file_hashes())


if __name__ == "__main__":
    unittest.main()
