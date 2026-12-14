"""Unit, property/fuzz TP1, inline anchor, and hash-chain tests for engine.wave.{ot,model}."""

from __future__ import annotations

import copy
import hashlib
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.wave.contracts import (
    MAX_ATTACHMENT_BYTES,
    MAX_OT_LAG,
    TextOpComponent,
    WaveEnginePort,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WaveVersionConflict,
    WaveletDelta,
    WaveletName,
    genesis_hash,
    normalize_nfc_text,
)
from engine.wave.model import WaveletEngine
from engine.wave.ot import (
    TextOp,
    apply_text_op,
    compose_text_ops,
    invert_text_op,
    normalize_components,
    parse_text_op,
    serialize_text_op,
    text_op_base_length,
    text_op_target_length,
    transform_span,
    transform_text_ops,
)

UNICODE_ALPHABET = [
    "a",
    "b",
    "c",
    "x",
    " ",
    "\n",
    "\t",
    "é",
    "ñ",
    "Ω",
    "水",
    "🌊",
]


def _make_random_doc(rng: random.Random, min_len: int = 0, max_len: int = 40) -> str:
    length = rng.randint(min_len, max_len)
    raw = "".join(rng.choice(UNICODE_ALPHABET) for _ in range(length))
    return normalize_nfc_text(raw, max_len=200, allow_newlines=True, allow_empty=True)


def _make_random_op(rng: random.Random, doc_len: int) -> list[TextOpComponent]:
    comps: list[TextOpComponent] = []
    pos = 0
    while pos < doc_len:
        action = rng.choices(["retain", "delete", "insert"], weights=[4, 2, 3], k=1)[0]
        if action == "insert":
            ins_len = rng.randint(1, 5)
            ins_text = normalize_nfc_text(
                "".join(rng.choice(UNICODE_ALPHABET) for _ in range(ins_len)),
                max_len=100,
                allow_newlines=True,
            )
            comps.append(TextOpComponent("insert", ins_text))
        elif action == "retain":
            step = rng.randint(1, doc_len - pos)
            comps.append(TextOpComponent("retain", step))
            pos += step
        else:
            step = rng.randint(1, doc_len - pos)
            comps.append(TextOpComponent("delete", step))
            pos += step
    if rng.random() < 0.35:
        ins_text = normalize_nfc_text(
            "".join(rng.choice(UNICODE_ALPHABET) for _ in range(rng.randint(1, 4))),
            max_len=100,
            allow_newlines=True,
        )
        comps.append(TextOpComponent("insert", ins_text))
    return normalize_components(comps)


class WaveOTTests(unittest.TestCase):
    def test_normalization_serialization_and_validation(self) -> None:
        raw = [
            ["retain", 2],
            ["retain", 3],
            ["delete", 1],
            ["insert", "e\u0301"],
            ["insert", "a"],
            ["delete", 2],
        ]
        parsed = parse_text_op(raw)
        self.assertEqual(
            parsed,
            [
                TextOpComponent("retain", 5),
                TextOpComponent("insert", "éa"),
                TextOpComponent("delete", 3),
            ],
        )
        self.assertEqual(serialize_text_op(parsed), [["retain", 5], ["insert", "éa"], ["delete", 3]])
        self.assertEqual(text_op_base_length(parsed), 8)
        self.assertEqual(text_op_target_length(parsed), 7)

        op_obj = TextOp(raw)
        self.assertEqual(op_obj.base_length, 8)
        self.assertEqual(op_obj.target_length, 7)
        self.assertEqual(op_obj.apply("hello123"), "helloéa")

        with self.assertRaises(WaveInvalidOperation):
            parse_text_op([["retain", 0]])
        with self.assertRaises(WaveInvalidOperation):
            parse_text_op([["retain", True]])
        with self.assertRaises(WaveInvalidOperation):
            parse_text_op([["insert", "bad\x00char"]])
        with self.assertRaises(WaveInvalidOperation):
            parse_text_op([["insert", "\ud800"]])
        with self.assertRaises(WaveInvalidOperation):
            apply_text_op("short", parsed)

    def test_tp1_fuzz_convergence_compose_and_invert_200_trials(self) -> None:
        rng = random.Random(20261215)
        trials = 200
        for idx in range(trials):
            doc = _make_random_doc(rng, min_len=0, max_len=36)
            op_a = _make_random_op(rng, len(doc))
            op_b = _make_random_op(rng, len(doc))

            tie_a = (f"actor_{rng.randint(1, 5)}", f"op_{idx}_a")
            tie_b = (f"actor_{rng.randint(1, 5)}", f"op_{idx}_b")
            if tie_a == tie_b:
                tie_b = (tie_b[0], f"{tie_b[1]}_alt")

            a_prime, b_prime = transform_text_ops(op_a, op_b, tie_a, tie_b)
            # Symmetric call should yield exact swapped projections.
            b_prime_sym, a_prime_sym = transform_text_ops(op_b, op_a, tie_b, tie_a)
            self.assertEqual(a_prime, a_prime_sym)
            self.assertEqual(b_prime, b_prime_sym)

            doc_a = apply_text_op(doc, op_a)
            doc_b = apply_text_op(doc, op_b)
            converged_ab = apply_text_op(doc_a, b_prime)
            converged_ba = apply_text_op(doc_b, a_prime)
            self.assertEqual(converged_ab, converged_ba, f"TP1 failed at trial {idx}")

            # Composition equivalence on both diamond paths.
            composed_ab = compose_text_ops(op_a, b_prime)
            composed_ba = compose_text_ops(op_b, a_prime)
            self.assertEqual(composed_ab, composed_ba)
            self.assertEqual(apply_text_op(doc, composed_ab), converged_ab)

            # Inversion round-trip.
            inv_a = invert_text_op(doc, op_a)
            self.assertEqual(apply_text_op(doc_a, inv_a), doc)
            inv_b = invert_text_op(doc, op_b)
            self.assertEqual(apply_text_op(doc_b, inv_b), doc)

    def test_tp1_specific_concurrent_insert_delete_combinations(self) -> None:
        # Same-offset concurrent inserts follow deterministic tie-breaker.
        doc = "base"
        op_a = parse_text_op([["retain", 2], ["insert", "AA"], ["retain", 2]])
        op_b = parse_text_op([["retain", 2], ["insert", "BB"], ["retain", 2]])
        a1, b1 = transform_text_ops(op_a, op_b, ("alice", "1"), ("bob", "1"))
        self.assertEqual(apply_text_op(apply_text_op(doc, op_a), b1), "baAABBse")
        self.assertEqual(apply_text_op(apply_text_op(doc, op_b), a1), "baAABBse")

        # Reverse tie-break flips order cleanly.
        a2, b2 = transform_text_ops(op_a, op_b, ("zed", "1"), ("bob", "1"))
        self.assertEqual(apply_text_op(apply_text_op(doc, op_a), b2), "baBBAAse")
        self.assertEqual(apply_text_op(apply_text_op(doc, op_b), a2), "baBBAAse")

        # Overlapping delete vs delete + insert at same offset.
        doc2 = "abcdef"
        op_del = parse_text_op([["retain", 1], ["delete", 4], ["retain", 1]])
        op_ins_del = parse_text_op([["retain", 2], ["insert", "XYZ"], ["delete", 2], ["retain", 2]])
        p_del, p_ins_del = transform_text_ops(op_del, op_ins_del, ("a", "1"), ("b", "1"))
        self.assertEqual(
            apply_text_op(apply_text_op(doc2, op_del), p_ins_del),
            apply_text_op(apply_text_op(doc2, op_ins_del), p_del),
        )
        self.assertEqual(apply_text_op(apply_text_op(doc2, op_del), p_ins_del), "aXYZf")

    def test_transform_span_shift_expand_trim_and_collapse(self) -> None:
        # Doc: "hello world!" -> anchor on "world" [6, 11]
        # 1. Upstream insert at offset 0 ("say "): shifts right by 4 -> [10, 15]
        op_ins_before = parse_text_op([["insert", "say "], ["retain", 12]])
        self.assertEqual(transform_span(6, 11, op_ins_before), (10, 15, False))

        # 2. Insert right at start edge (6): shifts right, does not swallow prefix into anchor
        op_ins_at_start = parse_text_op([["retain", 6], ["insert", "big "], ["retain", 6]])
        self.assertEqual(transform_span(6, 11, op_ins_at_start), (10, 15, False))

        # 3. Insert strictly inside (6, 11) at offset 8: expands span -> [6, 14]
        op_ins_inside = parse_text_op([["retain", 8], ["insert", "XYZ"], ["retain", 4]])
        self.assertEqual(transform_span(6, 11, op_ins_inside), (6, 14, False))

        # 4. Partial overlap delete [4, 8): trims start to 4, end to 7
        op_partial_del = parse_text_op([["retain", 4], ["delete", 4], ["retain", 4]])
        self.assertEqual(transform_span(6, 11, op_partial_del), (4, 7, False))

        # 5. Full range deletion -> collapsed=True
        op_full_del = parse_text_op([["retain", 6], ["delete", 5], ["retain", 1]])
        self.assertEqual(transform_span(6, 11, op_full_del), (6, 6, True))

        # 6. Full range replaced with new text -> still collapsed=True because target deleted
        op_replace = parse_text_op([["retain", 6], ["insert", "mars"], ["delete", 5], ["retain", 1]])
        s, e, collapsed = transform_span(6, 11, op_replace)
        self.assertTrue(collapsed)
        self.assertEqual(s, e)


class WaveletEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.wavelet_name = WaveletName(
            tenant_id="alpha_room",
            context_resource_id="tile:alpha_room:doc1",
            audience_policy="member",
            thread_id="main",
        )

    def test_concurrent_two_humans_and_agent_0102_no_lost_updates(self) -> None:
        engine = WaveletEngine(self.wavelet_name)
        self.assertIsInstance(engine, WaveEnginePort)

        # v1: add 2 humans + 1 agent_0102 + create initial blip
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=0,
                actor_id="alice",
                actor_kind="human",
                client_op_id="init-1",
                ops=(
                    {
                        "kind": "add_participant",
                        "participant": {"participant_id": "alice", "kind": "human", "role": "owner"},
                    },
                    {
                        "kind": "add_participant",
                        "participant": {"participant_id": "bob", "kind": "human", "role": "contributor"},
                    },
                    {
                        "kind": "add_participant",
                        "participant": {
                            "participant_id": "agent_0102",
                            "kind": "agent_0102",
                            "role": "contributor",
                            "delegated_by": "alice",
                        },
                    },
                    {
                        "kind": "create_blip",
                        "blip_id": "blip_1",
                        "title": "Plan",
                        "body": "Alpha Beta Gamma",
                    },
                ),
            ),
            server_time_iso="2026-12-15T01:00:00Z",
        )
        base_doc = "Alpha Beta Gamma"  # len 16

        # All 3 actors author concurrent edits against base_version=1!
        d_alice = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=1,
            actor_id="alice",
            actor_kind="human",
            client_op_id="c1",
            ops=(
                {
                    "kind": "edit_blip",
                    "blip_id": "blip_1",
                    "text_op": [["insert", "[A] "], ["retain", len(base_doc)]],
                },
            ),
        )
        d_bob = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=1,
            actor_id="bob",
            actor_kind="human",
            client_op_id="c2",
            ops=(
                {
                    "kind": "edit_blip",
                    "blip_id": "blip_1",
                    "text_op": [["retain", 10], ["insert", " [B]"], ["retain", 6]],
                },
            ),
        )
        d_agent = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=1,
            actor_id="agent_0102",
            actor_kind="agent_0102",
            client_op_id="c3",
            ops=(
                {
                    "kind": "edit_blip",
                    "blip_id": "blip_1",
                    "text_op": [["retain", len(base_doc)], ["insert", " [0102]"]],
                },
            ),
        )

        # Submit in lagged out-of-actor-sort order: bob -> agent_0102 -> alice
        engine.apply_delta(d_bob, server_time_iso="2026-12-15T01:00:01Z")
        engine.apply_delta(d_agent, server_time_iso="2026-12-15T01:00:02Z")
        engine.apply_delta(d_alice, server_time_iso="2026-12-15T01:00:03Z")

        snap = engine.snapshot()
        self.assertEqual(snap.version, 4)
        self.assertEqual(snap.blips["blip_1"]["body"], "[A] Alpha Beta [B] Gamma [0102]")
        self.assertTrue(engine.verify_hash_chain())

    def test_inline_thread_anchor_shift_and_orphan_marking(self) -> None:
        engine = WaveletEngine(self.wavelet_name)
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=0,
                actor_id="alice",
                actor_kind="human",
                client_op_id="op-1",
                ops=(
                    {
                        "kind": "create_blip",
                        "blip_id": "blip_main",
                        "body": "Review target clause carefully.",
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:00Z",
        )
        # Anchor inline thread to "target clause" -> offsets [7, 20]
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=1,
                actor_id="bob",
                actor_kind="human",
                client_op_id="op-2",
                ops=(
                    {
                        "kind": "reply_inline",
                        "blip_id": "blip_main",
                        "thread_id": "inline_t1",
                        "start_offset": 7,
                        "end_offset": 20,
                        "reply_blip_id": "blip_reply_1",
                        "body": "Needs clearer wording.",
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:01Z",
        )

        # v3: upstream insert "URGENT: " at offset 0 -> shifts anchor [7, 20] -> [15, 28]
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=2,
                actor_id="alice",
                actor_kind="human",
                client_op_id="op-3",
                ops=(
                    {
                        "kind": "edit_blip",
                        "blip_id": "blip_main",
                        "text_op": [["insert", "URGENT: "], ["retain", 31]],
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:02Z",
        )
        snap_v3 = engine.snapshot()
        t_v3 = snap_v3.threads["inline_t1"]
        self.assertFalse(t_v3["collapsed"])
        self.assertIsNone(t_v3["orphan_reason"])
        self.assertEqual((t_v3["start_offset"], t_v3["end_offset"]), (15, 28))
        self.assertEqual(snap_v3.blips["blip_main"]["body"][15:28], "target clause")

        # v4: delete the entire anchored span [15, 28] ("target clause")
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=3,
                actor_id="alice",
                actor_kind="human",
                client_op_id="op-4",
                ops=(
                    {
                        "kind": "edit_blip",
                        "blip_id": "blip_main",
                        "text_op": [["retain", 15], ["delete", 13], ["retain", 11]],
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:03Z",
        )
        snap_v4 = engine.snapshot()
        t_v4 = snap_v4.threads["inline_t1"]
        self.assertTrue(t_v4["collapsed"])
        self.assertEqual(t_v4["orphan_reason"], "TARGET_TEXT_DELETED")
        self.assertEqual(t_v4["start_offset"], t_v4["end_offset"])

        # v5: subsequent edit keeps collapsed=True and TARGET_TEXT_DELETED permanently
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=4,
                actor_id="agent_0102",
                actor_kind="agent_0102",
                client_op_id="op-5",
                ops=(
                    {
                        "kind": "edit_blip",
                        "blip_id": "blip_main",
                        "text_op": [["insert", "Note: "], ["retain", len(snap_v4.blips["blip_main"]["body"])]],
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:04Z",
        )
        t_v5 = engine.snapshot().threads["inline_t1"]
        self.assertTrue(t_v5["collapsed"])
        self.assertEqual(t_v5["orphan_reason"], "TARGET_TEXT_DELETED")
        self.assertEqual((t_v5["start_offset"], t_v5["end_offset"]), (21, 21))

        # v6: lagged reply_inline authored against base_version=2 on [7, 20] ("target clause")
        # after v3..v5 shifted/deleted it -> cleanly marks collapsed=True, TARGET_TEXT_DELETED.
        engine.apply_delta(
            WaveletDelta(
                wavelet_name=self.wavelet_name,
                base_version=2,
                actor_id="bob",
                actor_kind="human",
                client_op_id="op-6-lagged-inline",
                ops=(
                    {
                        "kind": "reply_inline",
                        "blip_id": "blip_main",
                        "thread_id": "inline_t2_lagged",
                        "start_offset": 7,
                        "end_offset": 20,
                        "reply_blip_id": "blip_reply_2",
                        "body": "Lagged reply on deleted target.",
                    },
                ),
            ),
            server_time_iso="2026-12-15T02:00:05Z",
        )
        t_v6 = engine.snapshot().threads["inline_t2_lagged"]
        self.assertTrue(t_v6["collapsed"])
        self.assertEqual(t_v6["orphan_reason"], "TARGET_TEXT_DELETED")
        self.assertTrue(engine.verify_hash_chain())

    def test_replay_to_version_all_op_kinds_and_hash_chain_recovery(self) -> None:
        engine = WaveletEngine(self.wavelet_name)
        snapshots_by_v = {0: engine.snapshot()}
        self.assertEqual(snapshots_by_v[0].history_hash, genesis_hash(self.wavelet_name.uri))

        att_sha = hashlib.sha256(b"wave-attachment-payload").hexdigest()
        deltas = [
            (
                "2026-12-15T03:00:01Z",
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=0,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id="d1",
                    ops=(
                        {
                            "kind": "add_participant",
                            "participant": {"participant_id": "alice", "kind": "human", "role": "owner"},
                        },
                        {
                            "kind": "add_participant",
                            "participant": {"participant_id": "bob", "kind": "human", "role": "contributor"},
                        },
                        {
                            "kind": "create_blip",
                            "blip_id": "b1",
                            "title": "Initial Title",
                            "body": "Hello wave",
                        },
                    ),
                ),
            ),
            (
                "2026-12-15T03:00:02Z",
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=1,
                    actor_id="bob",
                    actor_kind="human",
                    client_op_id="d2",
                    ops=(
                        {"kind": "edit_blip_title", "blip_id": "b1", "title": "Updated Title"},
                        {
                            "kind": "edit_blip",
                            "blip_id": "b1",
                            "text_op": [["retain", 10], ["insert", " world"]],
                        },
                    ),
                ),
            ),
            (
                "2026-12-15T03:00:03Z",
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=2,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id="d3",
                    ops=(
                        {
                            "kind": "reply_inline",
                            "blip_id": "b1",
                            "thread_id": "inline_1",
                            "start_offset": 6,
                            "end_offset": 10,
                            "reply_blip_id": "b2",
                            "body": "Inline note",
                        },
                        {
                            "kind": "set_gadget_state",
                            "gadget_id": "poll_1",
                            "state": {"topic": "Release", "votes": {"yes": 2, "no": 0}},
                        },
                        {
                            "kind": "add_attachment_ref",
                            "attachment": {
                                "attachment_id": "att_1",
                                "filename": "spec_v1.txt",
                                "mime_type": "text/plain",
                                "byte_size": 1024,
                                "sha256": att_sha,
                            },
                        },
                    ),
                ),
            ),
            (
                "2026-12-15T03:00:04Z",
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=3,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id="d4",
                    ops=({"kind": "remove_participant", "participant_id": "bob"},),
                ),
            ),
        ]

        for idx, (ts, delta) in enumerate(deltas, start=1):
            rec = engine.apply_delta(delta, server_time_iso=ts)
            self.assertEqual(len(rec["entry_hash"]), 64)
            self.assertEqual(len(rec["post_state_digest"]), 64)
            snapshots_by_v[idx] = engine.snapshot()

        self.assertTrue(engine.verify_hash_chain())

        for v in range(0, 5):
            replayed = engine.replay_to_version(v)
            self.assertEqual(replayed.to_dict(), snapshots_by_v[v].to_dict())

        # Recover from persisted delta records.
        records = engine.catch_up(0)
        recovered = WaveletEngine.recover_from_deltas(self.wavelet_name, records)
        self.assertEqual(recovered.snapshot().to_dict(), engine.snapshot().to_dict())
        self.assertEqual(recovered.history_hash, engine.history_hash)
        self.assertTrue(recovered.verify_hash_chain())

        # Tamper detection on entry_hash, post_state_digest, prev_hash, and op payload.
        tampered_hash = copy.deepcopy(records)
        tampered_hash[1]["entry_hash"] = "0" * 64
        self.assertFalse(WaveletEngine.recover_from_deltas(self.wavelet_name, tampered_hash).verify_hash_chain())

        tampered_digest = copy.deepcopy(records)
        tampered_digest[2]["post_state_digest"] = "f" * 64
        self.assertFalse(WaveletEngine.recover_from_deltas(self.wavelet_name, tampered_digest).verify_hash_chain())

        tampered_prev = copy.deepcopy(records)
        tampered_prev[1]["prev_hash"] = "a" * 64
        self.assertFalse(WaveletEngine.recover_from_deltas(self.wavelet_name, tampered_prev).verify_hash_chain())

        tampered_op = copy.deepcopy(records)
        tampered_op[1]["ops"][0]["title"] = "Tampered Title"
        self.assertFalse(WaveletEngine.recover_from_deltas(self.wavelet_name, tampered_op).verify_hash_chain())

        # In-memory snapshot tampering detection.
        live_tampered = WaveletEngine.recover_from_deltas(self.wavelet_name, records)
        live_tampered._blips["b1"]["body"] = "Corrupted"
        self.assertFalse(live_tampered.verify_hash_chain())

    def test_catch_up_idempotency_and_max_ot_lag_fencing(self) -> None:
        engine = WaveletEngine(self.wavelet_name)
        first_delta = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=0,
            actor_id="alice",
            actor_kind="human",
            client_op_id="op-0",
            ops=({"kind": "create_blip", "blip_id": "b0", "body": ""},),
        )
        first_receipt = engine.apply_delta(first_delta, server_time_iso="2026-12-15T04:00:00Z")

        # Advance 256 more versions (total version = 257).
        for step in range(1, MAX_OT_LAG + 1):
            text_op = [["insert", "x"]] if step == 1 else [["retain", step - 1], ["insert", "x"]]
            engine.apply_delta(
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=step,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id=f"op-{step}",
                    ops=({"kind": "edit_blip", "blip_id": "b0", "text_op": text_op},),
                ),
                server_time_iso=f"2026-12-15T04:{step // 60:02d}:{step % 60:02d}Z",
            )
        self.assertEqual(engine.version, MAX_OT_LAG + 1)

        # Idempotent retry of op-0 still returns exact prior receipt even beyond MAX_OT_LAG.
        self.assertEqual(
            engine.apply_delta(first_delta, server_time_iso="2026-12-15T04:09:00Z"),
            first_receipt,
        )

        # Reusing client_op_id with different payload fails closed.
        with self.assertRaises(WaveIdempotencyConflict):
            engine.apply_delta(
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=0,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id="op-0",
                    ops=({"kind": "create_blip", "blip_id": "b0", "body": "mutated"},),
                ),
                server_time_iso="2026-12-15T04:09:01Z",
            )

        # Lag of MAX_OT_LAG (256) is accepted; lag of MAX_OT_LAG + 1 (257) is rejected.
        lag_ok = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=1,
            actor_id="bob",
            actor_kind="human",
            client_op_id="bob-lag-ok",
            ops=({"kind": "edit_blip", "blip_id": "b0", "text_op": [["insert", "!"]]},),
        )
        engine.apply_delta(lag_ok, server_time_iso="2026-12-15T04:10:00Z")
        self.assertEqual(engine.version, MAX_OT_LAG + 2)
        # ("alice", "op-1..256") < ("bob", "bob-lag-ok"), so all 256 alice inserts precede bob's "!".
        self.assertEqual(engine.snapshot().blips["b0"]["body"], ("x" * MAX_OT_LAG) + "!")

        lag_too_far = WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=1,
            actor_id="bob",
            actor_kind="human",
            client_op_id="bob-lag-fail",
            ops=({"kind": "edit_blip", "blip_id": "b0", "text_op": [["insert", "?"]]},),
        )
        with self.assertRaises(WaveVersionConflict):
            engine.apply_delta(lag_too_far, server_time_iso="2026-12-15T04:10:01Z")

        # Future base_version rejected.
        with self.assertRaises(WaveVersionConflict):
            engine.apply_delta(
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=engine.version + 1,
                    actor_id="bob",
                    actor_kind="human",
                    client_op_id="bob-future",
                    ops=({"kind": "edit_blip_title", "blip_id": "b0", "title": "Future"},),
                ),
                server_time_iso="2026-12-15T04:10:02Z",
            )

        # Catch-up slice checks.
        tail = engine.catch_up(MAX_OT_LAG)
        self.assertEqual([r["server_version"] for r in tail], [MAX_OT_LAG + 1, MAX_OT_LAG + 2])
        self.assertEqual(engine.catch_up(engine.version), [])
        with self.assertRaises(WaveVersionConflict):
            engine.catch_up(engine.version + 1)

    def test_security_validation_for_gadgets_and_attachments(self) -> None:
        engine = WaveletEngine(self.wavelet_name)
        valid_sha = "a" * 64

        # Non-finite float rejected in gadget state.
        with self.assertRaises(WaveInvalidOperation):
            engine.apply_delta(
                WaveletDelta(
                    wavelet_name=self.wavelet_name,
                    base_version=0,
                    actor_id="alice",
                    actor_kind="human",
                    client_op_id="bad-gadget-1",
                    ops=({"kind": "set_gadget_state", "gadget_id": "g1", "state": {"score": float("nan")}},),
                ),
                server_time_iso="2026-12-15T05:00:00Z",
            )

        # Traversal or oversized attachment rejected.
        for bad_att in (
            {
                "attachment_id": "a1",
                "filename": "../secret.txt",
                "mime_type": "text/plain",
                "byte_size": 10,
                "sha256": valid_sha,
            },
            {
                "attachment_id": "a2",
                "filename": "good.txt",
                "mime_type": "text/plain; charset=utf-8",
                "byte_size": 10,
                "sha256": valid_sha,
            },
            {
                "attachment_id": "a3",
                "filename": "huge.bin",
                "mime_type": "application/octet-stream",
                "byte_size": MAX_ATTACHMENT_BYTES + 1,
                "sha256": valid_sha,
            },
            {
                "attachment_id": "a4",
                "filename": "badhash.bin",
                "mime_type": "application/octet-stream",
                "byte_size": 10,
                "sha256": "deadbeef",
            },
        ):
            with self.subTest(bad_att=bad_att):
                with self.assertRaises(WaveInvalidOperation):
                    engine.apply_delta(
                        WaveletDelta(
                            wavelet_name=self.wavelet_name,
                            base_version=0,
                            actor_id="alice",
                            actor_kind="human",
                            client_op_id=f"bad-att-{bad_att['attachment_id']}",
                            ops=({"kind": "add_attachment_ref", "attachment": bad_att},),
                        ),
                        server_time_iso="2026-12-15T05:00:01Z",
                    )

        self.assertEqual(engine.version, 0)


if __name__ == "__main__":
    unittest.main()
