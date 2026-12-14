"""Phase 4 tests for PostgresWaveStore, WaveMigrationRunner, and WaveBackupManager."""

from __future__ import annotations

import ast
import base64
import json
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.wave.access import WaveAccessController
from engine.wave.contracts import (
    WAVE_CONTRACT_VERSION,
    WaveAction,
    WaveBoundaryViolation,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WavePersistencePort,
    WaveRevokedError,
    WaveVersionConflict,
    WaveletDelta,
    WaveletName,
    canonical_json,
    sha256_hex,
)
from engine.wave.model import WaveletEngine
from engine.wave.postgres_store import (
    PostgresWaveStore,
    WaveBackupManager,
    WaveMigrationRunner,
    validate_postgres_dsn,
)


def _sqlite_factory(db_path: Path) -> Callable[[], sqlite3.Connection]:
    def _connect() -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        return conn

    return _connect


class _CrashOnSqlConnectionProxy:
    """DB-API proxy that raises inside an atomic transaction when target SQL runs."""

    def __init__(self, inner: sqlite3.Connection, trigger_substring: str) -> None:
        self._inner = inner
        self._trigger = trigger_substring
        self.triggered = False

    def execute(self, sql: str, params: Any = ()) -> Any:
        if self._trigger in sql and not self.triggered:
            self.triggered = True
            raise RuntimeError("Simulated mid-commit crash")
        if params:
            return self._inner.execute(sql, params)
        return self._inner.execute(sql)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class Phase4PostgresRecoveryTests(unittest.TestCase):
    def test_purity_and_zero_top_level_third_party_imports(self) -> None:
        src_path = ROOT / "engine/wave/postgres_store.py"
        text = src_path.read_text(encoding="utf-8")

        self.assertIsNone(re.search(r"\buser\b", text, re.I))
        for marker in ("observatory", "workshop", "botanical_atlas", "SECRET_CANARY"):
            self.assertNotIn(marker, text)

        tree = ast.parse(text, filename=str(src_path))
        top_level_imports: List[str] = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level_imports.append(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level_imports.append(node.module.split(".")[0])

        self.assertNotIn("psycopg", top_level_imports)
        self.assertNotIn("cryptography", top_level_imports)

        with tempfile.TemporaryDirectory() as tmp:
            store = PostgresWaveStore(
                connection_factory=_sqlite_factory(Path(tmp) / "port_check.db"),
                denied_prefixes=("gotjunk_",),
            )
            try:
                self.assertIsInstance(store, WavePersistencePort)
            finally:
                store.close()

    def test_dsn_tls_guard_and_missing_driver_fail_closed_without_secret_leak(self) -> None:
        good_dsns = (
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com:5432/wave_db?sslmode=require",
            "postgres://wave_svc:SUPER_SECRET_PW@db.example.com:5432/wave_db?sslmode=verify-ca",
            "postgresql://wave_svc:SUPER_SECRET_PW@/wave_db?host=/cloudsql/proj:us:inst&sslmode=verify-full",
        )
        for dsn in good_dsns:
            self.assertEqual(validate_postgres_dsn(dsn, require_tls=True), dsn)

        bad_dsns = (
            "",
            "   ",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/wave_db?sslmode=require ",
            "sqlite:///tmp/wave.db",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/wave_db",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/wave_db?sslmode=disable",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/wave_db?sslmode=allow",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/wave_db?sslmode=prefer",
            "postgresql://wave_svc:SUPER_SECRET_PW@/wave_db?sslmode=require",
            "postgresql://wave_svc:SUPER_SECRET_PW@db.example.com/?sslmode=require",
        )
        for bad in bad_dsns:
            with self.assertRaises(WaveInvalidOperation) as ctx:
                validate_postgres_dsn(bad, require_tls=True)
            self.assertNotIn("SUPER_SECRET_PW", str(ctx.exception))

        # require_tls=False permits local dev sslmode=disable while still validating DSN syntax
        dev_dsn = "postgresql://wave_svc:DEV_SECRET@localhost:5432/wave_dev?sslmode=disable"
        self.assertEqual(validate_postgres_dsn(dev_dsn, require_tls=False), dev_dsn)

        # Missing psycopg driver fails closed without leaking credentials
        prod_dsn = "postgresql://wave_svc:TOP_SECRET_CRED@db.internal:5432/wave_prod?sslmode=require"
        if "psycopg" not in sys.modules:
            with self.assertRaises(RuntimeError) as ctx:
                PostgresWaveStore(prod_dsn)
            self.assertEqual(
                str(ctx.exception),
                "Postgres driver 'psycopg' required for postgresql:// DSN",
            )
            self.assertNotIn("TOP_SECRET_CRED", str(ctx.exception))

    def test_migration_runner_up_idempotent_down_and_reup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "migrations.db"
            conn = _sqlite_factory(db_path)()
            try:
                runner = WaveMigrationRunner()
                applied = runner.upgrade(conn)
                self.assertEqual(
                    applied,
                    [
                        "V001_wave_core",
                        "V002_wave_attachments_quotas",
                        "V003_wave_kitchen_tickets",
                    ],
                )
                self.assertEqual(runner.applied_versions(conn), [1, 2, 3])
                self.assertEqual(runner.current_version(conn), 3)

                # Idempotent re-run applies nothing
                self.assertEqual(runner.upgrade(conn), [])
                self.assertEqual(runner.applied_versions(conn), [1, 2, 3])

                # Downgrade V003 -> V001
                reverted = runner.downgrade(conn, target_version=1)
                self.assertEqual(
                    reverted,
                    ["V003_wave_kitchen_tickets", "V002_wave_attachments_quotas"],
                )
                self.assertEqual(runner.applied_versions(conn), [1])
                self.assertEqual(runner.current_version(conn), 1)

                tables_after_down = {
                    r["name"]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("wave_wavelets", tables_after_down)
                self.assertIn("wave_schema_migrations", tables_after_down)
                self.assertNotIn("wave_attachments", tables_after_down)
                self.assertNotIn("wave_kitchen_tickets", tables_after_down)

                # Re-UP back to V003
                reapplied = runner.upgrade(conn)
                self.assertEqual(
                    reapplied,
                    ["V002_wave_attachments_quotas", "V003_wave_kitchen_tickets"],
                )
                self.assertEqual(runner.current_version(conn), 3)
                tables_after_reup = {
                    r["name"]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertIn("wave_attachments", tables_after_reup)
                self.assertIn("wave_tenant_quotas", tables_after_reup)
                self.assertIn("wave_kitchen_directions", tables_after_reup)
                self.assertIn("wave_kitchen_tickets", tables_after_reup)
                self.assertIn("wave_kitchen_receipts", tables_after_reup)
            finally:
                conn.close()

    def test_concurrent_cas_race_idempotency_and_crash_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "race.db"
            store_a = PostgresWaveStore(
                connection_factory=_sqlite_factory(db_path),
                denied_prefixes=("gotjunk_",),
            )
            store_b = PostgresWaveStore(
                connection_factory=_sqlite_factory(db_path),
                denied_prefixes=("gotjunk_",),
            )
            try:
                with self.assertRaises(WaveBoundaryViolation):
                    store_a.validate_sink("gotjunk_public_feed")
                self.assertEqual(store_a.validate_sink("wave_private_archive"), "wave_private_archive")

                name = WaveletName("alpha_tenant", "tile_01", "member", "main")
                store_a.ensure_wavelet(name)

                barrier = threading.Barrier(2)
                outcomes: List[Any] = []
                lock = threading.Lock()

                def _race(worker_store: PostgresWaveStore, actor: str, op_id: str) -> None:
                    delta_rec = {
                        "server_version": 1,
                        "base_version": 0,
                        "actor_kind": "human",
                        "ops": [{"kind": "post_blip", "blip_id": f"b_{actor}", "body": f"hi {actor}"}],
                        "server_time_iso": "2026-12-15T00:00:01+00:00",
                    }
                    snap_rec = {
                        "schema_version": WAVE_CONTRACT_VERSION,
                        "version": 1,
                        "blips": {f"b_{actor}": {"blip_id": f"b_{actor}", "author_id": actor, "body": f"hi {actor}"}},
                    }
                    digest = sha256_hex(canonical_json(delta_rec))
                    barrier.wait()
                    try:
                        res = worker_store.append_delta_record(
                            wavelet_uri=name.uri,
                            actor_id=actor,
                            client_op_id=op_id,
                            payload_digest=digest,
                            delta_record=delta_rec,
                            snapshot_record=snap_rec,
                        )
                        with lock:
                            outcomes.append(("ok", res))
                    except Exception as exc:
                        with lock:
                            outcomes.append(("err", exc))

                t1 = threading.Thread(target=_race, args=(store_a, "principal_a", "op_race_a"))
                t2 = threading.Thread(target=_race, args=(store_b, "principal_b", "op_race_b"))
                t1.start()
                t2.start()
                t1.join(timeout=10)
                t2.join(timeout=10)

                wins = [item for item in outcomes if item[0] == "ok"]
                conflicts = [item for item in outcomes if item[0] == "err"]
                self.assertEqual(len(wins), 1)
                self.assertEqual(len(conflicts), 1)
                self.assertIsInstance(conflicts[0][1], WaveVersionConflict)

                winner_receipt = wins[0][1]
                self.assertEqual(winner_receipt["server_version"], 1)

                # Idempotency replay returns identical receipt; differing payload fails closed
                winner_actor = winner_receipt["actor_id"]
                winner_op = winner_receipt["client_op_id"]
                winner_digest = winner_receipt["payload_digest"]
                replayed = store_b.append_delta_record(
                    wavelet_uri=name.uri,
                    actor_id=winner_actor,
                    client_op_id=winner_op,
                    payload_digest=winner_digest,
                    delta_record={"server_version": 99},
                    snapshot_record={},
                )
                self.assertEqual(replayed, winner_receipt)

                with self.assertRaises(WaveIdempotencyConflict):
                    store_b.append_delta_record(
                        wavelet_uri=name.uri,
                        actor_id=winner_actor,
                        client_op_id=winner_op,
                        payload_digest="f" * 64,
                        delta_record={"server_version": 2},
                        snapshot_record={},
                    )

                # Crash mid-commit rolls back delta + wavelet update cleanly
                raw_factory = _sqlite_factory(db_path)

                def _crashing_factory() -> _CrashOnSqlConnectionProxy:
                    return _CrashOnSqlConnectionProxy(
                        raw_factory(),
                        "INSERT INTO wave_idempotency_keys",
                    )

                crashing_store = PostgresWaveStore(
                    connection_factory=_crashing_factory,
                    auto_migrate=False,
                )
                try:
                    with self.assertRaises(RuntimeError):
                        crashing_store.append_delta_record(
                            wavelet_uri=name.uri,
                            actor_id="principal_crash",
                            client_op_id="op_crash_2",
                            payload_digest=sha256_hex("crash"),
                            delta_record={
                                "server_version": 2,
                                "base_version": 1,
                                "ops": [{"kind": "post_blip", "blip_id": "b_crash", "body": "should rollback"}],
                            },
                            snapshot_record={"version": 2},
                        )
                finally:
                    crashing_store.close()

                head = store_a.get_head_version(name.uri)
                assert head is not None
                self.assertEqual(head.version, 1)
                self.assertEqual(len(store_a.load_deltas(name.uri)), 1)
                self.assertTrue(store_a.verify_hash_chain(name.uri))
            finally:
                store_a.close()
                store_b.close()

    def test_multi_worker_policy_revision_and_revocation_visibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "multi_worker.db"
            worker_a_store = PostgresWaveStore(connection_factory=_sqlite_factory(db_path))
            worker_b_store = PostgresWaveStore(connection_factory=_sqlite_factory(db_path))
            try:
                self.assertEqual(worker_a_store.next_policy_revision(), 1)
                self.assertEqual(worker_b_store.next_policy_revision(), 2)
                self.assertEqual(worker_a_store.next_policy_revision(), 3)
                self.assertEqual(worker_b_store.current_policy_revision(), 3)

                # Concurrent policy revision increments across both workers stay strictly monotonic
                barrier = threading.Barrier(4)
                revs: List[int] = []
                lock = threading.Lock()

                def _bump(st: PostgresWaveStore) -> None:
                    barrier.wait()
                    val = st.next_policy_revision()
                    with lock:
                        revs.append(val)

                threads = [
                    threading.Thread(target=_bump, args=(worker_a_store,)),
                    threading.Thread(target=_bump, args=(worker_b_store,)),
                    threading.Thread(target=_bump, args=(worker_a_store,)),
                    threading.Thread(target=_bump, args=(worker_b_store,)),
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10)
                self.assertEqual(sorted(revs), [4, 5, 6, 7])

                # Grant on Worker A is visible immediately on Worker B
                name = WaveletName("alpha_tenant", "tile_02", "member", "main")
                auth_a = WaveAccessController(worker_a_store)
                grant_rec = auth_a.grant(
                    principal_id="member_42",
                    tenant_id="alpha_tenant",
                    wavelet_uri=name.uri,
                    role="contributor",
                    ttl_seconds=600,
                )
                self.assertGreaterEqual(grant_rec["policy_revision"], 8)

                auth_b = WaveAccessController(worker_b_store)
                self.assertTrue(auth_b.has_wavelet_grants(name.uri))
                self.assertTrue(auth_b.is_active("member_42", "alpha_tenant", name.uri))
                self.assertEqual(
                    len(auth_b.list_active_grants_for_principal("member_42")), 1
                )
                decision = auth_b.authorize_wave_action(
                    principal_id="member_42",
                    name=name,
                    action=WaveAction.READ_ROOM,
                )
                self.assertTrue(decision["authorized"])

                # Revocation on Worker A is immediately visible on live Worker B methods
                revoke_res = auth_a.revoke(
                    principal_id="member_42",
                    tenant_id="alpha_tenant",
                    wavelet_uri=name.uri,
                )
                self.assertEqual(revoke_res["revoked_count"], 1)
                self.assertFalse(auth_b.is_active("member_42", "alpha_tenant", name.uri))
                self.assertEqual(auth_b.list_active_grants_for_principal("member_42"), [])
                self.assertTrue(auth_b.has_wavelet_grants(name.uri))

                grants_b, max_rev_b = worker_b_store.load_grants()
                self.assertEqual(len(grants_b), 1)
                self.assertIsNotNone(grants_b[0]["revoked_at"])
                self.assertGreater(max_rev_b, grant_rec["policy_revision"])

                auth_b_refreshed = WaveAccessController(worker_b_store)
                with self.assertRaises(WaveRevokedError):
                    auth_b_refreshed.authorize_wave_action(
                        principal_id="member_42",
                        name=name,
                        action=WaveAction.READ_ROOM,
                    )
            finally:
                worker_a_store.close()
                worker_b_store.close()

    def test_kitchen_ticket_cas_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kitchen.db"
            worker_a = PostgresWaveStore(connection_factory=_sqlite_factory(db_path))
            worker_b = PostgresWaveStore(connection_factory=_sqlite_factory(db_path))
            try:
                name = WaveletName("alpha_tenant", "tile_k1", "steward", "main")
                # Cross-worker direction creation and lookup
                direction = worker_a.ensure_kitchen_direction(
                    ticket_id="KITCHEN-101",
                    wavelet_uri=name.uri,
                    principal_id="012",
                    agent_id="director_agent",
                    session_id="dir-sess-1",
                    direction_text="Harden PostgreSQL persistence and receipts.",
                    metadata={"priority": "P0"},
                    idempotency_key="dir_idem_101",
                )
                self.assertEqual(direction["revision"], 1)
                self.assertEqual(
                    worker_a.ensure_kitchen_direction(
                        ticket_id="KITCHEN-101",
                        wavelet_uri=name.uri,
                        principal_id="012",
                        agent_id="director_agent",
                        session_id="dir-sess-1",
                        direction_text="Harden PostgreSQL persistence and receipts.",
                        metadata={"priority": "P0"},
                        idempotency_key="dir_idem_101",
                    ),
                    direction,
                )
                with self.assertRaises(WaveVersionConflict):
                    worker_b.ensure_kitchen_direction(
                        ticket_id="KITCHEN-101",
                        wavelet_uri=name.uri,
                        principal_id="012",
                        direction_text="Duplicate direction",
                    )
                loaded_dir = worker_b.get_kitchen_direction("KITCHEN-101")
                self.assertIsNotNone(loaded_dir)
                assert loaded_dir is not None
                self.assertEqual(loaded_dir["direction_text"], "Harden PostgreSQL persistence and receipts.")
                self.assertEqual(loaded_dir["metadata"], {"priority": "P0"})

                # Invalid wsp15_score sums and traversal owned_files fail closed
                with self.assertRaises(WaveInvalidOperation):
                    worker_a.ensure_kitchen_ticket(
                        ticket_id="KITCHEN-BAD-SCORE",
                        title="Bad score sum",
                        wsp15_score={
                            "complexity": 2,
                            "importance": 3,
                            "deferability": 2,
                            "impact": 3,
                            "total": 19,
                        },
                    )
                for bad_path in ("../secret.py", "/etc/passwd", "a/./b.py", "dir\\..\\escape.py"):
                    with self.assertRaises(WaveInvalidOperation):
                        worker_a.ensure_kitchen_ticket(
                            ticket_id="KITCHEN-BAD-PATH",
                            title="Traversal path",
                            owned_files=(bad_path,),
                        )

                ticket = worker_a.ensure_kitchen_ticket(
                    ticket_id="KITCHEN-101",
                    title="Harden persistence layer",
                    wsp15_score={"complexity": 3, "importance": 5, "deferability": 4, "impact": 5, "total": 17},
                    owned_files=("engine/wave/postgres_store.py",),
                    direction_principal_id="012",
                    idempotency_key="create_idem_101",
                    actor_principal_id="012",
                    actor_agent_id="creator_agent",
                    actor_session_id="create-sess-1",
                )
                self.assertEqual(ticket["status"], "READY")
                self.assertEqual(ticket["revision"], 1)
                self.assertEqual(ticket["wavelet_uri"], name.uri)
                self.assertEqual(ticket["command"], "create_ticket")
                self.assertIsNone(ticket["from_status"])
                self.assertEqual(ticket["to_status"], "READY")
                self.assertTrue(ticket["receipt_hash"])

                # Replay create_ticket idempotently; mismatch fails closed
                self.assertEqual(
                    worker_b.ensure_kitchen_ticket(
                        ticket_id="KITCHEN-101",
                        title="Harden persistence layer",
                        wsp15_score={"complexity": 3, "importance": 5, "deferability": 4, "impact": 5, "total": 17},
                        owned_files=("engine/wave/postgres_store.py",),
                        direction_principal_id="012",
                        idempotency_key="create_idem_101",
                        actor_principal_id="012",
                        actor_agent_id="creator_agent",
                        actor_session_id="create-sess-1",
                    ),
                    ticket,
                )
                with self.assertRaises(WaveIdempotencyConflict):
                    worker_b.ensure_kitchen_ticket(
                        ticket_id="KITCHEN-101",
                        title="Different title",
                        wsp15_score={"complexity": 3, "importance": 5, "deferability": 4, "impact": 5, "total": 17},
                        owned_files=("engine/wave/postgres_store.py",),
                        direction_principal_id="012",
                        idempotency_key="create_idem_101",
                        actor_principal_id="012",
                        actor_agent_id="creator_agent",
                        actor_session_id="create-sess-1",
                    )

                # Verify create_ticket receipt row exists in wave_kitchen_receipts
                raw_conn = sqlite3.connect(str(db_path))
                try:
                    raw_conn.row_factory = sqlite3.Row
                    create_rows = raw_conn.execute(
                        "SELECT command, from_status, to_status, revision FROM wave_kitchen_receipts WHERE ticket_id = ?",
                        ("KITCHEN-101",),
                    ).fetchall()
                finally:
                    raw_conn.close()
                self.assertEqual(len(create_rows), 1)
                self.assertEqual(create_rows[0]["command"], "create_ticket")
                self.assertIsNone(create_rows[0]["from_status"])
                self.assertEqual(create_rows[0]["to_status"], "READY")
                self.assertEqual(create_rows[0]["revision"], 1)

                barrier = threading.Barrier(2)
                results: List[Any] = []
                lock = threading.Lock()

                def _claim(st: PostgresWaveStore, builder_p: str, builder_a: str, idem: str) -> None:
                    barrier.wait()
                    try:
                        rec = st.transition_kitchen_ticket(
                            ticket_id="KITCHEN-101",
                            to_status="CLAIMED",
                            expected_revision=1,
                            idempotency_key=idem,
                            actor_principal_id=builder_p,
                            actor_agent_id=builder_a,
                            payload={"claim_id": f"claim_{builder_p}"},
                        )
                        with lock:
                            results.append(("ok", rec))
                    except Exception as exc:
                        with lock:
                            results.append(("err", exc))

                t1 = threading.Thread(
                    target=_claim, args=(worker_a, "builder_p1", "builder_agent_1", "idem_claim_1")
                )
                t2 = threading.Thread(
                    target=_claim, args=(worker_b, "builder_p2", "builder_agent_2", "idem_claim_2")
                )
                t1.start()
                t2.start()
                t1.join(timeout=10)
                t2.join(timeout=10)

                wins = [r for r in results if r[0] == "ok"]
                losses = [r for r in results if r[0] == "err"]
                self.assertEqual(len(wins), 1)
                self.assertEqual(len(losses), 1)
                self.assertIsInstance(losses[0][1], WaveVersionConflict)

                win_receipt = wins[0][1]
                self.assertEqual(win_receipt["revision"], 2)
                self.assertEqual(win_receipt["status"], "CLAIMED")

                # Verify builders_json tracks actor_agent_id (not actor_principal_id)
                claimed_ticket = worker_b.get_kitchen_ticket("KITCHEN-101")
                assert claimed_ticket is not None
                self.assertEqual(claimed_ticket["builders"], [win_receipt["actor_agent_id"]])
                self.assertNotIn(win_receipt["actor_principal_id"], claimed_ticket["builders"])

                # Idempotency replay succeeds, payload mismatch fails closed
                replay = worker_b.transition_kitchen_ticket(
                    ticket_id="KITCHEN-101",
                    to_status="CLAIMED",
                    expected_revision=1,
                    idempotency_key=win_receipt["idempotency_key"],
                    actor_principal_id=win_receipt["actor_principal_id"],
                    actor_agent_id=win_receipt["actor_agent_id"],
                    payload={"claim_id": f"claim_{win_receipt['actor_principal_id']}"},
                )
                self.assertEqual(replay, win_receipt)

                with self.assertRaises(WaveIdempotencyConflict):
                    worker_b.transition_kitchen_ticket(
                        ticket_id="KITCHEN-101",
                        to_status="CLAIMED",
                        expected_revision=1,
                        idempotency_key=win_receipt["idempotency_key"],
                        actor_principal_id=win_receipt["actor_principal_id"],
                        actor_agent_id=win_receipt["actor_agent_id"],
                        payload={"claim_id": "tampered_claim"},
                    )

                with self.assertRaises(WaveInvalidOperation):
                    worker_a.transition_kitchen_ticket(
                        ticket_id="KITCHEN-101",
                        to_status="INTEGRATED",
                        expected_revision=2,
                        idempotency_key="idem_illegal",
                        actor_principal_id=win_receipt["actor_principal_id"],
                        actor_agent_id=win_receipt["actor_agent_id"],
                    )
            finally:
                worker_a.close()
                worker_b.close()

    def test_encrypted_backup_tamper_rejection_and_failover_restore(self) -> None:
        key = b"\x11" * 32
        wrong_key = b"\x22" * 32
        with tempfile.TemporaryDirectory() as tmp:
            src_db = Path(tmp) / "source.db"
            dst_db = Path(tmp) / "failover.db"
            src_store = PostgresWaveStore(connection_factory=_sqlite_factory(src_db))
            dst_store = PostgresWaveStore(connection_factory=_sqlite_factory(dst_db))
            try:
                name = WaveletName("alpha_tenant", "tile_09", "member", "main")
                src_store.ensure_wavelet(name)
                engine = WaveletEngine(name)

                d1 = WaveletDelta(
                    wavelet_name=name,
                    base_version=0,
                    actor_id="principal_1",
                    actor_kind="human",
                    client_op_id="op_wave_1",
                    ops=(
                        {
                            "kind": "add_participant",
                            "participant": {
                                "participant_id": "principal_1",
                                "kind": "human",
                                "role": "owner",
                            },
                        },
                        {
                            "kind": "create_blip",
                            "blip_id": "b1",
                            "body": "Confidential recovery payload",
                        },
                    ),
                )
                rec1 = engine.apply_delta(d1, server_time_iso="2026-12-15T01:00:00+00:00")
                digest1 = rec1["payload_digest"]
                receipt1 = src_store.append_delta_record(
                    wavelet_uri=name.uri,
                    actor_id="principal_1",
                    client_op_id="op_wave_1",
                    payload_digest=digest1,
                    delta_record=rec1,
                    snapshot_record=engine.snapshot().to_dict(),
                )

                d2 = WaveletDelta(
                    wavelet_name=name,
                    base_version=1,
                    actor_id="principal_1",
                    actor_kind="human",
                    client_op_id="op_wave_2",
                    ops=(
                        {
                            "kind": "edit_blip",
                            "blip_id": "b1",
                            "text_op": [
                                ["delete", len("Confidential recovery payload")],
                                ["insert", "Updated confidential payload"],
                            ],
                        },
                    ),
                )
                rec2 = engine.apply_delta(d2, server_time_iso="2026-12-15T01:01:00+00:00")
                src_store.append_delta_record(
                    wavelet_uri=name.uri,
                    actor_id="principal_1",
                    client_op_id="op_wave_2",
                    payload_digest=rec2["payload_digest"],
                    delta_record=rec2,
                    snapshot_record=engine.snapshot().to_dict(),
                )

                src_store.save_draft(
                    principal_id="principal_1",
                    wavelet_uri=name.uri,
                    anchor_key="b1_reply",
                    body="Draft text before failover",
                )
                auth_src = WaveAccessController(src_store)
                auth_src.grant(
                    principal_id="principal_1",
                    tenant_id="alpha_tenant",
                    wavelet_uri=name.uri,
                    role="owner",
                    ttl_seconds=1200,
                )
                src_store.ensure_kitchen_direction(
                    ticket_id="KITCHEN-202",
                    wavelet_uri=name.uri,
                    principal_id="012",
                    direction_text="Verify encrypted direction backup recovery",
                    idempotency_key="dir_202",
                )
                src_store.ensure_kitchen_ticket(
                    ticket_id="KITCHEN-202",
                    title="Backup verification ticket",
                    wavelet_uri=name.uri,
                )
                src_store.transition_kitchen_ticket(
                    ticket_id="KITCHEN-202",
                    to_status="CLAIMED",
                    expected_revision=1,
                    idempotency_key="kt_claim_202",
                    actor_principal_id="builder_1",
                )

                blob = WaveBackupManager.export_encrypted_backup(
                    src_store,
                    key_32_bytes=key,
                    backup_id="bkp_20261215_01",
                    created_at_iso="2026-12-15T01:05:00+00:00",
                )
                self.assertNotIn(b"Confidential recovery payload", blob)
                self.assertNotIn(b"Draft text before failover", blob)

                # Fail-closed checks: wrong key, invalid key length, flipped ciphertext, tampered AAD
                with self.assertRaises(WaveInvalidOperation):
                    WaveBackupManager.restore_encrypted_backup(
                        blob, dst_store, key_32_bytes=wrong_key
                    )
                with self.assertRaises(WaveInvalidOperation):
                    WaveBackupManager.restore_encrypted_backup(
                        blob, dst_store, key_32_bytes=b"short"
                    )

                env_ct = json.loads(blob.decode("utf-8"))
                raw_ct = bytearray(base64.b64decode(env_ct["ciphertext_b64"]))
                raw_ct[0] ^= 0xFF
                env_ct["ciphertext_b64"] = base64.b64encode(bytes(raw_ct)).decode("ascii")
                with self.assertRaises(WaveInvalidOperation):
                    WaveBackupManager.restore_encrypted_backup(
                        json.dumps(env_ct).encode("utf-8"),
                        dst_store,
                        key_32_bytes=key,
                    )

                env_aad = json.loads(blob.decode("utf-8"))
                env_aad["backup_id"] = "bkp_tampered"
                with self.assertRaises(WaveInvalidOperation):
                    WaveBackupManager.restore_encrypted_backup(
                        json.dumps(env_aad).encode("utf-8"),
                        dst_store,
                        key_32_bytes=key,
                    )

                # Target store remained untouched by failed restore attempts
                self.assertIsNone(dst_store.get_head_version(name.uri))

                # Clean restore succeeds and verifies hash chain
                summary = WaveBackupManager.restore_encrypted_backup(
                    blob, dst_store, key_32_bytes=key
                )
                self.assertTrue(summary["restored"])
                self.assertTrue(summary["hash_chain_verified"])
                self.assertEqual(summary["counts"]["wavelets"], 1)
                self.assertEqual(summary["counts"]["deltas"], 2)
                self.assertEqual(summary["counts"]["kitchen_directions"], 1)
                self.assertEqual(summary["counts"]["kitchen_tickets"], 1)
                restored_dir = dst_store.get_kitchen_direction("KITCHEN-202")
                self.assertIsNotNone(restored_dir)
                assert restored_dir is not None
                self.assertEqual(
                    restored_dir["direction_text"],
                    "Verify encrypted direction backup recovery",
                )

                self.assertTrue(dst_store.verify_hash_chain(name.uri))
                restored_deltas = dst_store.load_deltas(name.uri)
                recovered_engine = WaveletEngine.recover_from_deltas(name, restored_deltas)
                self.assertTrue(recovered_engine.verify_hash_chain())
                self.assertEqual(
                    recovered_engine.snapshot().blips["b1"]["body"],
                    "Updated confidential payload",
                )
                self.assertEqual(
                    dst_store.read_draft(
                        principal_id="principal_1",
                        wavelet_uri=name.uri,
                        anchor_key="b1_reply",
                    ),
                    "Draft text before failover",
                )

                # Idempotency continuity after restore
                replayed = dst_store.get_idempotency_receipt(
                    wavelet_uri=name.uri,
                    actor_id="principal_1",
                    client_op_id="op_wave_1",
                    payload_digest=digest1,
                )
                self.assertEqual(replayed, receipt1)

                with self.assertRaises(WaveIdempotencyConflict):
                    dst_store.append_delta_record(
                        wavelet_uri=name.uri,
                        actor_id="principal_1",
                        client_op_id="op_wave_1",
                        payload_digest="0" * 64,
                        delta_record={"server_version": 3},
                        snapshot_record={},
                    )

                # Post-restore writes and kitchen transitions continue seamlessly
                d3 = WaveletDelta(
                    wavelet_name=name,
                    base_version=2,
                    actor_id="principal_1",
                    actor_kind="human",
                    client_op_id="op_wave_3",
                    ops=({"kind": "create_blip", "blip_id": "b2", "body": "Post-failover blip"},),
                )
                rec3 = recovered_engine.apply_delta(d3, server_time_iso="2026-12-15T01:10:00+00:00")
                receipt3 = dst_store.append_delta_record(
                    wavelet_uri=name.uri,
                    actor_id="principal_1",
                    client_op_id="op_wave_3",
                    payload_digest=rec3["payload_digest"],
                    delta_record=rec3,
                    snapshot_record=recovered_engine.snapshot().to_dict(),
                )
                self.assertEqual(receipt3["server_version"], 3)
                self.assertTrue(dst_store.verify_hash_chain(name.uri))
                hits = dst_store.search_blips_in_wavelets((name.uri,), "Post-failover")
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["blip_id"], "b2")

                kt_build = dst_store.transition_kitchen_ticket(
                    ticket_id="KITCHEN-202",
                    to_status="BUILDING",
                    expected_revision=2,
                    idempotency_key="kt_build_202",
                    actor_principal_id="builder_1",
                )
                self.assertEqual(kt_build["status"], "BUILDING")
                self.assertEqual(kt_build["revision"], 3)
            finally:
                src_store.close()
                dst_store.close()


if __name__ == "__main__":
    unittest.main()
