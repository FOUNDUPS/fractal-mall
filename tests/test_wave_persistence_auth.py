"""W3 tests for SQLiteWaveStore, WaveAccessController, and WaveService.

Uses a minimal contract-compliant WaveEnginePort stub so W3 tests run
independently of W2 model/OT implementation.
"""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.wave.access import WaveAccessController
from engine.wave.contracts import (
    MAX_DRAFT_CHARS,
    MAX_GRANT_SECONDS,
    WAVE_CONTRACT_VERSION,
    WaveAction,
    WaveAuthDenied,
    WaveAuthPort,
    WaveBoundaryViolation,
    WaveEnginePort,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WavePersistencePort,
    WaveRevokedError,
    WaveVersionConflict,
    WaveletDelta,
    WaveletName,
    WaveletSnapshot,
    canonical_json,
    compute_step_hash,
    genesis_hash,
    sha256_hex,
)
from engine.wave.service import WaveService
from engine.wave.store import SQLiteWaveStore


class StubWaveletEngine:
    """Minimal contract-compliant WaveEnginePort stub for W3 testing."""

    def __init__(self, name: WaveletName, deltas: Sequence[Mapping[str, Any]] = ()) -> None:
        self.name = name
        self._version = 0
        self._history_hash = genesis_hash(name.uri)
        self._blips: Dict[str, Dict[str, Any]] = {}
        self._participants: Dict[str, Dict[str, Any]] = {}
        self._gadgets: Dict[str, Dict[str, Any]] = {}
        self._attachments: List[Dict[str, Any]] = []
        self._deltas: List[Dict[str, Any]] = []
        self._snapshots: Dict[int, WaveletSnapshot] = {0: self._make_snapshot()}

        for rec in deltas:
            self._replay_stored_delta(rec)

    def _make_snapshot(self) -> WaveletSnapshot:
        return WaveletSnapshot(
            schema_version=WAVE_CONTRACT_VERSION,
            wavelet_name=self.name,
            version=self._version,
            history_hash=self._history_hash,
            root_thread_id=self.name.thread_id,
            participants=tuple(copy.deepcopy(v) for v in self._participants.values()),
            blips=copy.deepcopy(self._blips),
            threads={self.name.thread_id: {"thread_id": self.name.thread_id, "blips": sorted(self._blips.keys())}},
            attachments=tuple(copy.deepcopy(self._attachments)),
            gadgets=copy.deepcopy(self._gadgets),
        )

    def _apply_ops(self, actor_id: str, actor_kind: str, ops: Sequence[Mapping[str, Any]], version: int) -> None:
        self._participants.setdefault(actor_id, {"participant_id": actor_id, "kind": actor_kind})
        for idx, op in enumerate(ops):
            kind = str(op.get("type") or op.get("kind") or "post_blip").lower()
            if kind in ("edit_blip", "update_blip", "text_op", "edit"):
                blip_id = str(op.get("blip_id") or f"b_{version}_{idx}")
                existing = self._blips.get(blip_id, {"blip_id": blip_id, "author_id": actor_id, "body": ""})
                existing["body"] = str(op.get("body", existing.get("body", "")))
                self._blips[blip_id] = existing
            elif kind in ("set_gadget", "gadget", "update_gadget"):
                gid = str(op.get("gadget_id") or "default_gadget")
                self._gadgets[gid] = dict(op.get("state", {}))
            elif kind in ("add_attachment", "attachment"):
                self._attachments.append({"attachment_id": str(op.get("attachment_id") or f"att_{version}_{idx}")})
            else:
                blip_id = str(op.get("blip_id") or f"b_{version}_{idx}")
                self._blips[blip_id] = {
                    "blip_id": blip_id,
                    "author_id": actor_id,
                    "thread_id": self.name.thread_id,
                    "body": str(op.get("body", "")),
                }

    def _replay_stored_delta(self, rec: Mapping[str, Any]) -> None:
        self._apply_ops(
            str(rec["actor_id"]),
            str(rec.get("actor_kind", "human")),
            rec.get("ops", ()),
            int(rec["server_version"]),
        )
        self._version = int(rec["server_version"])
        self._history_hash = str(rec["entry_hash"])
        stored = copy.deepcopy(dict(rec))
        self._deltas.append(stored)
        self._snapshots[self._version] = self._make_snapshot()

    def apply_delta(self, delta: WaveletDelta, *, server_time_iso: str) -> Dict[str, Any]:
        if delta.base_version > self._version:
            raise WaveVersionConflict("base_version ahead of server version.")
        next_version = self._version + 1
        prev_hash = self._history_hash
        self._apply_ops(delta.actor_id, delta.actor_kind, delta.ops, next_version)
        self._version = next_version

        state_digest = sha256_hex(
            canonical_json({"blips": self._blips, "gadgets": self._gadgets, "attachments": self._attachments})
        )
        entry_hash = compute_step_hash(
            prev_hash,
            self.name.uri,
            next_version,
            delta.actor_id,
            delta.client_op_id,
            delta.base_version,
            [dict(o) for o in delta.ops],
            state_digest,
        )
        self._history_hash = entry_hash
        snap = self._make_snapshot()
        self._snapshots[next_version] = snap
        delta_rec = {
            "wavelet_uri": self.name.uri,
            "server_version": next_version,
            "base_version": delta.base_version,
            "actor_id": delta.actor_id,
            "actor_kind": delta.actor_kind,
            "client_op_id": delta.client_op_id,
            "ops": [dict(o) for o in delta.ops],
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
            "server_time_iso": server_time_iso,
        }
        self._deltas.append(copy.deepcopy(delta_rec))
        return {"delta": delta_rec, "snapshot": snap.to_dict()}

    def snapshot(self) -> WaveletSnapshot:
        return self._snapshots[self._version]

    def replay_to_version(self, target_version: int) -> WaveletSnapshot:
        if target_version not in self._snapshots:
            raise WaveInvalidOperation(f"Unknown target_version {target_version}.")
        return self._snapshots[target_version]

    def catch_up(self, since_version: int) -> List[Dict[str, Any]]:
        return [copy.deepcopy(d) for d in self._deltas if int(d["server_version"]) > since_version]


def _stub_factory(name: WaveletName, deltas: Sequence[Mapping[str, Any]]) -> WaveEnginePort:
    return StubWaveletEngine(name, deltas)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class WavePersistenceAndAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "wave_test.sqlite3"
        self.clock = FakeClock(10_000.0)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_port_protocol_conformance(self) -> None:
        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            room = WaveletName("alpha_tenant", "tile:alpha_tenant:root", "member", "main")
            stub = _stub_factory(room, ())
            self.assertIsInstance(store, WavePersistencePort)
            self.assertIsInstance(auth, WaveAuthPort)
            self.assertIsInstance(stub, WaveEnginePort)

    def test_wal_persistence_across_close_and_reopen(self) -> None:
        room = WaveletName("alpha_tenant", "tile:alpha_tenant:deck", "member", "main")
        store1 = SQLiteWaveStore(self.db_path)
        mode_row = store1._conn.execute("PRAGMA journal_mode").fetchone()
        self.assertEqual(str(mode_row[0]).lower(), "wal")

        auth1 = WaveAccessController(store1, time_provider=self.clock)
        svc1 = WaveService(store1, auth1, engine_factory=_stub_factory)
        svc1.grant_access("alice", room.tenant_id, room.uri, "contributor")

        d1 = WaveletDelta(
            wavelet_name=room,
            base_version=0,
            actor_id="alice",
            actor_kind="human",
            client_op_id="op-1",
            ops=({"type": "post_blip", "blip_id": "b1", "body": "First persisted message"},),
        )
        d2 = WaveletDelta(
            wavelet_name=room,
            base_version=1,
            actor_id="alice",
            actor_kind="human",
            client_op_id="op-2",
            ops=({"type": "post_blip", "blip_id": "b2", "body": "Second persisted message"},),
        )
        r1 = svc1.submit_delta("alice", d1)
        r2 = svc1.submit_delta("alice", d2)
        svc1.save_draft("alice", room, "reply:b1", "Unsent follow-up draft")
        rev_before_close = auth1.policy_revision
        store1.close()

        with SQLiteWaveStore(self.db_path) as store2:
            auth2 = WaveAccessController(store2, time_provider=self.clock)
            svc2 = WaveService(store2, auth2, engine_factory=_stub_factory)

            self.assertEqual(auth2.policy_revision, rev_before_close)
            opened = svc2.open_room("alice", room)
            self.assertEqual(opened["snapshot"]["version"], 2)
            self.assertEqual(opened["snapshot"]["history_hash"], r2["history_hash"])
            self.assertEqual(opened["snapshot"]["blips"]["b1"]["body"], "First persisted message")
            self.assertEqual(opened["snapshot"]["blips"]["b2"]["body"], "Second persisted message")

            replayed_v1 = svc2.playback("alice", room, 1)
            self.assertEqual(replayed_v1["snapshot"]["history_hash"], r1["history_hash"])
            self.assertNotIn("b2", replayed_v1["snapshot"]["blips"])

            caught = svc2.catch_up("alice", room, since_version=1)
            self.assertEqual(len(caught["deltas"]), 1)
            self.assertEqual(caught["deltas"][0]["client_op_id"], "op-2")

            self.assertEqual(svc2.read_draft("alice", room, "reply:b1"), "Unsent follow-up draft")
            self.assertEqual(len(store2.list_wavelets_for_tenant("alpha_tenant")), 1)

    def test_idempotent_replay_and_conflict_detection(self) -> None:
        room = WaveletName("alpha_tenant", "tile:alpha_tenant:notes", "member", "main")
        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)
            svc.grant_access("alice", room.tenant_id, room.uri, "contributor")

            events: List[Dict[str, Any]] = []
            svc.subscribe("alice", room, events.append)

            delta = WaveletDelta(
                wavelet_name=room,
                base_version=0,
                actor_id="alice",
                actor_kind="human",
                client_op_id="idem-1",
                ops=({"type": "post_blip", "blip_id": "b1", "body": "Canonical body"},),
            )
            receipt_first = svc.submit_delta("alice", delta)
            receipt_retry = svc.submit_delta("alice", delta)
            self.assertEqual(receipt_first, receipt_retry)
            self.assertEqual(len(store.load_deltas(room.uri)), 1)
            self.assertEqual(len(events), 1)

            mutated_delta = WaveletDelta(
                wavelet_name=room,
                base_version=0,
                actor_id="alice",
                actor_kind="human",
                client_op_id="idem-1",
                ops=({"type": "post_blip", "blip_id": "b1", "body": "Tampered body"},),
            )
            with self.assertRaises(WaveIdempotencyConflict):
                svc.submit_delta("alice", mutated_delta)
            self.assertEqual(len(store.load_deltas(room.uri)), 1)

            # Direct store version contiguity check
            with self.assertRaises(WaveVersionConflict):
                store.append_delta_record(
                    wavelet_uri=room.uri,
                    actor_id="alice",
                    client_op_id="idem-bad-ver",
                    payload_digest=sha256_hex("bad-ver"),
                    delta_record={"server_version": 5, "base_version": 1, "ops": [{"type": "post_blip"}]},
                    snapshot_record={"version": 5},
                )

    def test_role_matrix_ttl_and_cross_tenant_reference_isolation(self) -> None:
        pub_room = WaveletName("alpha_tenant", "tile:alpha_tenant:public_board", "public", "main")
        mem_room = WaveletName("alpha_tenant", "tile:alpha_tenant:member_board", "member", "main")
        priv_room = WaveletName("alpha_tenant", "tile:alpha_tenant:priv_vault", "private_principal", "main")
        beta_room = WaveletName("beta_tenant", "tile:beta_tenant:shared_spec", "member", "main")

        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)

            # TTL bounds
            with self.assertRaises(WaveInvalidOperation):
                auth.grant(principal_id="visitor", tenant_id="alpha_tenant", wavelet_uri=pub_room.uri, role="public_visitor", ttl_seconds=0)
            with self.assertRaises(WaveInvalidOperation):
                auth.grant(
                    principal_id="visitor",
                    tenant_id="alpha_tenant",
                    wavelet_uri=pub_room.uri,
                    role="public_visitor",
                    ttl_seconds=MAX_GRANT_SECONDS + 1,
                )

            # public_visitor allowed on public read/search/subscribe, blocked on member/private & writes
            svc.grant_access("visitor", pub_room.tenant_id, pub_room.uri, "public_visitor")
            svc.grant_access("visitor", mem_room.tenant_id, mem_room.uri, "public_visitor")
            svc.grant_access("visitor", priv_room.tenant_id, priv_room.uri, "public_visitor")

            self.assertTrue(svc.open_room("visitor", pub_room)["authorized"])
            with self.assertRaises(WaveAuthDenied):
                svc.open_room("visitor", mem_room)
            with self.assertRaises(WaveAuthDenied):
                svc.open_room("visitor", priv_room)
            with self.assertRaises(WaveAuthDenied):
                svc.save_draft("visitor", pub_room, "a1", "cannot draft")
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "visitor",
                    WaveletDelta(pub_room, 0, "visitor", "human", "v-op-1", ({"type": "post_blip", "body": "hi"},)),
                )

            # stakeholder: read-only by default, POST_BLIP/EDIT_BLIP only if can_reply_inline=True
            svc.grant_access("stake_ro", mem_room.tenant_id, mem_room.uri, "stakeholder", can_reply_inline=False)
            svc.grant_access("stake_rw", mem_room.tenant_id, mem_room.uri, "stakeholder", can_reply_inline=True)
            self.assertTrue(svc.open_room("stake_ro", mem_room)["authorized"])
            svc.save_draft("stake_ro", mem_room, "draft1", "stakeholder private draft")
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "stake_ro",
                    WaveletDelta(mem_room, 0, "stake_ro", "human", "s-ro-1", ({"type": "post_blip", "body": "blocked"},)),
                )
            with self.assertRaises(WaveAuthDenied):
                svc.export_room("stake_ro", mem_room)

            r_srw = svc.submit_delta(
                "stake_rw",
                WaveletDelta(mem_room, 0, "stake_rw", "human", "s-rw-1", ({"type": "post_blip", "blip_id": "b_srw", "body": "inline ok"},)),
            )
            self.assertEqual(r_srw["server_version"], 1)

            # contributor: can post, edit own blip, export; blocked on other's blip, gadget, MANAGE_MEMBERSHIP
            svc.grant_access("contrib", mem_room.tenant_id, mem_room.uri, "contributor")
            svc.submit_delta(
                "contrib",
                WaveletDelta(mem_room, 1, "contrib", "human", "c-1", ({"type": "post_blip", "blip_id": "b_c", "body": "contrib post"},)),
            )
            svc.submit_delta(
                "contrib",
                WaveletDelta(mem_room, 2, "contrib", "human", "c-2", ({"type": "edit_blip", "blip_id": "b_c", "body": "contrib edited"},)),
            )
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "contrib",
                    WaveletDelta(mem_room, 3, "contrib", "human", "c-3", ({"type": "edit_blip", "blip_id": "b_srw", "body": "steal edit"},)),
                )
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "contrib",
                    WaveletDelta(mem_room, 3, "contrib", "human", "c-4", ({"type": "set_gadget", "gadget_id": "g1", "state": {"k": 1}},)),
                )
            with self.assertRaises(WaveAuthDenied):
                svc.grant_access("other", mem_room.tenant_id, mem_room.uri, "stakeholder", granter_id="contrib")
            self.assertTrue(svc.export_room("contrib", mem_room)["authorized"])

            # owner can MANAGE_MEMBERSHIP
            svc.grant_access("room_owner", mem_room.tenant_id, mem_room.uri, "owner")
            delegated = svc.grant_access(
                "agent_helper",
                mem_room.tenant_id,
                mem_room.uri,
                "curator",
                delegated_by="room_owner",
                granter_id="room_owner",
            )
            self.assertEqual(delegated["role"], "curator")

            # Cross-tenant resource_owner_tenant requires grants in BOTH tenants or explicit cross-reference
            with self.assertRaises(WaveAuthDenied):
                svc.open_room("contrib", mem_room, resource_owner_tenant="beta_tenant")
            svc.grant_access("contrib", beta_room.tenant_id, beta_room.uri, "stakeholder")
            xref_view = svc.open_room("contrib", mem_room, resource_owner_tenant="beta_tenant")
            self.assertTrue(xref_view["reference_only"])
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "contrib",
                    WaveletDelta(mem_room, 3, "contrib", "human", "c-xref", ({"type": "post_blip", "body": "no cross write"},)),
                    resource_owner_tenant="beta_tenant",
                )

            # Expiry enforcement
            svc.grant_access("temp_member", mem_room.tenant_id, mem_room.uri, "contributor", ttl_seconds=60)
            self.assertTrue(svc.open_room("temp_member", mem_room)["authorized"])
            self.clock.advance(60.0)
            with self.assertRaises(WaveAuthDenied):
                svc.open_room("temp_member", mem_room)

    def test_immediate_revocation_draft_wipe_and_subscription_eviction(self) -> None:
        room = WaveletName("alpha_tenant", "tile:alpha_tenant:war_room", "steward", "main")
        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)

            svc.grant_access("alice", room.tenant_id, room.uri, "contributor")
            svc.grant_access("bob", room.tenant_id, room.uri, "owner")

            svc.submit_delta(
                "bob",
                WaveletDelta(room, 0, "bob", "human", "bob-1", ({"type": "post_blip", "blip_id": "b1", "body": "sensitive steward finding"},)),
            )
            svc.save_draft("alice", room, "reply:b1", "alice unsent draft secret")
            self.assertEqual(svc.read_draft("alice", room, "reply:b1"), "alice unsent draft secret")

            alice_events: List[Dict[str, Any]] = []
            bob_events: List[Dict[str, Any]] = []
            svc.subscribe("alice", room, alice_events.append)
            svc.subscribe("bob", room, bob_events.append)

            rev_before = auth.policy_revision
            rev_result = svc.revoke_access("alice", room.tenant_id, room.uri, granter_id="bob")
            self.assertGreater(auth.policy_revision, rev_before)
            self.assertEqual(rev_result["revoked_count"], 1)

            # Synchronous opaque revocation callback fired BEFORE revoke_access returned
            self.assertEqual(alice_events, [{"event": "revoked", "wavelet_uri": room.uri}])
            # Drafts wiped synchronously on revocation
            self.assertEqual(store.read_draft(principal_id="alice", wavelet_uri=room.uri, anchor_key="reply:b1"), "")

            # Subsequent operations for alice fail closed with WaveRevokedError
            with self.assertRaises(WaveRevokedError):
                svc.open_room("alice", room)
            with self.assertRaises(WaveRevokedError):
                svc.playback("alice", room, 1)
            with self.assertRaises(WaveRevokedError):
                svc.catch_up("alice", room, 0)
            with self.assertRaises(WaveRevokedError):
                svc.export_room("alice", room)
            with self.assertRaises(WaveRevokedError):
                svc.read_draft("alice", room, "reply:b1")
            with self.assertRaises(WaveRevokedError):
                svc.save_draft("alice", room, "reply:b1", "retry")
            with self.assertRaises(WaveRevokedError):
                svc.subscribe("alice", room, alice_events.append)
            with self.assertRaises(WaveRevokedError):
                svc.submit_delta(
                    "alice",
                    WaveletDelta(room, 1, "alice", "human", "alice-1", ({"type": "post_blip", "body": "after revoke"},)),
                )

            # Scoped search discloses zero hits for revoked principal
            search_res = svc.scoped_search("alice", "sensitive", [room])
            self.assertEqual(search_res["total"], 0)
            self.assertEqual(search_res["hits"], [])

            # Subsequent bob delta reaches bob only; alice is already evicted
            svc.submit_delta(
                "bob",
                WaveletDelta(room, 1, "bob", "human", "bob-2", ({"type": "post_blip", "blip_id": "b2", "body": "post-revoke update"},)),
            )
            self.assertEqual(len(alice_events), 1)
            self.assertEqual(len(bob_events), 1)
            self.assertEqual(bob_events[0]["event"], "delta")

    def test_scoped_search_zero_cross_room_disclosure(self) -> None:
        r_alpha_ok = WaveletName("alpha_tenant", "tile:alpha_tenant:open_notes", "member", "main")
        r_alpha_priv = WaveletName("alpha_tenant", "tile:alpha_tenant:vault", "private_principal", "main")
        r_beta_priv = WaveletName("beta_tenant", "tile:beta_tenant:secret_lab", "steward", "main")

        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)

            svc.grant_access("alice", r_alpha_ok.tenant_id, r_alpha_ok.uri, "contributor")
            svc.grant_access("owner_a", r_alpha_priv.tenant_id, r_alpha_priv.uri, "owner")
            svc.grant_access("owner_b", r_beta_priv.tenant_id, r_beta_priv.uri, "owner")

            svc.submit_delta(
                "alice",
                WaveletDelta(r_alpha_ok, 0, "alice", "human", "a-1", ({"type": "post_blip", "blip_id": "b1", "body": "marker_token in authorized room"},)),
            )
            svc.submit_delta(
                "owner_a",
                WaveletDelta(r_alpha_priv, 0, "owner_a", "human", "oa-1", ({"type": "post_blip", "blip_id": "b2", "body": "marker_token in alpha private vault"},)),
            )
            svc.submit_delta(
                "owner_b",
                WaveletDelta(r_beta_priv, 0, "owner_b", "human", "ob-1", ({"type": "post_blip", "blip_id": "b3", "body": "marker_token in beta steward room"},)),
            )

            res_alice = svc.scoped_search("alice", "marker_token", [r_alpha_ok, r_alpha_priv, r_beta_priv])
            self.assertEqual(res_alice["total"], 1)
            self.assertEqual(res_alice["hits"][0]["wavelet_uri"], r_alpha_ok.uri)

            res_anon = svc.scoped_search(None, "marker_token", [r_alpha_ok, r_alpha_priv, r_beta_priv])
            self.assertEqual(res_anon["total"], 0)
            self.assertEqual(res_anon["hits"], [])

    def test_storage_boundary_and_draft_bounds(self) -> None:
        bad_db = Path(self.tmp_dir.name) / "public_drop_sink.sqlite3"
        with self.assertRaises(WaveBoundaryViolation):
            SQLiteWaveStore(bad_db, denied_prefixes=("public_drop_",))

        room = WaveletName("alpha_tenant", "tile:alpha_tenant:export_test", "member", "main")
        with SQLiteWaveStore(self.db_path, denied_prefixes=("public_drop_",)) as store:
            with self.assertRaises(WaveBoundaryViolation):
                store.validate_sink("public_drop_table")
            with self.assertRaises(WaveBoundaryViolation):
                store.register_external_sink("public_drop_mirror")

            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)
            svc.grant_access("alice", room.tenant_id, room.uri, "contributor")

            with self.assertRaises(WaveBoundaryViolation):
                svc.export_room("alice", room, sink_target="public_drop_export")

            ok_export = svc.export_room("alice", room, sink_target="archive_sink_clean")
            self.assertTrue(ok_export["authorized"])

            with self.assertRaises(WaveInvalidOperation):
                svc.save_draft("alice", room, "reply:root", "x" * (MAX_DRAFT_CHARS + 1))

    def test_cross_tenant_grant_remains_reference_only_when_owner_omitted(self) -> None:
        alpha_room = WaveletName("alpha_tenant", "tile:alpha_tenant:xref_tile", "member", "main")
        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)

            svc.grant_access(
                "xref_actor",
                alpha_room.tenant_id,
                alpha_room.uri,
                "contributor",
                resource_owner_tenant="beta_tenant",
            )

            opened = svc.open_room("xref_actor", alpha_room)
            self.assertTrue(opened["authorized"])
            self.assertTrue(opened["reference_only"])

            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "xref_actor",
                    WaveletDelta(
                        alpha_room,
                        0,
                        "xref_actor",
                        "human",
                        "xref-write-1",
                        ({"type": "post_blip", "blip_id": "b1", "body": "bypass attempt"},),
                    ),
                )
            with self.assertRaises(WaveAuthDenied):
                svc.save_draft("xref_actor", alpha_room, "reply:root", "cross-tenant draft blocked")
            with self.assertRaises(WaveAuthDenied):
                svc.export_room("xref_actor", alpha_room)
            with self.assertRaises(WaveAuthDenied):
                svc.open_room("xref_actor", alpha_room, resource_owner_tenant="gamma_tenant")

    def test_unauthorized_submit_delta_does_not_create_wavelet_row(self) -> None:
        ghost_room = WaveletName("ghost_tenant", "tile:ghost_tenant:uncreated", "member", "main")
        pub_ghost = WaveletName("ghost_tenant", "tile:ghost_tenant:pub_uncreated", "public", "main")
        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)

            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "intruder",
                    WaveletDelta(
                        ghost_room,
                        0,
                        "intruder",
                        "human",
                        "ghost-op-1",
                        ({"type": "post_blip", "blip_id": "b1", "body": "should not materialize"},),
                    ),
                )

            svc.grant_access("pub_reader", pub_ghost.tenant_id, pub_ghost.uri, "public_visitor")
            with self.assertRaises(WaveAuthDenied):
                svc.submit_delta(
                    "pub_reader",
                    WaveletDelta(
                        pub_ghost,
                        0,
                        "pub_reader",
                        "human",
                        "ghost-op-2",
                        ({"type": "edit_blip", "blip_id": "b1", "body": "edit should not materialize"},),
                    ),
                )

            self.assertIsNone(store.get_head_version(ghost_room.uri))
            self.assertIsNone(store.get_head_version(pub_ghost.uri))
            self.assertEqual(store.list_wavelets_for_tenant("ghost_tenant"), [])

    def test_unified_wave_room_store_shares_sqlite_backing_and_revocation(self) -> None:
        from engine.context import AccessControl, WaveRoomStore
        from engine.registry import EngineRegistry

        reg = EngineRegistry()
        acc = AccessControl()
        acc.grant("alice", "mall", "tile:mall:root")
        acc.grant("alice", "alpha_tenant", "tile:alpha_tenant:secret_doc")

        with SQLiteWaveStore(self.db_path) as store:
            auth = WaveAccessController(store, time_provider=self.clock)
            svc = WaveService(store, auth, engine_factory=_stub_factory)
            compat_store = WaveRoomStore(store=store)

            room = WaveletName("alpha_tenant", "tile:alpha_tenant:secret_doc", "steward", "main")
            svc.grant_access("alice", room.tenant_id, room.uri, "contributor")

            saved = compat_store.save_draft(
                "alice",
                "alpha_tenant",
                "tile:alpha_tenant:secret_doc",
                "stewards",
                "Shared compatibility draft body",
            )
            self.assertTrue(saved["saved"])
            self.assertFalse(saved["sent"])
            self.assertEqual(saved["room"]["wavelet_uri"], room.uri)

            # Readable through canonical WaveService on normalized "steward" audience
            self.assertEqual(
                svc.read_draft("alice", room, "root"),
                "Shared compatibility draft body",
            )
            # Cross-tenant owner mismatch fails closed on WaveRoomStore.read_draft
            denied_mismatch = compat_store.read_draft(
                reg,
                acc,
                "alice",
                "mall",
                "tile:alpha_tenant:secret_doc",
                "stewards",
            )
            self.assertFalse(denied_mismatch["authorized"])
            self.assertEqual(denied_mismatch["draft"], "")

            # Revoking through WaveService immediately wipes the draft saved via WaveRoomStore
            svc.revoke_access("alice", tenant_id=room.tenant_id, wavelet_uri=room.uri)
            with self.assertRaises(WaveRevokedError):
                svc.read_draft("alice", room, "root")
            self.assertEqual(
                store.read_draft(principal_id="alice", wavelet_uri=room.uri, anchor_key="root"),
                "",
            )


if __name__ == "__main__":
    unittest.main()
