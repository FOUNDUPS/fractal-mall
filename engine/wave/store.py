"""SQLite WAL-backed durable persistence for wave.v1 wavelets, deltas, grants, drafts, and audit logs.

Zero-tenant standalone implementation adhering to WavePersistencePort.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from .contracts import (
    FORBIDDEN_KEY_NAMES,
    HEX_REVISION_RE,
    IDEMPOTENCY_KEY_RE,
    MAX_DRAFT_CHARS,
    MAX_OT_LAG,
    PARTICIPANT_ID_RE,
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


class SQLiteWaveStore:
    """Thread-safe SQLite WAL persistence implementing WavePersistencePort."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        denied_prefixes: Sequence[str] = (),
    ) -> None:
        self.denied_prefixes: Tuple[str, ...] = tuple(str(p) for p in denied_prefixes if p)
        raw_path = str(db_path)
        if raw_path != ":memory:":
            path_obj = Path(db_path)
            validate_storage_boundary(path_obj.name, self.denied_prefixes)
            validate_storage_boundary(str(path_obj), self.denied_prefixes)
            path_obj.parent.mkdir(parents=True, exist_ok=True)
            self.db_path: str = str(path_obj)
        else:
            validate_storage_boundary(":memory:", self.denied_prefixes)
            self.db_path = ":memory:"

        self._lock = threading.RLock()
        self._closed = False
        self._conn: Optional[sqlite3.Connection] = sqlite3.connect(
            self.db_path,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._init_pragmas_and_schema()
        except BaseException:
            self.close()
            raise

    def _ensure_open(self) -> sqlite3.Connection:
        if self._closed or self._conn is None:
            raise WaveInvalidOperation("SQLiteWaveStore is closed.")
        return self._conn

    @contextmanager
    def _transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._ensure_open()
            begin_stmt = "BEGIN IMMEDIATE" if immediate else "BEGIN"
            conn.execute(begin_stmt)
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    conn.execute("COMMIT")

    def _init_pragmas_and_schema(self) -> None:
        with self._lock:
            conn = self._ensure_open()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS wavelets (
                    wavelet_uri TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    context_resource_id TEXT NOT NULL,
                    audience_policy TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    current_version INTEGER NOT NULL DEFAULT 0,
                    history_hash TEXT NOT NULL,
                    snapshot_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_wavelets_tenant
                    ON wavelets(tenant_id, audience_policy);

                CREATE TABLE IF NOT EXISTS deltas (
                    wavelet_uri TEXT NOT NULL,
                    server_version INTEGER NOT NULL,
                    base_version INTEGER NOT NULL,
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
                );

                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    wavelet_uri TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    client_op_id TEXT NOT NULL,
                    payload_digest TEXT NOT NULL,
                    server_version INTEGER NOT NULL,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (wavelet_uri, actor_id, client_op_id)
                );

                CREATE TABLE IF NOT EXISTS grants (
                    grant_id TEXT PRIMARY KEY,
                    principal_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    wavelet_uri TEXT NOT NULL,
                    role TEXT NOT NULL,
                    can_reply_inline INTEGER NOT NULL DEFAULT 0,
                    resource_owner_tenant TEXT,
                    delegated_by TEXT,
                    granted_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    revoked_at REAL,
                    policy_revision INTEGER NOT NULL,
                    UNIQUE (principal_id, tenant_id, wavelet_uri)
                );
                CREATE INDEX IF NOT EXISTS idx_grants_principal
                    ON grants(principal_id, tenant_id);

                CREATE TABLE IF NOT EXISTS drafts (
                    principal_id TEXT NOT NULL,
                    wavelet_uri TEXT NOT NULL,
                    anchor_key TEXT NOT NULL,
                    body TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (principal_id, wavelet_uri, anchor_key)
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    principal_id TEXT,
                    tenant_id TEXT,
                    wavelet_uri TEXT,
                    policy_revision INTEGER,
                    detail_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            if not self._closed and self._conn is not None:
                self._conn.close()
                self._conn = None
                self._closed = True

    def __enter__(self) -> "SQLiteWaveStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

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
        with self._transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT current_version, history_hash FROM wavelets WHERE wavelet_uri = ?",
                (name.uri,),
            ).fetchone()
            if row is not None:
                return HashedVersion(version=int(row["current_version"]), history_hash=str(row["history_hash"]))
            conn.execute(
                """
                INSERT INTO wavelets (
                    wavelet_uri, tenant_id, context_resource_id, audience_policy,
                    thread_id, current_version, history_hash, snapshot_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, ?)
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
            return HashedVersion(version=0, history_hash=init_hash)

    def get_head_version(self, wavelet_uri: str) -> Optional[HashedVersion]:
        WaveletName.from_uri(wavelet_uri)
        with self._lock:
            conn = self._ensure_open()
            row = conn.execute(
                "SELECT current_version, history_hash FROM wavelets WHERE wavelet_uri = ?",
                (wavelet_uri,),
            ).fetchone()
            if row is None:
                return None
            return HashedVersion(version=int(row["current_version"]), history_hash=str(row["history_hash"]))

    def get_idempotency_receipt(
        self,
        *,
        wavelet_uri: str,
        actor_id: str,
        client_op_id: str,
        payload_digest: str,
    ) -> Optional[Dict[str, Any]]:
        """Check idempotency cache without mutating state.

        Returns cached receipt on exact payload_digest match, None if unseen,
        or raises WaveIdempotencyConflict if key was reused with different payload.
        """
        WaveletName.from_uri(wavelet_uri)
        _validate_actor(actor_id)
        _validate_client_op_id(client_op_id)
        with self._lock:
            conn = self._ensure_open()
            row = conn.execute(
                """
                SELECT payload_digest, receipt_json
                FROM idempotency_keys
                WHERE wavelet_uri = ? AND actor_id = ? AND client_op_id = ?
                """,
                (wavelet_uri, actor_id, client_op_id),
            ).fetchone()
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

        with self._transaction(immediate=True) as conn:
            idem = conn.execute(
                """
                SELECT payload_digest, receipt_json
                FROM idempotency_keys
                WHERE wavelet_uri = ? AND actor_id = ? AND client_op_id = ?
                """,
                (wavelet_uri, actor_id, client_op_id),
            ).fetchone()
            if idem is not None:
                if str(idem["payload_digest"]) != payload_digest:
                    raise WaveIdempotencyConflict(
                        "Idempotency key reused with a differing payload digest."
                    )
                return json.loads(str(idem["receipt_json"]))

            wrow = conn.execute(
                "SELECT current_version, history_hash FROM wavelets WHERE wavelet_uri = ?",
                (wavelet_uri,),
            ).fetchone()
            if wrow is None:
                conn.execute(
                    """
                    INSERT INTO wavelets (
                        wavelet_uri, tenant_id, context_resource_id, audience_policy,
                        thread_id, current_version, history_hash, snapshot_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, ?)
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
                prev_version = 0
                prev_hash = init_hash
            else:
                prev_version = int(wrow["current_version"])
                prev_hash = str(wrow["history_hash"])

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
            if raw_snap_ver is not None and (type(raw_snap_ver) is not int or raw_snap_ver != server_version):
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
                    "server_time_iso": server_time_iso,
                }
            )
            stored_snapshot = dict(snapshot_record)
            stored_snapshot["version"] = server_version
            stored_snapshot["history_hash"] = entry_hash

            conn.execute(
                """
                INSERT INTO deltas (
                    wavelet_uri, server_version, base_version, actor_id, actor_kind,
                    client_op_id, payload_digest, prev_hash, entry_hash,
                    delta_json, server_time_iso
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

            conn.execute(
                """
                UPDATE wavelets
                SET current_version = ?, history_hash = ?, snapshot_json = ?, updated_at = ?
                WHERE wavelet_uri = ?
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

            conn.execute(
                """
                INSERT INTO idempotency_keys (
                    wavelet_uri, actor_id, client_op_id, payload_digest,
                    server_version, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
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

            conn.execute(
                """
                INSERT INTO audit_log (
                    event_type, principal_id, tenant_id, wavelet_uri,
                    policy_revision, detail_json, created_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?)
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
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                """
                SELECT delta_json
                FROM deltas
                WHERE wavelet_uri = ? AND server_version > ?
                ORDER BY server_version ASC
                """,
                (wavelet_uri, since_version),
            ).fetchall()
            return [json.loads(str(r["delta_json"])) for r in rows]

    def load_snapshot(self, wavelet_uri: str) -> Optional[Dict[str, Any]]:
        WaveletName.from_uri(wavelet_uri)
        with self._lock:
            conn = self._ensure_open()
            row = conn.execute(
                "SELECT snapshot_json FROM wavelets WHERE wavelet_uri = ?",
                (wavelet_uri,),
            ).fetchone()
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
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO drafts (principal_id, wavelet_uri, anchor_key, body, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(principal_id, wavelet_uri, anchor_key)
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
        with self._lock:
            conn = self._ensure_open()
            row = conn.execute(
                """
                SELECT body
                FROM drafts
                WHERE principal_id = ? AND wavelet_uri = ? AND anchor_key = ?
                """,
                (principal_id, wavelet_uri, clean_anchor),
            ).fetchone()
            return str(row["body"]) if row is not None else ""

    def clear_drafts(self, *, principal_id: str, wavelet_uri: Optional[str] = None) -> None:
        _validate_actor(principal_id)
        if wavelet_uri is not None:
            WaveletName.from_uri(wavelet_uri)
        with self._transaction(immediate=True) as conn:
            if wavelet_uri is not None:
                conn.execute(
                    "DELETE FROM drafts WHERE principal_id = ? AND wavelet_uri = ?",
                    (principal_id, wavelet_uri),
                )
            else:
                conn.execute(
                    "DELETE FROM drafts WHERE principal_id = ?",
                    (principal_id,),
                )

    def list_wavelets_for_tenant(self, tenant_id: str) -> List[Dict[str, Any]]:
        _validate_tenant(tenant_id)
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                """
                SELECT wavelet_uri, tenant_id, context_resource_id, audience_policy,
                       thread_id, current_version, history_hash, created_at, updated_at
                FROM wavelets
                WHERE tenant_id = ?
                ORDER BY wavelet_uri ASC
                """,
                (tenant_id,),
            ).fetchall()
            return [dict(r) for r in rows]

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

        placeholders = ", ".join("?" for _ in deduped_uris)
        sql = (
            f"SELECT wavelet_uri, snapshot_json FROM wavelets "
            f"WHERE wavelet_uri IN ({placeholders}) AND snapshot_json IS NOT NULL "
            f"ORDER BY wavelet_uri ASC"
        )
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(sql, tuple(deduped_uris)).fetchall()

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

    # --- Grant & Audit Persistence Helpers ---

    def upsert_grant(self, grant_record: Mapping[str, Any]) -> None:
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO grants (
                    grant_id, principal_id, tenant_id, wavelet_uri, role,
                    can_reply_inline, resource_owner_tenant, delegated_by,
                    granted_at, expires_at, revoked_at, policy_revision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT(principal_id, tenant_id, wavelet_uri)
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
                    int(grant_record["policy_revision"]),
                ),
            )

    def mark_grants_revoked(
        self,
        *,
        principal_id: str,
        tenant_id: Optional[str],
        wavelet_uri: Optional[str],
        revoked_at: float,
        policy_revision: int,
    ) -> int:
        clauses = ["principal_id = ?"]
        params: List[Any] = [principal_id]
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if wavelet_uri is not None:
            clauses.append("wavelet_uri = ?")
            params.append(wavelet_uri)
        where_sql = " AND ".join(clauses)

        with self._transaction(immediate=True) as conn:
            cur = conn.execute(
                f"""
                UPDATE grants
                SET revoked_at = ?, policy_revision = ?
                WHERE {where_sql} AND revoked_at IS NULL
                """,
                (float(revoked_at), int(policy_revision), *params),
            )
            return int(cur.rowcount)

    def load_grants(self) -> Tuple[List[Dict[str, Any]], int]:
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                """
                SELECT grant_id, principal_id, tenant_id, wavelet_uri, role,
                       can_reply_inline, resource_owner_tenant, delegated_by,
                       granted_at, expires_at, revoked_at, policy_revision
                FROM grants
                ORDER BY policy_revision ASC
                """
            ).fetchall()
            rev_row = conn.execute(
                """
                SELECT COALESCE(
                    MAX(rev), 0
                ) AS max_rev
                FROM (
                    SELECT MAX(policy_revision) AS rev FROM grants
                    UNION ALL
                    SELECT MAX(policy_revision) AS rev FROM audit_log
                )
                """
            ).fetchone()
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
        with self._transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO audit_log (
                    event_type, principal_id, tenant_id, wavelet_uri,
                    policy_revision, detail_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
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

    def list_audit_log(self, *, limit: int = 100) -> List[Dict[str, Any]]:
        if type(limit) is not int or limit <= 0:
            raise WaveInvalidOperation("limit must be a positive integer.")
        with self._lock:
            conn = self._ensure_open()
            rows = conn.execute(
                """
                SELECT audit_id, event_type, principal_id, tenant_id, wavelet_uri,
                       policy_revision, detail_json, created_at
                FROM audit_log
                ORDER BY audit_id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["detail"] = json.loads(str(d.pop("detail_json")))
                out.append(d)
            return out
