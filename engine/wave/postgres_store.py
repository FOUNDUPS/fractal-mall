"""Production PostgreSQL persistence, reversible migrations, and AES-256-GCM backup/recovery.

Zero-tenant standalone implementation adhering to WavePersistencePort, grant/audit
continuity, and Kitchen ticket CAS/idempotency contracts.

Third-party drivers (``psycopg`` and ``cryptography``) are imported lazily on demand
so core imports remain zero-dependency.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from .contracts import (
    FORBIDDEN_KEY_NAMES,
    HEX_REVISION_RE,
    IDEMPOTENCY_KEY_RE,
    KITCHEN_STATES,
    KITCHEN_TRANSITIONS,
    MAX_DRAFT_CHARS,
    MAX_JSON_ITEMS,
    MAX_OP_CHARS,
    MAX_OT_LAG,
    PARTICIPANT_ID_RE,
    RESOURCE_ID_RE,
    TENANT_RE,
    TRAVERSAL_MARKERS,
    HashedVersion,
    WaveBoundaryViolation,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WaveVersionConflict,
    WaveletName,
    assert_no_prototype_keys,
    canonical_json,
    compute_step_hash,
    genesis_hash,
    normalize_nfc_text,
    sha256_hex,
    validate_storage_boundary,
)

ALLOWED_POSTGRES_SCHEMES = frozenset({"postgresql", "postgres"})
ALLOWED_TLS_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
BACKUP_FORMAT_VERSION = "wave.backup.v1"
BACKUP_ENVELOPE_MAGIC = "WAVEBACKUP1"
BACKUP_ALG = "AES-256-GCM"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_anchor_key(anchor_key: Any) -> str:
    normalized = normalize_nfc_text(anchor_key, max_len=160, allow_newlines=False)
    lowered = normalized.lower()
    if normalized in FORBIDDEN_KEY_NAMES or lowered in FORBIDDEN_KEY_NAMES:
        raise WaveInvalidOperation("Forbidden anchor_key identifier.")
    for marker in TRAVERSAL_MARKERS:
        if marker in lowered:
            raise WaveInvalidOperation("Illegal traversal sequence in anchor_key.")
    return normalized


def _validate_actor(actor_id: Any) -> str:
    if not isinstance(actor_id, str) or not PARTICIPANT_ID_RE.match(actor_id):
        raise WaveInvalidOperation("Invalid actor_id.")
    return actor_id


def _validate_client_op_id(client_op_id: Any) -> str:
    if not isinstance(client_op_id, str) or not IDEMPOTENCY_KEY_RE.match(client_op_id):
        raise WaveInvalidOperation("Invalid client_op_id.")
    return client_op_id


def _validate_tenant(tenant_id: Any) -> str:
    if not isinstance(tenant_id, str) or not TENANT_RE.match(tenant_id):
        raise WaveInvalidOperation("Invalid tenant_id.")
    return tenant_id


def _validate_ticket_id(ticket_id: Any) -> str:
    if not isinstance(ticket_id, str) or not RESOURCE_ID_RE.match(ticket_id):
        raise WaveInvalidOperation("Invalid ticket_id.")
    return ticket_id


def _validate_idempotency_key(key: Any, label: str = "idempotency_key") -> str:
    if not isinstance(key, str) or not IDEMPOTENCY_KEY_RE.match(key):
        raise WaveInvalidOperation(f"Invalid {label}.")
    return key


def _validate_owned_files(raw: Any) -> Tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise WaveInvalidOperation("owned_files must be a sequence.")
    if len(raw) > MAX_JSON_ITEMS:
        raise WaveInvalidOperation("owned_files exceeds maximum item bound.")
    cleaned: List[str] = []
    for item in raw:
        path_text = normalize_nfc_text(item, max_len=260, allow_newlines=False)
        if path_text.startswith(("/", "\\")) or "\x00" in path_text:
            raise WaveInvalidOperation("Invalid path in owned_files.")
        norm_segments = path_text.replace("\\", "/").split("/")
        if any(seg in ("", ".", "..") for seg in norm_segments):
            raise WaveInvalidOperation("Traversal or empty segment in owned_files.")
        cleaned.append("/".join(norm_segments))
    return tuple(cleaned)


def _validate_wsp15_score(raw: Any) -> Dict[str, int]:
    if raw is None:
        return {"total": 4}
    if type(raw) is int:
        if not 4 <= raw <= 20:
            raise WaveInvalidOperation("wsp15_score total must be in 4..20.")
        return {"total": raw}
    if isinstance(raw, Mapping):
        assert_no_prototype_keys(raw)
        out: Dict[str, int] = {}
        dims = ("complexity", "importance", "deferability", "impact")
        for dim in dims:
            if dim in raw:
                val = raw[dim]
                if type(val) is not int or not 1 <= val <= 5:
                    raise WaveInvalidOperation(
                        f"wsp15_score.{dim} must be an integer in 1..5."
                    )
                out[dim] = val
        if "total" in raw:
            total = raw["total"]
            if type(total) is not int or not 4 <= total <= 20:
                raise WaveInvalidOperation(
                    "wsp15_score.total must be an integer in 4..20."
                )
            if len(out) == 4 and sum(out[d] for d in dims) != total:
                raise WaveInvalidOperation(
                    "wsp15_score.total does not match dimension sum."
                )
            out["total"] = total
        elif len(out) == 4:
            out["total"] = sum(out[d] for d in dims)
        else:
            raise WaveInvalidOperation(
                "wsp15_score requires total or all 4 dimensions."
            )
        return out
    raise WaveInvalidOperation("Invalid wsp15_score payload.")


def validate_postgres_dsn(dsn: str, *, require_tls: bool = True) -> str:
    """Validate PostgreSQL DSN syntax and TLS enforcement without logging secrets."""
    if not isinstance(dsn, str) or not dsn:
        raise WaveInvalidOperation("PostgreSQL DSN must be a non-empty string.")
    if any(ch.isspace() for ch in dsn) or "\x00" in dsn:
        raise WaveInvalidOperation("PostgreSQL DSN must not contain whitespace or null bytes.")
    for ch in dsn:
        if ord(ch) < 32:
            raise WaveInvalidOperation("PostgreSQL DSN must not contain control characters.")

    try:
        parsed = urlsplit(dsn)
    except ValueError as exc:
        raise WaveInvalidOperation("Malformed PostgreSQL DSN.") from exc

    if parsed.scheme.lower() not in ALLOWED_POSTGRES_SCHEMES:
        raise WaveInvalidOperation("PostgreSQL DSN must use postgresql:// or postgres:// scheme.")

    query_params = parse_qs(parsed.query, keep_blank_values=True)
    has_host = bool(parsed.hostname) or any(v.strip() for v in query_params.get("host", ()))
    if not has_host:
        raise WaveInvalidOperation("PostgreSQL DSN must specify a database host.")

    has_db = bool(parsed.path.lstrip("/")) or any(
        v.strip() for v in query_params.get("dbname", ())
    )
    if not has_db:
        raise WaveInvalidOperation("PostgreSQL DSN must specify a database name.")

    if require_tls:
        sslmodes = [v.strip().lower() for v in query_params.get("sslmode", ())]
        if not sslmodes or any(mode not in ALLOWED_TLS_SSLMODES for mode in sslmodes):
            raise WaveInvalidOperation(
                "PostgreSQL DSN must enforce sslmode in {'require', 'verify-ca', 'verify-full'}."
            )

    return dsn


def _load_psycopg_module() -> Any:
    try:
        return importlib.import_module("psycopg")
    except ImportError as exc:
        raise RuntimeError("Postgres driver 'psycopg' required for postgresql:// DSN") from exc


def _load_aesgcm_cls() -> Any:
    try:
        mod = importlib.import_module("cryptography.hazmat.primitives.ciphers.aead")
        return getattr(mod, "AESGCM")
    except (ImportError, AttributeError) as exc:
        raise RuntimeError(
            "Encryption provider 'cryptography' with AESGCM is required for backups."
        ) from exc


def _is_sqlite_conn(conn: Any) -> bool:
    if isinstance(conn, sqlite3.Connection):
        return True
    mod = getattr(type(conn), "__module__", "")
    if mod.startswith("sqlite3"):
        return True
    return hasattr(conn, "total_changes") and hasattr(conn, "in_transaction")


def _translate_sql(sql: str, *, is_sqlite: bool) -> str:
    if not is_sqlite:
        return sql
    translated = sql.replace("%s", "?")
    translated = translated.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
    return translated


def _execute_sql(conn: Any, sql: str, params: Sequence[Any] = ()) -> Any:
    is_sqlite = _is_sqlite_conn(conn)
    final_sql = _translate_sql(sql, is_sqlite=is_sqlite)
    if params:
        return conn.execute(final_sql, tuple(params))
    return conn.execute(final_sql)


def _rows_to_dicts(cursor: Any) -> List[Dict[str, Any]]:
    rows = cursor.fetchall()
    if not rows:
        return []
    first = rows[0]
    if isinstance(first, Mapping) or hasattr(first, "keys"):
        return [dict(r) for r in rows]
    desc = getattr(cursor, "description", None)
    if not desc:
        return []
    cols = [col[0] for col in desc]
    return [dict(zip(cols, r)) for r in rows]


def _row_to_dict(cursor: Any) -> Optional[Dict[str, Any]]:
    row = cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, Mapping) or hasattr(row, "keys"):
        return dict(row)
    desc = getattr(cursor, "description", None)
    if not desc:
        return None
    cols = [col[0] for col in desc]
    return dict(zip(cols, row))


@contextmanager
def _db_transaction(conn: Any) -> Iterator[Any]:
    is_sqlite = _is_sqlite_conn(conn)
    if is_sqlite:
        already_in_tx = bool(getattr(conn, "in_transaction", False))
        if not already_in_tx:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            if not already_in_tx and getattr(conn, "in_transaction", False):
                conn.execute("ROLLBACK")
            raise
        else:
            if not already_in_tx and getattr(conn, "in_transaction", False):
                conn.execute("COMMIT")
        return

    tx_cm = getattr(conn, "transaction", None)
    if callable(tx_cm):
        with tx_cm():
            yield conn
        return

    try:
        yield conn
    except BaseException:
        if hasattr(conn, "rollback"):
            conn.rollback()
        raise
    else:
        if hasattr(conn, "commit"):
            conn.commit()


@dataclass(frozen=True, slots=True)
class WaveMigration:
    """Reversible versioned DDL migration unit."""

    version: int
    name: str
    description: str
    upgrade_sql: Tuple[str, ...]
    downgrade_sql: Tuple[str, ...]

    def upgrade(self, conn: Any) -> None:
        for stmt in self.upgrade_sql:
            _execute_sql(conn, stmt)

    def downgrade(self, conn: Any) -> None:
        for stmt in self.downgrade_sql:
            _execute_sql(conn, stmt)


V001_wave_core = WaveMigration(
    version=1,
    name="V001_wave_core",
    description="Core WAVE wavelets, deltas, idempotency keys, grants, policy state, drafts, and audit log.",
    upgrade_sql=(
        """
        CREATE TABLE IF NOT EXISTS wave_wavelets (
            wavelet_uri TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            context_resource_id TEXT NOT NULL,
            audience_policy TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            current_version BIGINT NOT NULL DEFAULT 0,
            head_hash TEXT NOT NULL,
            snapshot_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_wave_wavelets_tenant
            ON wave_wavelets(tenant_id, audience_policy)
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_deltas (
            wavelet_uri TEXT NOT NULL,
            server_version BIGINT NOT NULL,
            base_version BIGINT NOT NULL,
            actor_id TEXT NOT NULL,
            actor_kind TEXT NOT NULL,
            client_op_id TEXT NOT NULL,
            payload_digest TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL,
            delta_json TEXT NOT NULL,
            server_time_iso TEXT NOT NULL,
            PRIMARY KEY (wavelet_uri, server_version),
            UNIQUE (wavelet_uri, actor_id, client_op_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_idempotency_keys (
            wavelet_uri TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            client_op_id TEXT NOT NULL,
            payload_digest TEXT NOT NULL,
            server_version BIGINT NOT NULL,
            receipt_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (wavelet_uri, actor_id, client_op_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_grants (
            grant_id TEXT PRIMARY KEY,
            principal_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            wavelet_uri TEXT NOT NULL,
            role TEXT NOT NULL,
            can_reply_inline INTEGER NOT NULL DEFAULT 0,
            resource_owner_tenant TEXT,
            delegated_by TEXT,
            granted_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL,
            revoked_at DOUBLE PRECISION,
            policy_revision BIGINT NOT NULL,
            UNIQUE (principal_id, tenant_id, wavelet_uri)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_wave_grants_principal
            ON wave_grants(principal_id, tenant_id)
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_policy_state (
            state_key TEXT PRIMARY KEY,
            policy_revision BIGINT NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_drafts (
            principal_id TEXT NOT NULL,
            wavelet_uri TEXT NOT NULL,
            anchor_key TEXT NOT NULL,
            body TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (principal_id, wavelet_uri, anchor_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_audit_log (
            audit_id BIGSERIAL PRIMARY KEY,
            event_type TEXT NOT NULL,
            principal_id TEXT,
            tenant_id TEXT,
            wavelet_uri TEXT,
            policy_revision BIGINT,
            detail_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
    ),
    downgrade_sql=(
        "DROP TABLE IF EXISTS wave_audit_log",
        "DROP TABLE IF EXISTS wave_drafts",
        "DROP TABLE IF EXISTS wave_policy_state",
        "DROP INDEX IF EXISTS idx_wave_grants_principal",
        "DROP TABLE IF EXISTS wave_grants",
        "DROP TABLE IF EXISTS wave_idempotency_keys",
        "DROP TABLE IF EXISTS wave_deltas",
        "DROP INDEX IF EXISTS idx_wave_wavelets_tenant",
        "DROP TABLE IF EXISTS wave_wavelets",
    ),
)

V002_wave_attachments_quotas = WaveMigration(
    version=2,
    name="V002_wave_attachments_quotas",
    description="WAVE attachment metadata and per-tenant storage quotas.",
    upgrade_sql=(
        """
        CREATE TABLE IF NOT EXISTS wave_attachments (
            attachment_id TEXT PRIMARY KEY,
            wavelet_uri TEXT NOT NULL,
            tenant_id TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            content_sha256 TEXT NOT NULL,
            byte_size BIGINT NOT NULL,
            content_type TEXT NOT NULL,
            storage_key TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_wave_attachments_wavelet
            ON wave_attachments(wavelet_uri)
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_tenant_quotas (
            tenant_id TEXT PRIMARY KEY,
            max_bytes BIGINT NOT NULL,
            used_bytes BIGINT NOT NULL DEFAULT 0,
            max_wavelets BIGINT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
    ),
    downgrade_sql=(
        "DROP TABLE IF EXISTS wave_tenant_quotas",
        "DROP INDEX IF EXISTS idx_wave_attachments_wavelet",
        "DROP TABLE IF EXISTS wave_attachments",
    ),
)

V003_wave_kitchen_tickets = WaveMigration(
    version=3,
    name="V003_wave_kitchen_tickets",
    description="Authoritative Kitchen directions, ticket state, idempotency keys, and chained receipts.",
    upgrade_sql=(
        """
        CREATE TABLE IF NOT EXISTS wave_kitchen_directions (
            ticket_id TEXT PRIMARY KEY,
            wavelet_uri TEXT NOT NULL,
            principal_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            direction_text TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            revision BIGINT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_kitchen_tickets (
            ticket_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            revision BIGINT NOT NULL,
            wavelet_uri TEXT,
            title TEXT NOT NULL,
            wsp15_score_json TEXT NOT NULL,
            owned_files_json TEXT NOT NULL,
            direction_principal_id TEXT,
            builder_principal_id TEXT,
            builder_agent_id TEXT,
            builder_session_id TEXT,
            claim_id TEXT,
            lease_expires_at TEXT,
            builders_json TEXT NOT NULL,
            builder_sessions_json TEXT NOT NULL,
            evidence_commit_sha TEXT,
            test_summary TEXT,
            auditor_principal_id TEXT,
            auditor_agent_id TEXT,
            auditor_session_id TEXT,
            audit_verdict TEXT,
            audit_notes TEXT,
            integration_commit_sha TEXT,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_kitchen_idempotency (
            ticket_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            command TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            receipt_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (ticket_id, idempotency_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wave_kitchen_receipts (
            seq BIGSERIAL PRIMARY KEY,
            ticket_id TEXT NOT NULL,
            command TEXT NOT NULL,
            from_status TEXT,
            to_status TEXT NOT NULL,
            revision BIGINT NOT NULL,
            actor_principal_id TEXT NOT NULL,
            actor_agent_id TEXT NOT NULL,
            actor_session_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            receipt_hash TEXT NOT NULL,
            prev_receipt_hash TEXT NOT NULL,
            receipt_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
    ),
    downgrade_sql=(
        "DROP TABLE IF EXISTS wave_kitchen_receipts",
        "DROP TABLE IF EXISTS wave_kitchen_idempotency",
        "DROP TABLE IF EXISTS wave_kitchen_tickets",
        "DROP TABLE IF EXISTS wave_kitchen_directions",
    ),
)

DEFAULT_WAVE_MIGRATIONS: Tuple[WaveMigration, ...] = (
    V001_wave_core,
    V002_wave_attachments_quotas,
    V003_wave_kitchen_tickets,
)


class WaveMigrationRunner:
    """Versioned reversible PostgreSQL DDL migration runner."""

    def __init__(
        self,
        migrations: Sequence[WaveMigration] = DEFAULT_WAVE_MIGRATIONS,
    ) -> None:
        ordered = sorted(migrations, key=lambda m: m.version)
        seen_versions = set()
        for m in ordered:
            if m.version <= 0 or m.version in seen_versions:
                raise WaveInvalidOperation(f"Invalid or duplicate migration version: {m.version}.")
            seen_versions.add(m.version)
        self.migrations: Tuple[WaveMigration, ...] = tuple(ordered)
        self.max_version: int = ordered[-1].version if ordered else 0

    def ensure_migrations_table(self, conn: Any) -> None:
        _execute_sql(
            conn,
            """
            CREATE TABLE IF NOT EXISTS wave_schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL,
                description TEXT NOT NULL
            )
            """,
        )

    def applied_migrations(self, conn: Any) -> List[Dict[str, Any]]:
        self.ensure_migrations_table(conn)
        cur = _execute_sql(
            conn,
            """
            SELECT version, applied_at, description
            FROM wave_schema_migrations
            ORDER BY version ASC
            """,
        )
        return _rows_to_dicts(cur)

    def applied_versions(self, conn: Any) -> List[int]:
        return [int(row["version"]) for row in self.applied_migrations(conn)]

    def current_version(self, conn: Any) -> int:
        versions = self.applied_versions(conn)
        return versions[-1] if versions else 0

    def upgrade(self, conn: Any, *, target_version: Optional[int] = None) -> List[str]:
        goal = self.max_version if target_version is None else int(target_version)
        if goal < 0:
            raise WaveInvalidOperation("target_version must be non-negative.")

        applied_names: List[str] = []
        with _db_transaction(conn):
            self.ensure_migrations_table(conn)
            already = set(self.applied_versions(conn))
            for migration in self.migrations:
                if migration.version > goal:
                    continue
                if migration.version in already:
                    continue
                migration.upgrade(conn)
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_schema_migrations (version, applied_at, description)
                    VALUES (%s, %s, %s)
                    """,
                    (
                        migration.version,
                        _utc_now_iso(),
                        f"{migration.name}: {migration.description}",
                    ),
                )
                applied_names.append(migration.name)
        return applied_names

    def downgrade(self, conn: Any, *, target_version: int = 0) -> List[str]:
        goal = int(target_version)
        if goal < 0:
            raise WaveInvalidOperation("target_version must be non-negative.")

        reverted_names: List[str] = []
        with _db_transaction(conn):
            self.ensure_migrations_table(conn)
            already = set(self.applied_versions(conn))
            for migration in reversed(self.migrations):
                if migration.version <= goal:
                    continue
                if migration.version not in already:
                    continue
                migration.downgrade(conn)
                _execute_sql(
                    conn,
                    "DELETE FROM wave_schema_migrations WHERE version = %s",
                    (migration.version,),
                )
                reverted_names.append(migration.name)
        return reverted_names


class PostgresWaveStore:
    """Production PostgreSQL persistence implementing WavePersistencePort and multi-worker state."""

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        connection_factory: Optional[Callable[[], Any]] = None,
        require_tls: bool = True,
        denied_prefixes: Sequence[str] = (),
        auto_migrate: bool = True,
        migration_runner: Optional[WaveMigrationRunner] = None,
        close_connections: bool = True,
    ) -> None:
        self.denied_prefixes: Tuple[str, ...] = tuple(str(p) for p in denied_prefixes if p)
        self._require_tls = bool(require_tls)
        self._close_connections = bool(close_connections)
        self._migration_runner = migration_runner or WaveMigrationRunner()
        self._lock = threading.RLock()
        self._conn_locks_guard = threading.Lock()
        self._conn_locks: Dict[int, threading.RLock] = {}
        self._closed = False
        self._dsn: Optional[str] = None
        self._psycopg: Any = None

        if dsn is None and connection_factory is None:
            raise WaveInvalidOperation("Either dsn or connection_factory must be provided.")

        if dsn is not None:
            self._dsn = validate_postgres_dsn(dsn, require_tls=self._require_tls)
            if connection_factory is None:
                psycopg_mod = _load_psycopg_module()
                self._psycopg = psycopg_mod
                validated_dsn = self._dsn
                self._connection_factory: Callable[[], Any] = lambda: psycopg_mod.connect(
                    validated_dsn
                )
            else:
                self._connection_factory = connection_factory
        else:
            assert connection_factory is not None
            self._connection_factory = connection_factory

        if auto_migrate:
            with self._open_session() as conn:
                if _is_sqlite_conn(conn):
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
                    conn.execute("PRAGMA foreign_keys=ON")
                    conn.execute("PRAGMA busy_timeout=10000")
                self._migration_runner.upgrade(conn)

    def _ensure_open(self) -> None:
        if self._closed:
            raise WaveInvalidOperation("PostgresWaveStore is closed.")

    def _get_conn_lock(self, conn: Any) -> threading.RLock:
        key = id(conn)
        with self._conn_locks_guard:
            lock = self._conn_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._conn_locks[key] = lock
            return lock

    @contextmanager
    def _open_session(self) -> Iterator[Any]:
        self._ensure_open()
        conn = self._connection_factory()
        conn_lock = self._get_conn_lock(conn)
        with conn_lock:
            if _is_sqlite_conn(conn):
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA busy_timeout=10000")
            try:
                yield conn
            finally:
                if self._close_connections and hasattr(conn, "close"):
                    conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with self._open_session() as conn:
            with _db_transaction(conn):
                yield conn

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def __enter__(self) -> "PostgresWaveStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def get_schema_version(self) -> int:
        with self._open_session() as conn:
            return self._migration_runner.current_version(conn)

    def validate_sink(self, table_or_target: str) -> str:
        """Validate an external sink/table target against configured denied_prefixes."""
        validate_storage_boundary(table_or_target, self.denied_prefixes)
        return table_or_target.strip()

    def register_external_sink(self, table_or_target: str, *, kind: str = "external_sink") -> str:
        """Validate and audit an external sink target before any write or read."""
        cleaned = self.validate_sink(table_or_target)
        self.append_audit_log(
            event_type="SINK_VALIDATED",
            detail={"target": cleaned, "kind": kind},
        )
        return cleaned

    def ensure_wavelet(self, name: WaveletName) -> HashedVersion:
        now = _utc_now_iso()
        init_hash = genesis_hash(name.uri)
        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            _execute_sql(
                conn,
                """
                INSERT INTO wave_wavelets (
                    wavelet_uri, tenant_id, context_resource_id, audience_policy,
                    thread_id, current_version, head_hash, snapshot_json,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, 0, %s, NULL, %s, %s)
                ON CONFLICT (wavelet_uri) DO NOTHING
                """,
                (
                    name.uri,
                    name.tenant_id,
                    name.context_resource_id,
                    name.audience_policy,
                    name.thread_id,
                    init_hash,
                    now,
                    now,
                ),
            )
            select_sql = "SELECT current_version, head_hash FROM wave_wavelets WHERE wavelet_uri = %s"
            if not is_sqlite:
                select_sql += " FOR UPDATE"
            cur = _execute_sql(conn, select_sql, (name.uri,))
            row = _row_to_dict(cur)
            assert row is not None
            return HashedVersion(
                version=int(row["current_version"]),
                history_hash=str(row["head_hash"]),
            )

    def get_head_version(self, wavelet_uri: str) -> Optional[HashedVersion]:
        WaveletName.from_uri(wavelet_uri)
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                "SELECT current_version, head_hash FROM wave_wavelets WHERE wavelet_uri = %s",
                (wavelet_uri,),
            )
            row = _row_to_dict(cur)
            if row is None:
                return None
            return HashedVersion(
                version=int(row["current_version"]),
                history_hash=str(row["head_hash"]),
            )

    def get_idempotency_receipt(
        self,
        *,
        wavelet_uri: str,
        actor_id: str,
        client_op_id: str,
        payload_digest: str,
    ) -> Optional[Dict[str, Any]]:
        WaveletName.from_uri(wavelet_uri)
        _validate_actor(actor_id)
        _validate_client_op_id(client_op_id)
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT payload_digest, receipt_json
                FROM wave_idempotency_keys
                WHERE wavelet_uri = %s AND actor_id = %s AND client_op_id = %s
                """,
                (wavelet_uri, actor_id, client_op_id),
            )
            row = _row_to_dict(cur)
            if row is None:
                return None
            if str(row["payload_digest"]) != payload_digest:
                raise WaveIdempotencyConflict(
                    "Idempotency key reused with a differing payload digest."
                )
            return json.loads(str(row["receipt_json"]))

    def append_delta_record(
        self,
        *,
        wavelet_uri: str,
        actor_id: str,
        client_op_id: str,
        payload_digest: str,
        delta_record: Mapping[str, Any],
        snapshot_record: Mapping[str, Any],
    ) -> Dict[str, Any]:
        name = WaveletName.from_uri(wavelet_uri)
        _validate_actor(actor_id)
        _validate_client_op_id(client_op_id)
        if not isinstance(payload_digest, str) or not payload_digest:
            raise WaveInvalidOperation("payload_digest must be a non-empty string.")
        assert_no_prototype_keys(delta_record)
        assert_no_prototype_keys(snapshot_record)

        now = _utc_now_iso()
        init_hash = genesis_hash(wavelet_uri)

        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            idem_cur = _execute_sql(
                conn,
                """
                SELECT payload_digest, receipt_json
                FROM wave_idempotency_keys
                WHERE wavelet_uri = %s AND actor_id = %s AND client_op_id = %s
                """,
                (wavelet_uri, actor_id, client_op_id),
            )
            idem = _row_to_dict(idem_cur)
            if idem is not None:
                if str(idem["payload_digest"]) != payload_digest:
                    raise WaveIdempotencyConflict(
                        "Idempotency key reused with a differing payload digest."
                    )
                return json.loads(str(idem["receipt_json"]))

            _execute_sql(
                conn,
                """
                INSERT INTO wave_wavelets (
                    wavelet_uri, tenant_id, context_resource_id, audience_policy,
                    thread_id, current_version, head_hash, snapshot_json,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, 0, %s, NULL, %s, %s)
                ON CONFLICT (wavelet_uri) DO NOTHING
                """,
                (
                    name.uri,
                    name.tenant_id,
                    name.context_resource_id,
                    name.audience_policy,
                    name.thread_id,
                    init_hash,
                    now,
                    now,
                ),
            )

            lock_sql = "SELECT current_version, head_hash FROM wave_wavelets WHERE wavelet_uri = %s"
            if not is_sqlite:
                lock_sql += " FOR UPDATE"
            wrow = _row_to_dict(_execute_sql(conn, lock_sql, (wavelet_uri,)))
            assert wrow is not None
            prev_version = int(wrow["current_version"])
            prev_hash = str(wrow["head_hash"])

            expected_version = prev_version + 1
            raw_sv = delta_record.get("server_version")
            if raw_sv is not None:
                if type(raw_sv) is not int or raw_sv != expected_version:
                    raise WaveVersionConflict(
                        f"Expected server_version {expected_version}, got {raw_sv!r}."
                    )
                server_version = raw_sv
            else:
                server_version = expected_version

            raw_snap_ver = snapshot_record.get("version")
            if raw_snap_ver is not None and (
                type(raw_snap_ver) is not int or raw_snap_ver != server_version
            ):
                raise WaveVersionConflict(
                    f"Snapshot version {raw_snap_ver!r} does not match server_version {server_version}."
                )

            base_version = delta_record.get("base_version", prev_version)
            if (
                type(base_version) is not int
                or base_version < 0
                or base_version > prev_version
                or (prev_version - base_version) > MAX_OT_LAG
            ):
                raise WaveVersionConflict(
                    f"base_version {base_version!r} out of bounds for current_version {prev_version}."
                )

            given_prev_hash = delta_record.get("prev_hash")
            if given_prev_hash is not None and given_prev_hash != prev_hash:
                raise WaveVersionConflict("Previous history_hash mismatch.")

            snap_hash = snapshot_record.get("history_hash")
            delta_hash = delta_record.get("entry_hash")
            if snap_hash is not None and delta_hash is not None and snap_hash != delta_hash:
                raise WaveVersionConflict("Snapshot history_hash conflicts with delta entry_hash.")

            candidate_hash = snap_hash or delta_hash
            if candidate_hash is not None:
                if not isinstance(candidate_hash, str) or not HEX_REVISION_RE.match(candidate_hash):
                    raise WaveInvalidOperation("Invalid history_hash format.")
                entry_hash = candidate_hash
            else:
                post_state_digest = sha256_hex(canonical_json(snapshot_record))
                entry_hash = compute_step_hash(
                    prev_hash,
                    wavelet_uri,
                    server_version,
                    actor_id,
                    client_op_id,
                    base_version,
                    delta_record.get("ops", ()),
                    post_state_digest,
                )

            server_time_iso = str(delta_record.get("server_time_iso") or now)
            actor_kind = str(delta_record.get("actor_kind") or "human")

            stored_delta = dict(delta_record)
            stored_delta.update(
                {
                    "wavelet_uri": wavelet_uri,
                    "server_version": server_version,
                    "base_version": base_version,
                    "actor_id": actor_id,
                    "actor_kind": actor_kind,
                    "client_op_id": client_op_id,
                    "payload_digest": payload_digest,
                    "prev_hash": prev_hash,
                    "entry_hash": entry_hash,
                    "history_hash": entry_hash,
                    "server_time_iso": server_time_iso,
                }
            )
            stored_snapshot = dict(snapshot_record)
            stored_snapshot["version"] = server_version
            stored_snapshot["history_hash"] = entry_hash

            _execute_sql(
                conn,
                """
                INSERT INTO wave_deltas (
                    wavelet_uri, server_version, base_version, actor_id, actor_kind,
                    client_op_id, payload_digest, prev_hash, entry_hash,
                    delta_json, server_time_iso
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    wavelet_uri,
                    server_version,
                    base_version,
                    actor_id,
                    actor_kind,
                    client_op_id,
                    payload_digest,
                    prev_hash,
                    entry_hash,
                    canonical_json(stored_delta),
                    server_time_iso,
                ),
            )

            _execute_sql(
                conn,
                """
                UPDATE wave_wavelets
                SET current_version = %s, head_hash = %s, snapshot_json = %s, updated_at = %s
                WHERE wavelet_uri = %s
                """,
                (
                    server_version,
                    entry_hash,
                    canonical_json(stored_snapshot),
                    server_time_iso,
                    wavelet_uri,
                ),
            )

            receipt: Dict[str, Any] = {
                "wavelet_uri": wavelet_uri,
                "server_version": server_version,
                "base_version": base_version,
                "actor_id": actor_id,
                "client_op_id": client_op_id,
                "payload_digest": payload_digest,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
                "history_hash": entry_hash,
                "server_time_iso": server_time_iso,
                "applied": True,
            }

            _execute_sql(
                conn,
                """
                INSERT INTO wave_idempotency_keys (
                    wavelet_uri, actor_id, client_op_id, payload_digest,
                    server_version, receipt_json, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    wavelet_uri,
                    actor_id,
                    client_op_id,
                    payload_digest,
                    server_version,
                    canonical_json(receipt),
                    server_time_iso,
                ),
            )

            _execute_sql(
                conn,
                """
                INSERT INTO wave_audit_log (
                    event_type, principal_id, tenant_id, wavelet_uri,
                    policy_revision, detail_json, created_at
                ) VALUES (%s, %s, %s, %s, NULL, %s, %s)
                """,
                (
                    "DELTA_COMMITTED",
                    actor_id,
                    name.tenant_id,
                    wavelet_uri,
                    canonical_json(
                        {
                            "server_version": server_version,
                            "client_op_id": client_op_id,
                            "entry_hash": entry_hash,
                        }
                    ),
                    server_time_iso,
                ),
            )
            return receipt

    def load_deltas(self, wavelet_uri: str, *, since_version: int = 0) -> List[Dict[str, Any]]:
        WaveletName.from_uri(wavelet_uri)
        if type(since_version) is not int or since_version < 0:
            raise WaveInvalidOperation("since_version must be a non-negative integer.")
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT delta_json
                FROM wave_deltas
                WHERE wavelet_uri = %s AND server_version > %s
                ORDER BY server_version ASC
                """,
                (wavelet_uri, since_version),
            )
            return [json.loads(str(r["delta_json"])) for r in _rows_to_dicts(cur)]

    def load_snapshot(self, wavelet_uri: str) -> Optional[Dict[str, Any]]:
        WaveletName.from_uri(wavelet_uri)
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                "SELECT snapshot_json FROM wave_wavelets WHERE wavelet_uri = %s",
                (wavelet_uri,),
            )
            row = _row_to_dict(cur)
            if row is None or row["snapshot_json"] is None:
                return None
            return json.loads(str(row["snapshot_json"]))

    def save_draft(
        self,
        *,
        principal_id: str,
        wavelet_uri: str,
        anchor_key: str,
        body: str,
    ) -> Dict[str, Any]:
        _validate_actor(principal_id)
        WaveletName.from_uri(wavelet_uri)
        clean_anchor = _validate_anchor_key(anchor_key)
        clean_body = normalize_nfc_text(
            body,
            max_len=MAX_DRAFT_CHARS,
            allow_newlines=True,
            allow_empty=True,
        )
        now = _utc_now_iso()
        with self._transaction() as conn:
            _execute_sql(
                conn,
                """
                INSERT INTO wave_drafts (principal_id, wavelet_uri, anchor_key, body, updated_at)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (principal_id, wavelet_uri, anchor_key)
                DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at
                """,
                (principal_id, wavelet_uri, clean_anchor, clean_body, now),
            )
        return {
            "saved": True,
            "sent": False,
            "principal_id": principal_id,
            "wavelet_uri": wavelet_uri,
            "anchor_key": clean_anchor,
            "chars": len(clean_body),
            "updated_at": now,
        }

    def read_draft(
        self,
        *,
        principal_id: str,
        wavelet_uri: str,
        anchor_key: str,
    ) -> str:
        _validate_actor(principal_id)
        WaveletName.from_uri(wavelet_uri)
        clean_anchor = _validate_anchor_key(anchor_key)
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT body
                FROM wave_drafts
                WHERE principal_id = %s AND wavelet_uri = %s AND anchor_key = %s
                """,
                (principal_id, wavelet_uri, clean_anchor),
            )
            row = _row_to_dict(cur)
            return str(row["body"]) if row is not None else ""

    def clear_drafts(self, *, principal_id: str, wavelet_uri: Optional[str] = None) -> None:
        _validate_actor(principal_id)
        if wavelet_uri is not None:
            WaveletName.from_uri(wavelet_uri)
        with self._transaction() as conn:
            if wavelet_uri is not None:
                _execute_sql(
                    conn,
                    "DELETE FROM wave_drafts WHERE principal_id = %s AND wavelet_uri = %s",
                    (principal_id, wavelet_uri),
                )
            else:
                _execute_sql(
                    conn,
                    "DELETE FROM wave_drafts WHERE principal_id = %s",
                    (principal_id,),
                )

    def list_wavelets_for_tenant(self, tenant_id: str) -> List[Dict[str, Any]]:
        _validate_tenant(tenant_id)
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT wavelet_uri, tenant_id, context_resource_id, audience_policy,
                       thread_id, current_version, head_hash AS history_hash,
                       created_at, updated_at
                FROM wave_wavelets
                WHERE tenant_id = %s
                ORDER BY wavelet_uri ASC
                """,
                (tenant_id,),
            )
            return _rows_to_dicts(cur)

    def search_blips_in_wavelets(
        self,
        allowed_uris: Sequence[str],
        query: str,
    ) -> List[Dict[str, Any]]:
        normalized_query = normalize_nfc_text(
            query,
            max_len=256,
            allow_newlines=False,
            allow_empty=True,
        )
        needle = normalized_query.strip().lower()
        if not needle or not allowed_uris:
            return []

        deduped_uris: List[str] = []
        seen = set()
        for uri in allowed_uris:
            WaveletName.from_uri(uri)
            if uri not in seen:
                seen.add(uri)
                deduped_uris.append(uri)

        placeholders = ", ".join("%s" for _ in deduped_uris)
        sql = (
            f"SELECT wavelet_uri, snapshot_json FROM wave_wavelets "
            f"WHERE wavelet_uri IN ({placeholders}) AND snapshot_json IS NOT NULL "
            f"ORDER BY wavelet_uri ASC"
        )
        with self._open_session() as conn:
            rows = _rows_to_dicts(_execute_sql(conn, sql, tuple(deduped_uris)))

        hits: List[Dict[str, Any]] = []
        for row in rows:
            uri = str(row["wavelet_uri"])
            snapshot = json.loads(str(row["snapshot_json"]))
            blips = snapshot.get("blips")
            if not isinstance(blips, Mapping):
                continue
            for blip_id in sorted(blips.keys()):
                blip = blips[blip_id]
                if not isinstance(blip, Mapping):
                    continue
                body_text = str(
                    blip.get("body")
                    or blip.get("content")
                    or blip.get("text")
                    or ""
                )
                title_text = str(blip.get("title") or "")
                author_id = str(blip.get("author_id") or "")
                haystack = f"{blip_id}\n{author_id}\n{title_text}\n{body_text}".lower()
                if needle in haystack:
                    hits.append(
                        {
                            "wavelet_uri": uri,
                            "blip_id": str(blip_id),
                            "author_id": author_id or None,
                            "thread_id": blip.get("thread_id"),
                            "snippet": body_text[:160],
                        }
                    )
        return hits

    # --- Multi-worker Authoritative Grants, Policy Revision & Audit ---

    def current_policy_revision(self) -> int:
        with self._open_session() as conn:
            row = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT COALESCE(MAX(rev), 0) AS max_rev
                    FROM (
                        SELECT policy_revision AS rev FROM wave_policy_state WHERE state_key = 'global'
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_grants
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_audit_log
                    ) AS rev_sources
                    """,
                )
            )
            return int(row["max_rev"] or 0) if row is not None else 0

    def next_policy_revision(self) -> int:
        now = _utc_now_iso()
        with self._transaction() as conn:
            seed_row = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT COALESCE(MAX(rev), 0) AS max_rev
                    FROM (
                        SELECT policy_revision AS rev FROM wave_policy_state WHERE state_key = 'global'
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_grants
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_audit_log
                    ) AS rev_sources
                    """,
                )
            )
            baseline = int(seed_row["max_rev"] or 0) if seed_row is not None else 0
            cur = _execute_sql(
                conn,
                """
                INSERT INTO wave_policy_state (state_key, policy_revision, updated_at)
                VALUES ('global', %s, %s)
                ON CONFLICT (state_key)
                DO UPDATE SET
                    policy_revision = CASE
                        WHEN wave_policy_state.policy_revision < %s THEN %s
                        ELSE wave_policy_state.policy_revision + 1
                    END,
                    updated_at = excluded.updated_at
                RETURNING policy_revision
                """,
                (baseline + 1, now, baseline, baseline + 1),
            )
            row = _row_to_dict(cur)
            assert row is not None
            return int(row["policy_revision"])

    def _sync_policy_revision_tx(self, conn: Any, revision: int, now_iso: str) -> None:
        _execute_sql(
            conn,
            """
            INSERT INTO wave_policy_state (state_key, policy_revision, updated_at)
            VALUES ('global', %s, %s)
            ON CONFLICT (state_key)
            DO UPDATE SET
                policy_revision = CASE
                    WHEN wave_policy_state.policy_revision < excluded.policy_revision
                    THEN excluded.policy_revision
                    ELSE wave_policy_state.policy_revision
                END,
                updated_at = excluded.updated_at
            """,
            (int(revision), now_iso),
        )

    def upsert_grant(self, grant_record: Mapping[str, Any]) -> None:
        rev = int(grant_record["policy_revision"])
        now = _utc_now_iso()
        with self._transaction() as conn:
            _execute_sql(
                conn,
                """
                INSERT INTO wave_grants (
                    grant_id, principal_id, tenant_id, wavelet_uri, role,
                    can_reply_inline, resource_owner_tenant, delegated_by,
                    granted_at, expires_at, revoked_at, policy_revision
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, %s)
                ON CONFLICT (principal_id, tenant_id, wavelet_uri)
                DO UPDATE SET
                    grant_id = excluded.grant_id,
                    role = excluded.role,
                    can_reply_inline = excluded.can_reply_inline,
                    resource_owner_tenant = excluded.resource_owner_tenant,
                    delegated_by = excluded.delegated_by,
                    granted_at = excluded.granted_at,
                    expires_at = excluded.expires_at,
                    revoked_at = NULL,
                    policy_revision = excluded.policy_revision
                """,
                (
                    str(grant_record["grant_id"]),
                    str(grant_record["principal_id"]),
                    str(grant_record["tenant_id"]),
                    str(grant_record["wavelet_uri"]),
                    str(grant_record["role"]),
                    1 if grant_record.get("can_reply_inline") else 0,
                    grant_record.get("resource_owner_tenant"),
                    grant_record.get("delegated_by"),
                    float(grant_record["granted_at"]),
                    float(grant_record["expires_at"]),
                    rev,
                ),
            )
            self._sync_policy_revision_tx(conn, rev, now)

    def mark_grants_revoked(
        self,
        *,
        principal_id: str,
        tenant_id: Optional[str],
        wavelet_uri: Optional[str],
        revoked_at: float,
        policy_revision: int,
    ) -> int:
        clauses = ["principal_id = %s"]
        params: List[Any] = [principal_id]
        if tenant_id is not None:
            clauses.append("tenant_id = %s")
            params.append(tenant_id)
        if wavelet_uri is not None:
            clauses.append("wavelet_uri = %s")
            params.append(wavelet_uri)
        where_sql = " AND ".join(clauses)
        now = _utc_now_iso()

        with self._transaction() as conn:
            cur = _execute_sql(
                conn,
                f"""
                UPDATE wave_grants
                SET revoked_at = %s, policy_revision = %s
                WHERE {where_sql} AND revoked_at IS NULL
                """,
                (float(revoked_at), int(policy_revision), *params),
            )
            self._sync_policy_revision_tx(conn, int(policy_revision), now)
            return int(getattr(cur, "rowcount", 0) or 0)

    def load_grants(self) -> Tuple[List[Dict[str, Any]], int]:
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT grant_id, principal_id, tenant_id, wavelet_uri, role,
                       can_reply_inline, resource_owner_tenant, delegated_by,
                       granted_at, expires_at, revoked_at, policy_revision
                FROM wave_grants
                ORDER BY policy_revision ASC, grant_id ASC
                """,
            )
            rows = _rows_to_dicts(cur)
            rev_row = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT COALESCE(MAX(rev), 0) AS max_rev
                    FROM (
                        SELECT policy_revision AS rev FROM wave_policy_state WHERE state_key = 'global'
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_grants
                        UNION ALL
                        SELECT MAX(policy_revision) AS rev FROM wave_audit_log
                    ) AS rev_sources
                    """,
                )
            )
            grants: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["can_reply_inline"] = bool(d["can_reply_inline"])
                grants.append(d)
            max_rev = int(rev_row["max_rev"] or 0) if rev_row is not None else 0
            return grants, max_rev

    def append_audit_log(
        self,
        *,
        event_type: str,
        principal_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        wavelet_uri: Optional[str] = None,
        policy_revision: Optional[int] = None,
        detail: Mapping[str, Any] | Sequence[Any] = (),
    ) -> None:
        detail_obj: Any = dict(detail) if isinstance(detail, Mapping) else list(detail)
        assert_no_prototype_keys(detail_obj)
        now = _utc_now_iso()
        with self._transaction() as conn:
            _execute_sql(
                conn,
                """
                INSERT INTO wave_audit_log (
                    event_type, principal_id, tenant_id, wavelet_uri,
                    policy_revision, detail_json, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(event_type),
                    principal_id,
                    tenant_id,
                    wavelet_uri,
                    policy_revision,
                    canonical_json(detail_obj),
                    now,
                ),
            )
            if policy_revision is not None:
                self._sync_policy_revision_tx(conn, int(policy_revision), now)

    def list_audit_log(self, *, limit: int = 100) -> List[Dict[str, Any]]:
        if type(limit) is not int or limit <= 0:
            raise WaveInvalidOperation("limit must be a positive integer.")
        with self._open_session() as conn:
            cur = _execute_sql(
                conn,
                """
                SELECT audit_id, event_type, principal_id, tenant_id, wavelet_uri,
                       policy_revision, detail_json, created_at
                FROM wave_audit_log
                ORDER BY audit_id ASC
                LIMIT %s
                """,
                (limit,),
            )
            out: List[Dict[str, Any]] = []
            for r in _rows_to_dicts(cur):
                d = dict(r)
                d["detail"] = json.loads(str(d.pop("detail_json")))
                out.append(d)
            return out

    # --- Kitchen Ticket Table Operations ---

    @staticmethod
    def _decode_ticket_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "ticket_id": str(row["ticket_id"]),
            "status": str(row["status"]),
            "revision": int(row["revision"]),
            "wavelet_uri": row["wavelet_uri"],
            "title": str(row["title"]),
            "wsp15_score": json.loads(str(row["wsp15_score_json"])),
            "owned_files": json.loads(str(row["owned_files_json"])),
            "direction_principal_id": row["direction_principal_id"],
            "builder_principal_id": row["builder_principal_id"],
            "builder_agent_id": row["builder_agent_id"],
            "builder_session_id": row["builder_session_id"],
            "claim_id": row["claim_id"],
            "lease_expires_at": row["lease_expires_at"],
            "builders": json.loads(str(row["builders_json"])),
            "builder_sessions": json.loads(str(row["builder_sessions_json"])),
            "evidence_commit_sha": row["evidence_commit_sha"],
            "test_summary": row["test_summary"],
            "auditor_principal_id": row["auditor_principal_id"],
            "auditor_agent_id": row["auditor_agent_id"],
            "auditor_session_id": row["auditor_session_id"],
            "audit_verdict": row["audit_verdict"],
            "audit_notes": row["audit_notes"],
            "integration_commit_sha": row["integration_commit_sha"],
            "metadata": json.loads(str(row["metadata_json"])),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def ensure_kitchen_direction(
        self,
        *,
        ticket_id: str,
        wavelet_uri: str,
        principal_id: str,
        agent_id: str = "agent_0102",
        session_id: str = "session-1",
        direction_text: str,
        metadata: Optional[Mapping[str, Any]] = None,
        idempotency_key: str = "",
    ) -> Dict[str, Any]:
        clean_id = _validate_ticket_id(ticket_id)
        clean_uri = WaveletName.from_uri(wavelet_uri).uri
        clean_principal = _validate_actor(principal_id)
        clean_agent = _validate_actor(agent_id)
        clean_session = _validate_idempotency_key(session_id, "session_id")
        clean_text = normalize_nfc_text(
            direction_text, max_len=MAX_OP_CHARS, allow_newlines=True
        )
        if metadata is None:
            meta_obj: Dict[str, Any] = {}
        elif isinstance(metadata, Mapping):
            meta_obj = dict(metadata)
            assert_no_prototype_keys(meta_obj)
        else:
            raise WaveInvalidOperation("metadata must be a mapping or None.")

        clean_idem: Optional[str] = None
        if idempotency_key:
            clean_idem = _validate_idempotency_key(idempotency_key)
        elif not isinstance(idempotency_key, str):
            raise WaveInvalidOperation("Invalid idempotency_key.")

        payload_hash = sha256_hex(
            canonical_json(
                {
                    "command": "create_direction",
                    "ticket_id": clean_id,
                    "wavelet_uri": clean_uri,
                    "principal_id": clean_principal,
                    "agent_id": clean_agent,
                    "session_id": clean_session,
                    "direction_text": clean_text,
                    "metadata": meta_obj,
                }
            )
        )
        now_iso = _utc_now_iso()

        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            if clean_idem is not None:
                idem_row = _row_to_dict(
                    _execute_sql(
                        conn,
                        """
                        SELECT payload_hash, receipt_json
                        FROM wave_kitchen_idempotency
                        WHERE ticket_id = %s AND idempotency_key = %s
                        """,
                        (clean_id, clean_idem),
                    )
                )
                if idem_row is not None:
                    if str(idem_row["payload_hash"]) == payload_hash:
                        return json.loads(str(idem_row["receipt_json"]))
                    raise WaveIdempotencyConflict(
                        f"Idempotency key {clean_idem!r} already committed with different payload."
                    )

            dir_sql = "SELECT ticket_id FROM wave_kitchen_directions WHERE ticket_id = %s"
            tkt_sql = "SELECT ticket_id FROM wave_kitchen_tickets WHERE ticket_id = %s"
            if not is_sqlite:
                dir_sql += " FOR UPDATE"
                tkt_sql += " FOR UPDATE"
            if _row_to_dict(_execute_sql(conn, dir_sql, (clean_id,))) is not None:
                raise WaveVersionConflict(
                    f"Direction already exists for ticket {clean_id!r}."
                )
            if _row_to_dict(_execute_sql(conn, tkt_sql, (clean_id,))) is not None:
                raise WaveVersionConflict(
                    f"Ticket {clean_id!r} already exists."
                )

            _execute_sql(
                conn,
                """
                INSERT INTO wave_kitchen_directions (
                    ticket_id, wavelet_uri, principal_id, agent_id, session_id,
                    direction_text, metadata_json, revision, created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)
                """,
                (
                    clean_id,
                    clean_uri,
                    clean_principal,
                    clean_agent,
                    clean_session,
                    clean_text,
                    canonical_json(meta_obj),
                    now_iso,
                    now_iso,
                ),
            )

            record: Dict[str, Any] = {
                "ticket_id": clean_id,
                "wavelet_uri": clean_uri,
                "principal_id": clean_principal,
                "agent_id": clean_agent,
                "session_id": clean_session,
                "direction_text": clean_text,
                "metadata": meta_obj,
                "revision": 1,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            if clean_idem is not None:
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_kitchen_idempotency (
                        ticket_id, idempotency_key, command, payload_hash, receipt_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        clean_id,
                        clean_idem,
                        "create_direction",
                        payload_hash,
                        canonical_json(record),
                        now_iso,
                    ),
                )

            _execute_sql(
                conn,
                """
                INSERT INTO wave_audit_log (
                    event_type, principal_id, tenant_id, wavelet_uri,
                    policy_revision, detail_json, created_at
                ) VALUES (%s, %s, %s, %s, NULL, %s, %s)
                """,
                (
                    "KITCHEN_DIRECTION_CREATED",
                    clean_principal,
                    WaveletName.from_uri(clean_uri).tenant_id,
                    clean_uri,
                    canonical_json(
                        {
                            "ticket_id": clean_id,
                            "agent_id": clean_agent,
                            "session_id": clean_session,
                            "revision": 1,
                        }
                    ),
                    now_iso,
                ),
            )
            return record

    def get_kitchen_direction(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        clean_id = _validate_ticket_id(ticket_id)
        with self._open_session() as conn:
            row = _row_to_dict(
                _execute_sql(
                    conn,
                    "SELECT * FROM wave_kitchen_directions WHERE ticket_id = %s",
                    (clean_id,),
                )
            )
            if row is None:
                return None
            return {
                "ticket_id": str(row["ticket_id"]),
                "wavelet_uri": str(row["wavelet_uri"]),
                "principal_id": str(row["principal_id"]),
                "agent_id": str(row["agent_id"]),
                "session_id": str(row["session_id"]),
                "direction_text": str(row["direction_text"]),
                "metadata": json.loads(str(row["metadata_json"])),
                "revision": int(row["revision"]),
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
            }

    def ensure_kitchen_ticket(
        self,
        *,
        ticket_id: str,
        title: str,
        wavelet_uri: Optional[str] = None,
        wsp15_score: Mapping[str, int] | int | None = None,
        owned_files: Sequence[str] = (),
        direction_principal_id: Optional[str] = None,
        metadata: Mapping[str, Any] = (),
        initial_status: str = "READY",
        idempotency_key: Optional[str] = None,
        actor_principal_id: Optional[str] = None,
        actor_agent_id: str = "agent_0102",
        actor_session_id: str = "session-1",
    ) -> Dict[str, Any]:
        clean_id = _validate_ticket_id(ticket_id)
        clean_title = normalize_nfc_text(title, max_len=240, allow_newlines=False)
        if initial_status not in KITCHEN_STATES:
            raise WaveInvalidOperation(f"Invalid initial_status: {initial_status!r}.")
        clean_uri: Optional[str] = None
        if wavelet_uri is not None:
            clean_uri = WaveletName.from_uri(wavelet_uri).uri
        if direction_principal_id is not None:
            _validate_actor(direction_principal_id)

        score_obj = _validate_wsp15_score(wsp15_score)
        clean_files = list(_validate_owned_files(owned_files))
        meta_obj = dict(metadata) if isinstance(metadata, Mapping) else {}
        assert_no_prototype_keys(meta_obj)

        clean_idem: Optional[str] = None
        if idempotency_key is not None:
            clean_idem = _validate_idempotency_key(idempotency_key)
        clean_principal = (
            _validate_actor(actor_principal_id)
            if actor_principal_id is not None
            else (direction_principal_id or "system")
        )
        clean_agent = _validate_actor(actor_agent_id)
        clean_session = _validate_idempotency_key(actor_session_id, "actor_session_id")

        payload_hash = sha256_hex(
            canonical_json(
                {
                    "command": "create_ticket",
                    "ticket_id": clean_id,
                    "title": clean_title,
                    "wavelet_uri": clean_uri,
                    "wsp15_score": score_obj,
                    "owned_files": clean_files,
                    "direction_principal_id": direction_principal_id,
                    "metadata": meta_obj,
                    "initial_status": initial_status,
                    "actor_principal_id": clean_principal,
                    "actor_agent_id": clean_agent,
                    "actor_session_id": clean_session,
                }
            )
        )
        now = _utc_now_iso()

        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            if clean_idem is not None:
                idem_row = _row_to_dict(
                    _execute_sql(
                        conn,
                        """
                        SELECT payload_hash, receipt_json
                        FROM wave_kitchen_idempotency
                        WHERE ticket_id = %s AND idempotency_key = %s
                        """,
                        (clean_id, clean_idem),
                    )
                )
                if idem_row is not None:
                    if str(idem_row["payload_hash"]) == payload_hash:
                        return json.loads(str(idem_row["receipt_json"]))
                    raise WaveIdempotencyConflict(
                        f"Idempotency key {clean_idem!r} already committed with different payload."
                    )

            existing_sql = "SELECT * FROM wave_kitchen_tickets WHERE ticket_id = %s"
            if not is_sqlite:
                existing_sql += " FOR UPDATE"
            existing_row = _row_to_dict(_execute_sql(conn, existing_sql, (clean_id,)))
            if existing_row is not None:
                if clean_idem is not None:
                    raise WaveVersionConflict(
                        f"Ticket {clean_id!r} already exists with a different idempotency key."
                    )
                return self._decode_ticket_row(existing_row)

            dir_row = _row_to_dict(
                _execute_sql(
                    conn,
                    "SELECT wavelet_uri, principal_id FROM wave_kitchen_directions WHERE ticket_id = %s",
                    (clean_id,),
                )
            )
            effective_uri = clean_uri
            effective_dir_principal = direction_principal_id
            if dir_row is not None:
                dir_uri = str(dir_row["wavelet_uri"])
                if effective_uri is not None and effective_uri != dir_uri:
                    raise WaveInvalidOperation(
                        "Ticket wavelet_uri conflicts with recorded direction."
                    )
                if effective_uri is None:
                    effective_uri = dir_uri
                if effective_dir_principal is None:
                    effective_dir_principal = str(dir_row["principal_id"])

            _execute_sql(
                conn,
                """
                INSERT INTO wave_kitchen_tickets (
                    ticket_id, status, revision, wavelet_uri, title,
                    wsp15_score_json, owned_files_json, direction_principal_id,
                    builders_json, builder_sessions_json, metadata_json,
                    created_at, updated_at
                ) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, '[]', '[]', %s, %s, %s)
                """,
                (
                    clean_id,
                    initial_status,
                    effective_uri,
                    clean_title,
                    canonical_json(score_obj),
                    canonical_json(clean_files),
                    effective_dir_principal,
                    canonical_json(meta_obj),
                    now,
                    now,
                ),
            )

            created_row = _row_to_dict(
                _execute_sql(
                    conn,
                    "SELECT * FROM wave_kitchen_tickets WHERE ticket_id = %s",
                    (clean_id,),
                )
            )
            assert created_row is not None
            decoded = self._decode_ticket_row(created_row)

            last_receipt = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT receipt_hash
                    FROM wave_kitchen_receipts
                    WHERE ticket_id = %s
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (clean_id,),
                )
            )
            prev_hash = (
                str(last_receipt["receipt_hash"])
                if last_receipt is not None
                else sha256_hex(f"wave.v1:kitchen:genesis:{clean_id}")
            )
            receipt_idem = clean_idem or f"create-{clean_id}"
            receipt_core: Dict[str, Any] = {
                **decoded,
                "command": "create_ticket",
                "from_status": None,
                "to_status": initial_status,
                "actor_principal_id": clean_principal,
                "actor_agent_id": clean_agent,
                "actor_session_id": clean_session,
                "idempotency_key": receipt_idem,
                "recorded_at": now,
            }
            receipt_hash = sha256_hex(
                canonical_json(
                    {
                        "prev_receipt_hash": prev_hash,
                        "receipt": receipt_core,
                        "payload_hash": payload_hash,
                    }
                )
            )
            receipt_core["receipt_hash"] = receipt_hash
            receipt_core["prev_receipt_hash"] = prev_hash
            receipt_json = canonical_json(receipt_core)

            _execute_sql(
                conn,
                """
                INSERT INTO wave_kitchen_receipts (
                    ticket_id, command, from_status, to_status, revision,
                    actor_principal_id, actor_agent_id, actor_session_id,
                    idempotency_key, payload_hash, receipt_hash, prev_receipt_hash,
                    receipt_json, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    clean_id,
                    "create_ticket",
                    None,
                    initial_status,
                    1,
                    clean_principal,
                    clean_agent,
                    clean_session,
                    receipt_idem,
                    payload_hash,
                    receipt_hash,
                    prev_hash,
                    receipt_json,
                    now,
                ),
            )
            if clean_idem is not None:
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_kitchen_idempotency (
                        ticket_id, idempotency_key, command, payload_hash, receipt_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (clean_id, clean_idem, "create_ticket", payload_hash, receipt_json, now),
                )
            return receipt_core

    def get_kitchen_ticket(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        clean_id = _validate_ticket_id(ticket_id)
        with self._open_session() as conn:
            row = _row_to_dict(
                _execute_sql(
                    conn,
                    "SELECT * FROM wave_kitchen_tickets WHERE ticket_id = %s",
                    (clean_id,),
                )
            )
            return self._decode_ticket_row(row) if row is not None else None

    def transition_kitchen_ticket(
        self,
        *,
        ticket_id: str,
        to_status: str,
        expected_revision: int,
        idempotency_key: str,
        actor_principal_id: str,
        actor_agent_id: str = "agent_0102",
        actor_session_id: str = "session-1",
        payload: Mapping[str, Any] = (),
    ) -> Dict[str, Any]:
        clean_id = _validate_ticket_id(ticket_id)
        if not isinstance(to_status, str) or to_status not in KITCHEN_STATES:
            raise WaveInvalidOperation(f"Unsupported Kitchen status: {to_status!r}.")
        if type(expected_revision) is not int or expected_revision < 0:
            raise WaveInvalidOperation("expected_revision must be a non-negative integer.")
        clean_idem = _validate_idempotency_key(idempotency_key)
        clean_principal = _validate_actor(actor_principal_id)
        clean_agent = _validate_actor(actor_agent_id)
        clean_session = _validate_idempotency_key(actor_session_id, "actor_session_id")
        clean_payload = dict(payload) if isinstance(payload, Mapping) else {}
        assert_no_prototype_keys(clean_payload)

        payload_hash = sha256_hex(
            canonical_json(
                {
                    "ticket_id": clean_id,
                    "to_status": to_status,
                    "expected_revision": expected_revision,
                    "actor_principal_id": clean_principal,
                    "actor_agent_id": clean_agent,
                    "actor_session_id": clean_session,
                    "payload": clean_payload,
                }
            )
        )
        now_iso = _utc_now_iso()

        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            idem_row = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT payload_hash, receipt_json
                    FROM wave_kitchen_idempotency
                    WHERE ticket_id = %s AND idempotency_key = %s
                    """,
                    (clean_id, clean_idem),
                )
            )
            if idem_row is not None:
                if str(idem_row["payload_hash"]) == payload_hash:
                    return json.loads(str(idem_row["receipt_json"]))
                raise WaveIdempotencyConflict(
                    f"Idempotency key {clean_idem!r} already committed with different payload."
                )

            lock_sql = "SELECT * FROM wave_kitchen_tickets WHERE ticket_id = %s"
            if not is_sqlite:
                lock_sql += " FOR UPDATE"
            ticket_row = _row_to_dict(_execute_sql(conn, lock_sql, (clean_id,)))
            if ticket_row is None:
                raise WaveInvalidOperation(f"Kitchen ticket {clean_id!r} does not exist.")

            current_revision = int(ticket_row["revision"])
            current_status = str(ticket_row["status"])
            if current_revision != expected_revision:
                raise WaveVersionConflict(
                    f"Expected revision {expected_revision}, found {current_revision}."
                )
            allowed_next = KITCHEN_TRANSITIONS.get(current_status, ())
            if to_status not in allowed_next:
                raise WaveInvalidOperation(
                    f"Illegal Kitchen transition {current_status!r} -> {to_status!r}."
                )

            new_revision = current_revision + 1
            builders = json.loads(str(ticket_row["builders_json"]))
            builder_sessions = json.loads(str(ticket_row["builder_sessions_json"]))
            metadata = json.loads(str(ticket_row["metadata_json"]))
            if isinstance(clean_payload.get("metadata"), Mapping):
                metadata.update(dict(clean_payload["metadata"]))

            builder_principal_id = ticket_row["builder_principal_id"]
            builder_agent_id = ticket_row["builder_agent_id"]
            builder_session_id = ticket_row["builder_session_id"]
            claim_id = ticket_row["claim_id"]
            lease_expires_at = ticket_row["lease_expires_at"]
            evidence_commit_sha = ticket_row["evidence_commit_sha"]
            test_summary = ticket_row["test_summary"]
            auditor_principal_id = ticket_row["auditor_principal_id"]
            auditor_agent_id = ticket_row["auditor_agent_id"]
            auditor_session_id = ticket_row["auditor_session_id"]
            audit_verdict = ticket_row["audit_verdict"]
            audit_notes = ticket_row["audit_notes"]
            integration_commit_sha = ticket_row["integration_commit_sha"]

            if to_status == "CLAIMED":
                builder_principal_id = clean_principal
                builder_agent_id = clean_agent
                builder_session_id = clean_session
                claim_id = str(clean_payload.get("claim_id") or clean_idem)
                if clean_payload.get("lease_expires_at") is not None:
                    lease_expires_at = str(clean_payload["lease_expires_at"])
                if clean_agent not in builders:
                    builders.append(clean_agent)
                if clean_session not in builder_sessions:
                    builder_sessions.append(clean_session)
            elif to_status == "REVIEW":
                if clean_payload.get("evidence_commit_sha") is not None:
                    evidence_commit_sha = str(clean_payload["evidence_commit_sha"])
                if clean_payload.get("test_summary") is not None:
                    test_summary = str(clean_payload["test_summary"])
            elif to_status == "VERIFIED":
                auditor_principal_id = clean_principal
                auditor_agent_id = clean_agent
                auditor_session_id = clean_session
                audit_verdict = str(clean_payload.get("verdict") or "PASS")
                if clean_payload.get("notes") is not None:
                    audit_notes = str(clean_payload["notes"])
            elif to_status == "INTEGRATED":
                if clean_payload.get("integration_commit_sha") is not None:
                    integration_commit_sha = str(clean_payload["integration_commit_sha"])

            _execute_sql(
                conn,
                """
                UPDATE wave_kitchen_tickets
                SET status = %s,
                    revision = %s,
                    builder_principal_id = %s,
                    builder_agent_id = %s,
                    builder_session_id = %s,
                    claim_id = %s,
                    lease_expires_at = %s,
                    builders_json = %s,
                    builder_sessions_json = %s,
                    evidence_commit_sha = %s,
                    test_summary = %s,
                    auditor_principal_id = %s,
                    auditor_agent_id = %s,
                    auditor_session_id = %s,
                    audit_verdict = %s,
                    audit_notes = %s,
                    integration_commit_sha = %s,
                    metadata_json = %s,
                    updated_at = %s
                WHERE ticket_id = %s
                """,
                (
                    to_status,
                    new_revision,
                    builder_principal_id,
                    builder_agent_id,
                    builder_session_id,
                    claim_id,
                    lease_expires_at,
                    canonical_json(builders),
                    canonical_json(builder_sessions),
                    evidence_commit_sha,
                    test_summary,
                    auditor_principal_id,
                    auditor_agent_id,
                    auditor_session_id,
                    audit_verdict,
                    audit_notes,
                    integration_commit_sha,
                    canonical_json(metadata),
                    now_iso,
                    clean_id,
                ),
            )

            last_receipt = _row_to_dict(
                _execute_sql(
                    conn,
                    """
                    SELECT receipt_hash
                    FROM wave_kitchen_receipts
                    WHERE ticket_id = %s
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (clean_id,),
                )
            )
            prev_hash = (
                str(last_receipt["receipt_hash"])
                if last_receipt is not None
                else sha256_hex(f"wave.v1:kitchen:genesis:{clean_id}")
            )
            receipt: Dict[str, Any] = {
                "command": "transition_ticket",
                "ticket_id": clean_id,
                "from_status": current_status,
                "status": to_status,
                "revision": new_revision,
                "actor_principal_id": clean_principal,
                "actor_agent_id": clean_agent,
                "actor_session_id": clean_session,
                "idempotency_key": clean_idem,
                "recorded_at": now_iso,
            }
            receipt_hash = sha256_hex(
                canonical_json(
                    {
                        "prev_receipt_hash": prev_hash,
                        "receipt": receipt,
                        "payload_hash": payload_hash,
                    }
                )
            )
            receipt["receipt_hash"] = receipt_hash
            receipt["prev_receipt_hash"] = prev_hash
            receipt_json = canonical_json(receipt)

            _execute_sql(
                conn,
                """
                INSERT INTO wave_kitchen_receipts (
                    ticket_id, command, from_status, to_status, revision,
                    actor_principal_id, actor_agent_id, actor_session_id,
                    idempotency_key, payload_hash, receipt_hash, prev_receipt_hash,
                    receipt_json, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    clean_id,
                    "transition_ticket",
                    current_status,
                    to_status,
                    new_revision,
                    clean_principal,
                    clean_agent,
                    clean_session,
                    clean_idem,
                    payload_hash,
                    receipt_hash,
                    prev_hash,
                    receipt_json,
                    now_iso,
                ),
            )
            _execute_sql(
                conn,
                """
                INSERT INTO wave_kitchen_idempotency (
                    ticket_id, idempotency_key, command, payload_hash, receipt_json, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (clean_id, clean_idem, "transition_ticket", payload_hash, receipt_json, now_iso),
            )
            return receipt

    # --- Hash Chain Verification & Snapshot Dump/Restore Helpers ---

    def _verify_hash_chain_conn(
        self,
        conn: Any,
        wavelet_uri: Optional[str] = None,
    ) -> bool:
        if wavelet_uri is not None:
            wavelets = _rows_to_dicts(
                _execute_sql(
                    conn,
                    "SELECT * FROM wave_wavelets WHERE wavelet_uri = %s ORDER BY wavelet_uri ASC",
                    (wavelet_uri,),
                )
            )
            if not wavelets:
                return False
        else:
            wavelets = _rows_to_dicts(
                _execute_sql(conn, "SELECT * FROM wave_wavelets ORDER BY wavelet_uri ASC")
            )

        for w in wavelets:
            uri = str(w["wavelet_uri"])
            expected_version = int(w["current_version"])
            expected_head = str(w["head_hash"])
            delta_rows = _rows_to_dicts(
                _execute_sql(
                    conn,
                    """
                    SELECT server_version, prev_hash, entry_hash, delta_json
                    FROM wave_deltas
                    WHERE wavelet_uri = %s
                    ORDER BY server_version ASC
                    """,
                    (uri,),
                )
            )
            if len(delta_rows) != expected_version:
                return False
            expected_prev = genesis_hash(uri)
            decoded_deltas: List[Dict[str, Any]] = []
            for idx, row in enumerate(delta_rows, start=1):
                if int(row["server_version"]) != idx:
                    return False
                if str(row["prev_hash"]) != expected_prev:
                    return False
                entry_hash = str(row["entry_hash"])
                if not HEX_REVISION_RE.match(entry_hash):
                    return False
                delta_obj = json.loads(str(row["delta_json"]))
                if delta_obj.get("prev_hash") != expected_prev:
                    return False
                if delta_obj.get("entry_hash") != entry_hash:
                    return False
                decoded_deltas.append(delta_obj)
                expected_prev = entry_hash

            if expected_prev != expected_head:
                return False

            if w["snapshot_json"] is not None:
                snap = json.loads(str(w["snapshot_json"]))
                if snap.get("version") != expected_version or snap.get("history_hash") != expected_head:
                    return False

            if decoded_deltas and all(
                "applied_ops" in d and "post_state_digest" in d for d in decoded_deltas
            ):
                from .model import WaveletEngine

                engine = WaveletEngine.recover_from_deltas(
                    WaveletName.from_uri(uri),
                    decoded_deltas,
                )
                if not engine.verify_hash_chain():
                    return False
        return True

    def verify_hash_chain(self, wavelet_uri: Optional[str] = None) -> bool:
        """Verify genesis-to-head hash chain continuity for one or all wavelets."""
        if wavelet_uri is not None:
            WaveletName.from_uri(wavelet_uri)
        with self._open_session() as conn:
            return self._verify_hash_chain_conn(conn, wavelet_uri=wavelet_uri)

    def export_state_payload(self) -> Dict[str, Any]:
        """Export deterministic snapshot of all persisted WAVE tables."""
        with self._open_session() as conn:
            schema_version = self._migration_runner.current_version(conn)
            policy_rev = self.current_policy_revision()
            wavelets = _rows_to_dicts(
                _execute_sql(conn, "SELECT * FROM wave_wavelets ORDER BY wavelet_uri ASC")
            )
            deltas = _rows_to_dicts(
                _execute_sql(
                    conn,
                    "SELECT * FROM wave_deltas ORDER BY wavelet_uri ASC, server_version ASC",
                )
            )
            idempotency_keys = _rows_to_dicts(
                _execute_sql(
                    conn,
                    """
                    SELECT * FROM wave_idempotency_keys
                    ORDER BY wavelet_uri ASC, actor_id ASC, client_op_id ASC
                    """,
                )
            )
            grants = _rows_to_dicts(
                _execute_sql(
                    conn,
                    """
                    SELECT * FROM wave_grants
                    ORDER BY principal_id ASC, tenant_id ASC, wavelet_uri ASC
                    """,
                )
            )
            drafts = _rows_to_dicts(
                _execute_sql(
                    conn,
                    """
                    SELECT * FROM wave_drafts
                    ORDER BY principal_id ASC, wavelet_uri ASC, anchor_key ASC
                    """,
                )
            )
            audit_log = _rows_to_dicts(
                _execute_sql(conn, "SELECT * FROM wave_audit_log ORDER BY audit_id ASC")
            )

            attachments: List[Dict[str, Any]] = []
            tenant_quotas: List[Dict[str, Any]] = []
            if schema_version >= 2:
                attachments = _rows_to_dicts(
                    _execute_sql(
                        conn, "SELECT * FROM wave_attachments ORDER BY attachment_id ASC"
                    )
                )
                tenant_quotas = _rows_to_dicts(
                    _execute_sql(
                        conn, "SELECT * FROM wave_tenant_quotas ORDER BY tenant_id ASC"
                    )
                )

            kitchen_directions: List[Dict[str, Any]] = []
            kitchen_tickets: List[Dict[str, Any]] = []
            kitchen_idempotency: List[Dict[str, Any]] = []
            kitchen_receipts: List[Dict[str, Any]] = []
            if schema_version >= 3:
                kitchen_directions = _rows_to_dicts(
                    _execute_sql(
                        conn, "SELECT * FROM wave_kitchen_directions ORDER BY ticket_id ASC"
                    )
                )
                kitchen_tickets = _rows_to_dicts(
                    _execute_sql(
                        conn, "SELECT * FROM wave_kitchen_tickets ORDER BY ticket_id ASC"
                    )
                )
                kitchen_idempotency = _rows_to_dicts(
                    _execute_sql(
                        conn,
                        """
                        SELECT * FROM wave_kitchen_idempotency
                        ORDER BY ticket_id ASC, idempotency_key ASC
                        """,
                    )
                )
                kitchen_receipts = _rows_to_dicts(
                    _execute_sql(
                        conn, "SELECT * FROM wave_kitchen_receipts ORDER BY seq ASC"
                    )
                )

        return {
            "schema_version": schema_version,
            "policy_revision": policy_rev,
            "wavelets": wavelets,
            "deltas": deltas,
            "idempotency_keys": idempotency_keys,
            "grants": grants,
            "drafts": drafts,
            "audit_log": audit_log,
            "attachments": attachments,
            "tenant_quotas": tenant_quotas,
            "kitchen_directions": kitchen_directions,
            "kitchen_tickets": kitchen_tickets,
            "kitchen_idempotency": kitchen_idempotency,
            "kitchen_receipts": kitchen_receipts,
        }

    def restore_state_payload(self, payload: Mapping[str, Any]) -> None:
        """Atomically restore exported WAVE state into this store and verify hash chains."""
        schema_version = int(payload["schema_version"])
        if schema_version < 1 or schema_version > self._migration_runner.max_version:
            raise WaveInvalidOperation(f"Unsupported backup schema_version: {schema_version}.")

        with self._transaction() as conn:
            is_sqlite = _is_sqlite_conn(conn)
            current_ver = self._migration_runner.current_version(conn)
            if current_ver < schema_version:
                self._migration_runner.upgrade(conn, target_version=schema_version)

            if current_ver >= 3 or schema_version >= 3:
                _execute_sql(conn, "DELETE FROM wave_kitchen_receipts")
                _execute_sql(conn, "DELETE FROM wave_kitchen_idempotency")
                _execute_sql(conn, "DELETE FROM wave_kitchen_tickets")
                _execute_sql(conn, "DELETE FROM wave_kitchen_directions")
            if current_ver >= 2 or schema_version >= 2:
                _execute_sql(conn, "DELETE FROM wave_tenant_quotas")
                _execute_sql(conn, "DELETE FROM wave_attachments")

            _execute_sql(conn, "DELETE FROM wave_audit_log")
            _execute_sql(conn, "DELETE FROM wave_drafts")
            _execute_sql(conn, "DELETE FROM wave_policy_state")
            _execute_sql(conn, "DELETE FROM wave_grants")
            _execute_sql(conn, "DELETE FROM wave_idempotency_keys")
            _execute_sql(conn, "DELETE FROM wave_deltas")
            _execute_sql(conn, "DELETE FROM wave_wavelets")

            for w in payload.get("wavelets", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_wavelets (
                        wavelet_uri, tenant_id, context_resource_id, audience_policy,
                        thread_id, current_version, head_hash, snapshot_json,
                        created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        w["wavelet_uri"],
                        w["tenant_id"],
                        w["context_resource_id"],
                        w["audience_policy"],
                        w["thread_id"],
                        int(w["current_version"]),
                        w["head_hash"],
                        w.get("snapshot_json"),
                        w["created_at"],
                        w["updated_at"],
                    ),
                )

            for d in payload.get("deltas", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_deltas (
                        wavelet_uri, server_version, base_version, actor_id, actor_kind,
                        client_op_id, payload_digest, prev_hash, entry_hash,
                        delta_json, server_time_iso
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        d["wavelet_uri"],
                        int(d["server_version"]),
                        int(d["base_version"]),
                        d["actor_id"],
                        d["actor_kind"],
                        d["client_op_id"],
                        d["payload_digest"],
                        d["prev_hash"],
                        d["entry_hash"],
                        d["delta_json"],
                        d["server_time_iso"],
                    ),
                )

            for k in payload.get("idempotency_keys", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_idempotency_keys (
                        wavelet_uri, actor_id, client_op_id, payload_digest,
                        server_version, receipt_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        k["wavelet_uri"],
                        k["actor_id"],
                        k["client_op_id"],
                        k["payload_digest"],
                        int(k["server_version"]),
                        k["receipt_json"],
                        k["created_at"],
                    ),
                )

            for g in payload.get("grants", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_grants (
                        grant_id, principal_id, tenant_id, wavelet_uri, role,
                        can_reply_inline, resource_owner_tenant, delegated_by,
                        granted_at, expires_at, revoked_at, policy_revision
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        g["grant_id"],
                        g["principal_id"],
                        g["tenant_id"],
                        g["wavelet_uri"],
                        g["role"],
                        1 if g.get("can_reply_inline") else 0,
                        g.get("resource_owner_tenant"),
                        g.get("delegated_by"),
                        float(g["granted_at"]),
                        float(g["expires_at"]),
                        float(g["revoked_at"]) if g.get("revoked_at") is not None else None,
                        int(g["policy_revision"]),
                    ),
                )

            self._sync_policy_revision_tx(
                conn,
                int(payload.get("policy_revision", 0)),
                str(payload.get("created_at_iso") or _utc_now_iso()),
            )

            for dr in payload.get("drafts", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_drafts (
                        principal_id, wavelet_uri, anchor_key, body, updated_at
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        dr["principal_id"],
                        dr["wavelet_uri"],
                        dr["anchor_key"],
                        dr["body"],
                        dr["updated_at"],
                    ),
                )

            for a in payload.get("audit_log", ()):
                _execute_sql(
                    conn,
                    """
                    INSERT INTO wave_audit_log (
                        audit_id, event_type, principal_id, tenant_id, wavelet_uri,
                        policy_revision, detail_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        int(a["audit_id"]),
                        a["event_type"],
                        a.get("principal_id"),
                        a.get("tenant_id"),
                        a.get("wavelet_uri"),
                        a.get("policy_revision"),
                        a["detail_json"],
                        a["created_at"],
                    ),
                )

            if schema_version >= 2:
                for att in payload.get("attachments", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_attachments (
                            attachment_id, wavelet_uri, tenant_id, actor_id,
                            content_sha256, byte_size, content_type, storage_key, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            att["attachment_id"],
                            att["wavelet_uri"],
                            att["tenant_id"],
                            att["actor_id"],
                            att["content_sha256"],
                            int(att["byte_size"]),
                            att["content_type"],
                            att["storage_key"],
                            att["created_at"],
                        ),
                    )
                for q in payload.get("tenant_quotas", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_tenant_quotas (
                            tenant_id, max_bytes, used_bytes, max_wavelets, updated_at
                        ) VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            q["tenant_id"],
                            int(q["max_bytes"]),
                            int(q["used_bytes"]),
                            int(q["max_wavelets"]),
                            q["updated_at"],
                        ),
                    )

            if schema_version >= 3:
                for kd in payload.get("kitchen_directions", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_kitchen_directions (
                            ticket_id, wavelet_uri, principal_id, agent_id, session_id,
                            direction_text, metadata_json, revision, created_at, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            kd["ticket_id"],
                            kd["wavelet_uri"],
                            kd["principal_id"],
                            kd["agent_id"],
                            kd["session_id"],
                            kd["direction_text"],
                            kd["metadata_json"],
                            int(kd["revision"]),
                            kd["created_at"],
                            kd["updated_at"],
                        ),
                    )
                for kt in payload.get("kitchen_tickets", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_kitchen_tickets (
                            ticket_id, status, revision, wavelet_uri, title,
                            wsp15_score_json, owned_files_json, direction_principal_id,
                            builder_principal_id, builder_agent_id, builder_session_id,
                            claim_id, lease_expires_at, builders_json, builder_sessions_json,
                            evidence_commit_sha, test_summary, auditor_principal_id,
                            auditor_agent_id, auditor_session_id, audit_verdict, audit_notes,
                            integration_commit_sha, metadata_json, created_at, updated_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        """,
                        (
                            kt["ticket_id"],
                            kt["status"],
                            int(kt["revision"]),
                            kt.get("wavelet_uri"),
                            kt["title"],
                            kt["wsp15_score_json"],
                            kt["owned_files_json"],
                            kt.get("direction_principal_id"),
                            kt.get("builder_principal_id"),
                            kt.get("builder_agent_id"),
                            kt.get("builder_session_id"),
                            kt.get("claim_id"),
                            kt.get("lease_expires_at"),
                            kt["builders_json"],
                            kt["builder_sessions_json"],
                            kt.get("evidence_commit_sha"),
                            kt.get("test_summary"),
                            kt.get("auditor_principal_id"),
                            kt.get("auditor_agent_id"),
                            kt.get("auditor_session_id"),
                            kt.get("audit_verdict"),
                            kt.get("audit_notes"),
                            kt.get("integration_commit_sha"),
                            kt["metadata_json"],
                            kt["created_at"],
                            kt["updated_at"],
                        ),
                    )
                for ki in payload.get("kitchen_idempotency", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_kitchen_idempotency (
                            ticket_id, idempotency_key, command, payload_hash, receipt_json, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            ki["ticket_id"],
                            ki["idempotency_key"],
                            ki["command"],
                            ki["payload_hash"],
                            ki["receipt_json"],
                            ki["created_at"],
                        ),
                    )
                for kr in payload.get("kitchen_receipts", ()):
                    _execute_sql(
                        conn,
                        """
                        INSERT INTO wave_kitchen_receipts (
                            seq, ticket_id, command, from_status, to_status, revision,
                            actor_principal_id, actor_agent_id, actor_session_id,
                            idempotency_key, payload_hash, receipt_hash, prev_receipt_hash,
                            receipt_json, created_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            int(kr["seq"]),
                            kr["ticket_id"],
                            kr["command"],
                            kr.get("from_status"),
                            kr["to_status"],
                            int(kr["revision"]),
                            kr["actor_principal_id"],
                            kr["actor_agent_id"],
                            kr["actor_session_id"],
                            kr["idempotency_key"],
                            kr["payload_hash"],
                            kr["receipt_hash"],
                            kr["prev_receipt_hash"],
                            kr["receipt_json"],
                            kr["created_at"],
                        ),
                    )

            if not is_sqlite:
                _execute_sql(
                    conn,
                    """
                    SELECT setval(
                        pg_get_serial_sequence('wave_audit_log', 'audit_id'),
                        COALESCE((SELECT MAX(audit_id) FROM wave_audit_log), 1),
                        EXISTS(SELECT 1 FROM wave_audit_log)
                    )
                    """,
                )
                if schema_version >= 3:
                    _execute_sql(
                        conn,
                        """
                        SELECT setval(
                            pg_get_serial_sequence('wave_kitchen_receipts', 'seq'),
                            COALESCE((SELECT MAX(seq) FROM wave_kitchen_receipts), 1),
                            EXISTS(SELECT 1 FROM wave_kitchen_receipts)
                        )
                        """,
                    )

            if not self._verify_hash_chain_conn(conn):
                raise WaveInvalidOperation("Restored WAVE state failed hash-chain verification.")


class WaveBackupManager:
    """AES-256-GCM authenticated encrypted backup and fail-closed restore manager."""

    @staticmethod
    def _validate_key(key_32_bytes: Any) -> bytes:
        if not isinstance(key_32_bytes, (bytes, bytearray)) or len(key_32_bytes) != 32:
            raise WaveInvalidOperation("Backup encryption key must be exactly 32 bytes.")
        return bytes(key_32_bytes)

    @staticmethod
    def _build_aad(
        *,
        backup_id: str,
        schema_version: int,
        content_sha256: str,
        created_at_iso: str,
    ) -> bytes:
        aad_payload = {
            "backup_id": backup_id,
            "schema_version": schema_version,
            "content_sha256": content_sha256,
            "created_at_iso": created_at_iso,
        }
        return canonical_json(aad_payload).encode("utf-8")

    @staticmethod
    def export_encrypted_backup(
        store: PostgresWaveStore,
        *,
        key_32_bytes: bytes,
        backup_id: str,
        created_at_iso: str,
    ) -> bytes:
        key = WaveBackupManager._validate_key(key_32_bytes)
        clean_backup_id = _validate_idempotency_key(backup_id, "backup_id")
        clean_created_at = normalize_nfc_text(created_at_iso, max_len=64, allow_newlines=False)

        if not store.verify_hash_chain():
            raise WaveInvalidOperation("Refusing to export backup with broken hash chain.")

        state_payload = store.export_state_payload()
        schema_version = int(state_payload["schema_version"])
        full_payload: Dict[str, Any] = {
            "format_version": BACKUP_FORMAT_VERSION,
            "backup_id": clean_backup_id,
            "created_at_iso": clean_created_at,
            **state_payload,
        }
        plaintext_bytes = canonical_json(full_payload).encode("utf-8")
        content_sha256 = sha256_hex(plaintext_bytes)

        aad_bytes = WaveBackupManager._build_aad(
            backup_id=clean_backup_id,
            schema_version=schema_version,
            content_sha256=content_sha256,
            created_at_iso=clean_created_at,
        )
        nonce = os.urandom(12)
        aesgcm_cls = _load_aesgcm_cls()
        ciphertext = aesgcm_cls(key).encrypt(nonce, plaintext_bytes, aad_bytes)

        envelope = {
            "magic": BACKUP_ENVELOPE_MAGIC,
            "alg": BACKUP_ALG,
            "backup_id": clean_backup_id,
            "schema_version": schema_version,
            "content_sha256": content_sha256,
            "created_at_iso": clean_created_at,
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
        }
        return canonical_json(envelope).encode("utf-8")

    @staticmethod
    def restore_encrypted_backup(
        blob: bytes,
        target_store: PostgresWaveStore,
        *,
        key_32_bytes: bytes,
    ) -> Dict[str, Any]:
        key = WaveBackupManager._validate_key(key_32_bytes)
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            raise WaveInvalidOperation("Encrypted backup blob must be non-empty bytes.")

        try:
            envelope = json.loads(bytes(blob).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WaveInvalidOperation("Corrupted encrypted backup envelope.") from exc

        if not isinstance(envelope, Mapping):
            raise WaveInvalidOperation("Encrypted backup envelope must be a JSON object.")
        if envelope.get("magic") != BACKUP_ENVELOPE_MAGIC or envelope.get("alg") != BACKUP_ALG:
            raise WaveInvalidOperation("Unsupported encrypted backup envelope header.")

        try:
            backup_id = _validate_idempotency_key(envelope.get("backup_id"), "backup_id")
            schema_version = envelope.get("schema_version")
            if type(schema_version) is not int or schema_version < 1:
                raise WaveInvalidOperation("Invalid schema_version in backup envelope.")
            content_sha256 = str(envelope.get("content_sha256") or "")
            if not HEX_REVISION_RE.match(content_sha256) or len(content_sha256) != 64:
                raise WaveInvalidOperation("Invalid content_sha256 in backup envelope.")
            created_at_iso = normalize_nfc_text(
                envelope.get("created_at_iso"), max_len=64, allow_newlines=False
            )
            nonce = base64.b64decode(str(envelope["nonce_b64"]), validate=True)
            ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
        except WaveInvalidOperation:
            raise
        except Exception as exc:
            raise WaveInvalidOperation("Malformed encrypted backup metadata.") from exc

        if len(nonce) != 12 or len(ciphertext) < 16:
            raise WaveInvalidOperation("Invalid AES-GCM nonce or ciphertext length.")

        aad_bytes = WaveBackupManager._build_aad(
            backup_id=backup_id,
            schema_version=schema_version,
            content_sha256=content_sha256,
            created_at_iso=created_at_iso,
        )
        aesgcm_cls = _load_aesgcm_cls()
        try:
            plaintext_bytes = aesgcm_cls(key).decrypt(nonce, ciphertext, aad_bytes)
        except Exception as exc:
            raise WaveInvalidOperation(
                "Encrypted backup decryption failed (invalid key, AAD, or ciphertext)."
            ) from exc

        if sha256_hex(plaintext_bytes) != content_sha256:
            raise WaveInvalidOperation("Backup manifest SHA-256 mismatch after decryption.")

        try:
            payload = json.loads(plaintext_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WaveInvalidOperation("Decrypted backup payload is not valid UTF-8 JSON.") from exc

        if not isinstance(payload, Mapping):
            raise WaveInvalidOperation("Decrypted backup payload must be a mapping.")
        assert_no_prototype_keys(payload)

        if (
            payload.get("format_version") != BACKUP_FORMAT_VERSION
            or payload.get("backup_id") != backup_id
            or payload.get("schema_version") != schema_version
            or payload.get("created_at_iso") != created_at_iso
        ):
            raise WaveInvalidOperation("Decrypted backup header does not match authenticated AAD.")

        target_store.restore_state_payload(payload)
        verified = target_store.verify_hash_chain()
        if not verified:
            raise WaveInvalidOperation("Restored store failed verify_hash_chain() validation.")

        return {
            "restored": True,
            "backup_id": backup_id,
            "schema_version": schema_version,
            "content_sha256": content_sha256,
            "created_at_iso": created_at_iso,
            "hash_chain_verified": True,
            "counts": {
                "wavelets": len(payload.get("wavelets", ())),
                "deltas": len(payload.get("deltas", ())),
                "idempotency_keys": len(payload.get("idempotency_keys", ())),
                "grants": len(payload.get("grants", ())),
                "drafts": len(payload.get("drafts", ())),
                "audit_log": len(payload.get("audit_log", ())),
                "kitchen_directions": len(payload.get("kitchen_directions", ())),
                "kitchen_tickets": len(payload.get("kitchen_tickets", ())),
            },
        }
