"""Portable, zero-tenant Kitchen WAVE workflow authority (wave.v1).

Implements KitchenAuthorityPort using SQLite BEGIN IMMEDIATE CAS transactions,
deterministic idempotency-key replay/conflict checks, non-self-audit gates,
data-plane chat non-execution, and bounded gadget state projection.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .contracts import (
    HEX_REVISION_RE,
    IDEMPOTENCY_KEY_RE,
    KITCHEN_STATES,
    KITCHEN_TRANSITIONS,
    MAX_JSON_ITEMS,
    MAX_OP_CHARS,
    PARTICIPANT_ID_RE,
    RESOURCE_ID_RE,
    KitchenAuthorityPort,
    WaveAuthDenied,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WaveVersionConflict,
    WaveletName,
    _validate_identifier,
    assert_no_prototype_keys,
    canonical_json,
    normalize_nfc_text,
    sha256_hex,
)

KITCHEN_COMMANDS = frozenset({
    "create_direction",
    "create_ticket",
    "claim_ticket",
    "submit_build",
    "record_audit",
    "complete_ticket",
})

_VERDICT_TO_STATUS: Mapping[str, str] = {
    "PASS": "VERIFIED",
    "REQUEST_CHANGES": "BUILDING",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_iso_aware(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WaveInvalidOperation(f"Missing {label}.")
    raw = value.strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WaveInvalidOperation(f"Invalid ISO-8601 timestamp for {label}.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise WaveInvalidOperation(f"{label} must include a timezone offset.")
    return parsed.astimezone(timezone.utc).isoformat()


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
                    raise WaveInvalidOperation(f"wsp15_score.{dim} must be an integer in 1..5.")
                out[dim] = val
        if "total" in raw:
            total = raw["total"]
            if type(total) is not int or not 4 <= total <= 20:
                raise WaveInvalidOperation("wsp15_score.total must be an integer in 4..20.")
            if len(out) == 4 and sum(out[d] for d in dims) != total:
                raise WaveInvalidOperation("wsp15_score.total does not match dimension sum.")
            out["total"] = total
        elif len(out) == 4:
            out["total"] = sum(out[d] for d in dims)
        else:
            raise WaveInvalidOperation("wsp15_score requires total or all 4 dimensions.")
        return out
    raise WaveInvalidOperation("Invalid wsp15_score payload.")


def _validate_hex_sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not HEX_REVISION_RE.match(value.strip()):
        raise WaveInvalidOperation(f"Invalid {label} hex revision.")
    return value.strip()


def _validate_summary(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if value is None:
        if allow_empty:
            return ""
        raise WaveInvalidOperation(f"Missing {label}.")
    if isinstance(value, Mapping):
        assert_no_prototype_keys(value)
        encoded = canonical_json(dict(value))
        if len(encoded) > MAX_OP_CHARS:
            raise WaveInvalidOperation(f"{label} exceeds max length {MAX_OP_CHARS}.")
        return encoded
    return normalize_nfc_text(value, max_len=MAX_OP_CHARS, allow_newlines=True, allow_empty=allow_empty)


class KitchenWaveWorkflow:
    """Authoritative SQLite CAS workflow implementing KitchenAuthorityPort."""

    def __init__(
        self,
        db_path: Union[str, Path],
        authority: Optional[KitchenAuthorityPort] = None,
        *,
        authorized_direction_principals: Sequence[str] = ("012",),
    ) -> None:
        raw_path = str(db_path)
        self._is_memory = raw_path == ":memory:"
        self._db_path = raw_path if self._is_memory else str(Path(raw_path))
        self._authority = authority
        self._lock = threading.RLock()
        self._memory_conn: Optional[sqlite3.Connection] = None

        principals = tuple(
            _validate_identifier(p, PARTICIPANT_ID_RE, "authorized_direction_principal")
            for p in authorized_direction_principals
        )
        if not principals:
            raise WaveInvalidOperation("At least one authorized direction principal is required.")
        self._authorized_direction_principals = frozenset(principals)

        if not self._is_memory:
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._db_path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def _init_schema(self) -> None:
        ddl = """
            CREATE TABLE IF NOT EXISTS kitchen_directions (
                ticket_id TEXT PRIMARY KEY,
                wavelet_uri TEXT NOT NULL,
                principal_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                direction_text TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                revision INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kitchen_tickets (
                ticket_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                revision INTEGER NOT NULL,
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
            );
            CREATE TABLE IF NOT EXISTS kitchen_idempotency (
                ticket_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                command TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (ticket_id, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS kitchen_receipts (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT NOT NULL,
                command TEXT NOT NULL,
                from_status TEXT,
                to_status TEXT NOT NULL,
                revision INTEGER NOT NULL,
                actor_principal_id TEXT NOT NULL,
                actor_agent_id TEXT NOT NULL,
                actor_session_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                receipt_hash TEXT NOT NULL,
                prev_receipt_hash TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """
        if self._is_memory:
            self._memory_conn = self._open_connection()
            with self._lock:
                self._memory_conn.executescript(ddl)
            return

        conn = self._open_connection()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(ddl)
        finally:
            conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        if self._is_memory:
            with self._lock:
                assert self._memory_conn is not None
                conn = self._memory_conn
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.execute("COMMIT")
                except Exception:
                    try:
                        conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                    raise
            return

        conn = self._open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        if self._is_memory:
            with self._lock:
                assert self._memory_conn is not None
                yield self._memory_conn
            return

        conn = self._open_connection()
        try:
            yield conn
        finally:
            conn.close()

    def close(self) -> None:
        if self._is_memory and self._memory_conn is not None:
            with self._lock:
                self._memory_conn.close()
                self._memory_conn = None

    def submit_command(
        self,
        *,
        command: str,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Mapping[str, Any],
    ) -> Dict[str, Any]:
        if not isinstance(command, str) or command not in KITCHEN_COMMANDS:
            raise WaveInvalidOperation(f"Unsupported Kitchen command: {command!r}.")
        clean_ticket_id = _validate_identifier(ticket_id, RESOURCE_ID_RE, "ticket_id")
        clean_principal = _validate_identifier(actor_principal_id, PARTICIPANT_ID_RE, "actor_principal_id")
        clean_agent = _validate_identifier(actor_agent_id, PARTICIPANT_ID_RE, "actor_agent_id")
        clean_session = _validate_identifier(actor_session_id, IDEMPOTENCY_KEY_RE, "actor_session_id")
        if type(expected_revision) is not int or expected_revision < 0:
            raise WaveInvalidOperation("expected_revision must be a non-negative integer.")
        clean_idem = _validate_identifier(idempotency_key, IDEMPOTENCY_KEY_RE, "idempotency_key")
        if not isinstance(payload, Mapping):
            raise WaveInvalidOperation("payload must be a mapping.")
        assert_no_prototype_keys(payload)
        clean_payload = dict(payload)

        payload_hash = sha256_hex(canonical_json({
            "command": command,
            "ticket_id": clean_ticket_id,
            "actor_principal_id": clean_principal,
            "actor_agent_id": clean_agent,
            "actor_session_id": clean_session,
            "expected_revision": expected_revision,
            "payload": clean_payload,
        }))

        with self._tx() as conn:
            idem_row = conn.execute(
                """
                SELECT payload_hash, receipt_json
                FROM kitchen_idempotency
                WHERE ticket_id = ? AND idempotency_key = ?
                """,
                (clean_ticket_id, clean_idem),
            ).fetchone()
            if idem_row is not None:
                if str(idem_row["payload_hash"]) == payload_hash:
                    return json.loads(str(idem_row["receipt_json"]))
                raise WaveIdempotencyConflict(
                    f"Idempotency key {clean_idem!r} already committed with different payload."
                )

            now_iso = _utc_now_iso()
            receipt = self._execute_command_tx(
                conn,
                command=command,
                ticket_id=clean_ticket_id,
                actor_principal_id=clean_principal,
                actor_agent_id=clean_agent,
                actor_session_id=clean_session,
                expected_revision=expected_revision,
                idempotency_key=clean_idem,
                payload=clean_payload,
                payload_hash=payload_hash,
                now_iso=now_iso,
            )

            if self._authority is not None and self._authority is not self:
                upstream = self._authority.submit_command(
                    command=command,
                    ticket_id=clean_ticket_id,
                    actor_principal_id=clean_principal,
                    actor_agent_id=clean_agent,
                    actor_session_id=clean_session,
                    expected_revision=expected_revision,
                    idempotency_key=clean_idem,
                    payload=clean_payload,
                )
                if isinstance(upstream, Mapping) and upstream.get("accepted") is False:
                    raise WaveAuthDenied("Upstream Kitchen authority rejected transition.")

            last_receipt = conn.execute(
                "SELECT receipt_hash FROM kitchen_receipts WHERE ticket_id = ? ORDER BY seq DESC LIMIT 1",
                (clean_ticket_id,),
            ).fetchone()
            prev_hash = (
                str(last_receipt["receipt_hash"])
                if last_receipt is not None
                else sha256_hex(f"wave.v1:kitchen:genesis:{clean_ticket_id}")
            )
            receipt_hash = sha256_hex(canonical_json({
                "prev_receipt_hash": prev_hash,
                "receipt": receipt,
                "payload_hash": payload_hash,
            }))
            receipt["receipt_hash"] = receipt_hash
            receipt["prev_receipt_hash"] = prev_hash
            receipt_json = canonical_json(receipt)

            conn.execute(
                """
                INSERT INTO kitchen_receipts (
                    ticket_id, command, from_status, to_status, revision,
                    actor_principal_id, actor_agent_id, actor_session_id,
                    idempotency_key, payload_hash, receipt_hash, prev_receipt_hash,
                    receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_ticket_id,
                    command,
                    receipt.get("from_status"),
                    receipt["status"],
                    receipt["revision"],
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
            conn.execute(
                """
                INSERT INTO kitchen_idempotency (
                    ticket_id, idempotency_key, command, payload_hash, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_ticket_id, clean_idem, command, payload_hash, receipt_json, now_iso),
            )
            return receipt

    def _execute_command_tx(
        self,
        conn: sqlite3.Connection,
        *,
        command: str,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        payload_hash: str,
        now_iso: str,
    ) -> Dict[str, Any]:
        if command == "create_direction":
            return self._cmd_create_direction(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        if command == "create_ticket":
            return self._cmd_create_ticket(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        if command == "claim_ticket":
            return self._cmd_claim_ticket(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        if command == "submit_build":
            return self._cmd_submit_build(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        if command == "record_audit":
            return self._cmd_record_audit(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        if command == "complete_ticket":
            return self._cmd_complete_ticket(
                conn,
                ticket_id=ticket_id,
                actor_principal_id=actor_principal_id,
                actor_agent_id=actor_agent_id,
                actor_session_id=actor_session_id,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                payload=payload,
                now_iso=now_iso,
            )
        raise WaveInvalidOperation(f"Unsupported Kitchen command: {command!r}.")

    def _cmd_create_direction(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        if actor_principal_id not in self._authorized_direction_principals:
            raise WaveAuthDenied("Actor principal is not authorized to record initial direction.")
        if expected_revision != 0:
            raise WaveVersionConflict("create_direction requires expected_revision=0.")
        existing_dir = conn.execute(
            "SELECT ticket_id FROM kitchen_directions WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if existing_dir is not None:
            raise WaveVersionConflict(f"Direction already exists for ticket {ticket_id!r}.")
        existing_ticket = conn.execute(
            "SELECT revision FROM kitchen_tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if existing_ticket is not None:
            raise WaveVersionConflict(f"Ticket {ticket_id!r} already admitted.")

        wavelet_raw = payload.get("wavelet_uri")
        if not wavelet_raw:
            raise WaveInvalidOperation("create_direction requires wavelet_uri.")
        wavelet = WaveletName.from_uri(wavelet_raw)
        direction_raw = (
            payload.get("direction_text")
            or payload.get("direction")
            or payload.get("summary")
            or payload.get("title")
            or f"Direction for {ticket_id}"
        )
        direction_text = normalize_nfc_text(direction_raw, max_len=MAX_OP_CHARS, allow_newlines=True)

        conn.execute(
            """
            INSERT INTO kitchen_directions (
                ticket_id, wavelet_uri, principal_id, agent_id, session_id,
                direction_text, metadata_json, revision, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                ticket_id,
                wavelet.uri,
                actor_principal_id,
                actor_agent_id,
                actor_session_id,
                direction_text,
                canonical_json(payload),
                now_iso,
                now_iso,
            ),
        )
        return {
            "command": "create_direction",
            "ticket_id": ticket_id,
            "from_status": None,
            "status": "DIRECTED",
            "revision": 0,
            "direction_revision": 1,
            "wavelet_uri": wavelet.uri,
            "direction_text": direction_text,
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def _cmd_create_ticket(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        existing = conn.execute(
            "SELECT revision FROM kitchen_tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if existing is not None or expected_revision != 0:
            raise WaveVersionConflict(f"Ticket {ticket_id!r} version conflict on create_ticket.")

        direction_row = conn.execute(
            "SELECT wavelet_uri, principal_id, direction_text FROM kitchen_directions WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()

        wavelet_uri: Optional[str] = None
        direction_principal_id: Optional[str] = None
        if direction_row is not None:
            wavelet_uri = str(direction_row["wavelet_uri"])
            direction_principal_id = str(direction_row["principal_id"])

        if payload.get("wavelet_uri") is not None:
            parsed_uri = WaveletName.from_uri(payload["wavelet_uri"]).uri
            if wavelet_uri is not None and parsed_uri != wavelet_uri:
                raise WaveInvalidOperation("Ticket wavelet_uri conflicts with recorded direction.")
            wavelet_uri = parsed_uri

        title_raw = payload.get("title") or (
            str(direction_row["direction_text"])[:120] if direction_row is not None else ticket_id
        )
        title = normalize_nfc_text(title_raw, max_len=240, allow_newlines=False)
        wsp15_score = _validate_wsp15_score(payload.get("wsp15_score"))
        owned_files = _validate_owned_files(payload.get("owned_files"))

        conn.execute(
            """
            INSERT INTO kitchen_tickets (
                ticket_id, status, revision, wavelet_uri, title,
                wsp15_score_json, owned_files_json, direction_principal_id,
                builders_json, builder_sessions_json, metadata_json,
                created_at, updated_at
            ) VALUES (?, 'READY', 1, ?, ?, ?, ?, ?, '[]', '[]', ?, ?, ?)
            """,
            (
                ticket_id,
                wavelet_uri,
                title,
                canonical_json(wsp15_score),
                canonical_json(list(owned_files)),
                direction_principal_id,
                canonical_json({"created_by_principal": actor_principal_id}),
                now_iso,
                now_iso,
            ),
        )
        return {
            "command": "create_ticket",
            "ticket_id": ticket_id,
            "from_status": None,
            "status": "READY",
            "revision": 1,
            "wavelet_uri": wavelet_uri,
            "title": title,
            "wsp15_score": wsp15_score,
            "owned_files": list(owned_files),
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def _require_ticket(self, conn: sqlite3.Connection, ticket_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM kitchen_tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            raise WaveInvalidOperation(f"Unknown Kitchen ticket: {ticket_id!r}.")
        return row

    def _cmd_claim_ticket(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        row = self._require_ticket(conn, ticket_id)
        current_status = str(row["status"])
        current_rev = int(row["revision"])
        if current_rev != expected_revision or current_status != "READY":
            raise WaveVersionConflict(
                f"Cannot claim ticket {ticket_id!r}: status={current_status}, revision={current_rev}."
            )
        if "CLAIMED" not in KITCHEN_TRANSITIONS[current_status]:
            raise WaveInvalidOperation(f"Transition {current_status} -> CLAIMED is not permitted.")

        builder_principal = _validate_identifier(
            payload.get("builder_principal_id", actor_principal_id),
            PARTICIPANT_ID_RE,
            "builder_principal_id",
        )
        builder_agent = _validate_identifier(
            payload.get("builder_agent_id", actor_agent_id),
            PARTICIPANT_ID_RE,
            "builder_agent_id",
        )
        builder_session = _validate_identifier(
            payload.get("builder_session_id", actor_session_id),
            IDEMPOTENCY_KEY_RE,
            "builder_session_id",
        )
        if (
            builder_principal != actor_principal_id
            or builder_agent != actor_agent_id
            or builder_session != actor_session_id
        ):
            raise WaveAuthDenied("Claim builder identity must match authenticated actor.")

        raw_claim_id = payload.get("claim_id") or f"claim-{ticket_id}-{sha256_hex(idempotency_key)[:12]}"
        claim_id = _validate_identifier(raw_claim_id, IDEMPOTENCY_KEY_RE, "claim_id")

        raw_lease = payload.get("lease_expires_at")
        if raw_lease is not None:
            lease_expires_at = _validate_iso_aware(raw_lease, "lease_expires_at")
        else:
            lease_expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()

        builders = json.loads(str(row["builders_json"]))
        if builder_agent not in builders:
            builders.append(builder_agent)
        builder_sessions = json.loads(str(row["builder_sessions_json"]))
        if builder_session not in builder_sessions:
            builder_sessions.append(builder_session)

        new_rev = current_rev + 1
        cursor = conn.execute(
            """
            UPDATE kitchen_tickets
            SET status = 'CLAIMED',
                revision = ?,
                builder_principal_id = ?,
                builder_agent_id = ?,
                builder_session_id = ?,
                claim_id = ?,
                lease_expires_at = ?,
                builders_json = ?,
                builder_sessions_json = ?,
                updated_at = ?
            WHERE ticket_id = ? AND revision = ? AND status = 'READY'
            """,
            (
                new_rev,
                builder_principal,
                builder_agent,
                builder_session,
                claim_id,
                lease_expires_at,
                canonical_json(builders),
                canonical_json(builder_sessions),
                now_iso,
                ticket_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise WaveVersionConflict(f"Concurrent claim conflict on ticket {ticket_id!r}.")

        return {
            "command": "claim_ticket",
            "ticket_id": ticket_id,
            "from_status": current_status,
            "status": "CLAIMED",
            "revision": new_rev,
            "claim_id": claim_id,
            "lease_expires_at": lease_expires_at,
            "builder_principal_id": builder_principal,
            "builder_agent_id": builder_agent,
            "builder_session_id": builder_session,
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def _cmd_submit_build(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        row = self._require_ticket(conn, ticket_id)
        current_status = str(row["status"])
        current_rev = int(row["revision"])
        if current_rev != expected_revision:
            raise WaveVersionConflict(
                f"Revision mismatch on submit_build for {ticket_id!r}: expected={expected_revision}, actual={current_rev}."
            )
        if current_status not in ("CLAIMED", "BUILDING"):
            raise WaveInvalidOperation(
                f"Cannot submit_build when ticket {ticket_id!r} is in state {current_status!r}."
            )
        if current_status == "CLAIMED":
            if "BUILDING" not in KITCHEN_TRANSITIONS["CLAIMED"]:
                raise WaveInvalidOperation("Invalid transition CLAIMED -> BUILDING.")
        if "REVIEW" not in KITCHEN_TRANSITIONS["BUILDING"]:
            raise WaveInvalidOperation("Invalid transition BUILDING -> REVIEW.")

        if (
            actor_agent_id != row["builder_agent_id"]
            or actor_session_id != row["builder_session_id"]
            or actor_principal_id != row["builder_principal_id"]
        ):
            raise WaveAuthDenied("Only the active claim owner may submit_build.")

        commit_raw = payload.get("evidence_commit_sha") or payload.get("commit_sha")
        commit_sha = _validate_hex_sha(commit_raw, "evidence_commit_sha")
        test_summary = _validate_summary(payload.get("test_summary"), "test_summary")

        new_rev = current_rev + 1
        cursor = conn.execute(
            """
            UPDATE kitchen_tickets
            SET status = 'REVIEW',
                revision = ?,
                evidence_commit_sha = ?,
                test_summary = ?,
                updated_at = ?
            WHERE ticket_id = ? AND revision = ? AND status IN ('CLAIMED', 'BUILDING')
            """,
            (new_rev, commit_sha, test_summary, now_iso, ticket_id, expected_revision),
        )
        if cursor.rowcount != 1:
            raise WaveVersionConflict(f"CAS conflict on submit_build for {ticket_id!r}.")

        transition_path = (
            ["CLAIMED", "BUILDING", "REVIEW"]
            if current_status == "CLAIMED"
            else ["BUILDING", "REVIEW"]
        )
        return {
            "command": "submit_build",
            "ticket_id": ticket_id,
            "from_status": current_status,
            "status": "REVIEW",
            "transition_path": transition_path,
            "revision": new_rev,
            "evidence_commit_sha": commit_sha,
            "test_summary": test_summary,
            "builder_agent_id": actor_agent_id,
            "builder_session_id": actor_session_id,
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def _cmd_record_audit(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        row = self._require_ticket(conn, ticket_id)
        current_status = str(row["status"])
        current_rev = int(row["revision"])
        if current_rev != expected_revision:
            raise WaveVersionConflict(
                f"Revision mismatch on record_audit for {ticket_id!r}: expected={expected_revision}, actual={current_rev}."
            )
        if current_status != "REVIEW":
            raise WaveInvalidOperation(
                f"Cannot record_audit when ticket {ticket_id!r} is in state {current_status!r}."
            )

        auditor_agent = _validate_identifier(
            payload.get("auditor_agent_id", actor_agent_id),
            PARTICIPANT_ID_RE,
            "auditor_agent_id",
        )
        auditor_session = _validate_identifier(
            payload.get("auditor_session_id", actor_session_id),
            IDEMPOTENCY_KEY_RE,
            "auditor_session_id",
        )
        auditor_principal = _validate_identifier(
            payload.get("auditor_principal_id", actor_principal_id),
            PARTICIPANT_ID_RE,
            "auditor_principal_id",
        )
        if (
            auditor_agent != actor_agent_id
            or auditor_session != actor_session_id
            or auditor_principal != actor_principal_id
        ):
            raise WaveAuthDenied("Auditor identity must match authenticated actor.")

        builders = json.loads(str(row["builders_json"]))
        builder_sessions = json.loads(str(row["builder_sessions_json"]))
        if auditor_agent == row["builder_agent_id"] or auditor_agent in builders:
            raise WaveAuthDenied("Self-audit forbidden: auditor_agent_id matches builder.")
        if auditor_session == row["builder_session_id"] or auditor_session in builder_sessions:
            raise WaveAuthDenied("Self-audit forbidden: auditor_session_id matches builder session.")

        verdict_raw = payload.get("verdict")
        if not isinstance(verdict_raw, str) or verdict_raw not in _VERDICT_TO_STATUS:
            raise WaveInvalidOperation("record_audit requires verdict in {'PASS', 'REQUEST_CHANGES'}.")
        next_status = _VERDICT_TO_STATUS[verdict_raw]
        if next_status not in KITCHEN_TRANSITIONS["REVIEW"]:
            raise WaveInvalidOperation(f"Transition REVIEW -> {next_status} is not permitted.")

        audit_notes = _validate_summary(
            payload.get("notes", payload.get("audit_summary", "")),
            "audit_notes",
            allow_empty=True,
        )

        new_rev = current_rev + 1
        cursor = conn.execute(
            """
            UPDATE kitchen_tickets
            SET status = ?,
                revision = ?,
                auditor_principal_id = ?,
                auditor_agent_id = ?,
                auditor_session_id = ?,
                audit_verdict = ?,
                audit_notes = ?,
                updated_at = ?
            WHERE ticket_id = ? AND revision = ? AND status = 'REVIEW'
            """,
            (
                next_status,
                new_rev,
                auditor_principal,
                auditor_agent,
                auditor_session,
                verdict_raw,
                audit_notes,
                now_iso,
                ticket_id,
                expected_revision,
            ),
        )
        if cursor.rowcount != 1:
            raise WaveVersionConflict(f"CAS conflict on record_audit for {ticket_id!r}.")

        return {
            "command": "record_audit",
            "ticket_id": ticket_id,
            "from_status": current_status,
            "status": next_status,
            "revision": new_rev,
            "verdict": verdict_raw,
            "audit_notes": audit_notes,
            "auditor_principal_id": auditor_principal,
            "auditor_agent_id": auditor_agent,
            "auditor_session_id": auditor_session,
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def _cmd_complete_ticket(
        self,
        conn: sqlite3.Connection,
        *,
        ticket_id: str,
        actor_principal_id: str,
        actor_agent_id: str,
        actor_session_id: str,
        expected_revision: int,
        idempotency_key: str,
        payload: Dict[str, Any],
        now_iso: str,
    ) -> Dict[str, Any]:
        row = self._require_ticket(conn, ticket_id)
        current_status = str(row["status"])
        current_rev = int(row["revision"])
        if current_rev != expected_revision:
            raise WaveVersionConflict(
                f"Revision mismatch on complete_ticket for {ticket_id!r}: expected={expected_revision}, actual={current_rev}."
            )
        if current_status != "VERIFIED" or "INTEGRATED" not in KITCHEN_TRANSITIONS["VERIFIED"]:
            raise WaveInvalidOperation(
                f"Cannot complete_ticket when ticket {ticket_id!r} is in state {current_status!r}."
            )
        if row["audit_verdict"] != "PASS" or not row["auditor_agent_id"]:
            raise WaveAuthDenied("Verified independent audit PASS required before integration.")
        if row["auditor_agent_id"] == row["builder_agent_id"]:
            raise WaveAuthDenied("Self-audit completion blocked.")

        integration_sha: Optional[str] = None
        if payload.get("integration_commit_sha") is not None:
            integration_sha = _validate_hex_sha(payload["integration_commit_sha"], "integration_commit_sha")

        new_rev = current_rev + 1
        cursor = conn.execute(
            """
            UPDATE kitchen_tickets
            SET status = 'INTEGRATED',
                revision = ?,
                integration_commit_sha = COALESCE(?, integration_commit_sha),
                updated_at = ?
            WHERE ticket_id = ? AND revision = ? AND status = 'VERIFIED'
            """,
            (new_rev, integration_sha, now_iso, ticket_id, expected_revision),
        )
        if cursor.rowcount != 1:
            raise WaveVersionConflict(f"CAS conflict on complete_ticket for {ticket_id!r}.")

        return {
            "command": "complete_ticket",
            "ticket_id": ticket_id,
            "from_status": current_status,
            "status": "INTEGRATED",
            "revision": new_rev,
            "integration_commit_sha": integration_sha,
            "actor_principal_id": actor_principal_id,
            "actor_agent_id": actor_agent_id,
            "actor_session_id": actor_session_id,
            "idempotency_key": idempotency_key,
            "recorded_at": now_iso,
        }

    def get_ticket_state(self, ticket_id: str) -> Dict[str, Any]:
        clean_ticket_id = _validate_identifier(ticket_id, RESOURCE_ID_RE, "ticket_id")
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM kitchen_tickets WHERE ticket_id = ?",
                (clean_ticket_id,),
            ).fetchone()
            if row is None:
                direction_row = conn.execute(
                    "SELECT * FROM kitchen_directions WHERE ticket_id = ?",
                    (clean_ticket_id,),
                ).fetchone()
                if direction_row is not None:
                    return {
                        "ticket_id": clean_ticket_id,
                        "status": "DIRECTED",
                        "revision": 0,
                        "wavelet_uri": str(direction_row["wavelet_uri"]),
                        "direction_text": str(direction_row["direction_text"]),
                        "direction_principal_id": str(direction_row["principal_id"]),
                        "created_at": str(direction_row["created_at"]),
                        "updated_at": str(direction_row["updated_at"]),
                    }
                raise WaveInvalidOperation(f"Unknown Kitchen ticket: {clean_ticket_id!r}.")

            receipt_rows = conn.execute(
                "SELECT receipt_json FROM kitchen_receipts WHERE ticket_id = ? ORDER BY seq ASC",
                (clean_ticket_id,),
            ).fetchall()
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
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
                "receipt_count": len(receipt_rows),
            }

    def list_ticket_ids(self) -> List[str]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT ticket_id FROM kitchen_tickets ORDER BY created_at ASC, ticket_id ASC"
            ).fetchall()
            return [str(r["ticket_id"]) for r in rows]

    @staticmethod
    def evaluate_chat_message_for_authority(blip_text: str) -> Dict[str, Any]:
        """Data-plane invariant: chat blips and prompt text never authorize state changes."""
        _ = blip_text
        return {"execution_authorized": False}

    def to_gadget_state(self, ticket_id: str) -> Dict[str, Any]:
        """Project bounded, prototype-safe gadget state for one Kitchen ticket."""
        state = self.get_ticket_state(ticket_id)
        status = state["status"]
        allowed = list(KITCHEN_TRANSITIONS.get(status, ())) if status in KITCHEN_STATES else []
        gadget: Dict[str, Any] = {
            "schema_version": "kitchen.gadget.v1",
            "gadget_kind": "kitchen_ticket",
            "read_only": True,
            "ticket_id": state["ticket_id"],
            "status": status,
            "revision": state["revision"],
            "wavelet_uri": state.get("wavelet_uri"),
            "title": state.get("title", state["ticket_id"]),
            "wsp15_score": state.get("wsp15_score", {}),
            "owned_files": list(state.get("owned_files", ()))[:MAX_JSON_ITEMS],
            "claim_id": state.get("claim_id"),
            "builder_agent_id": state.get("builder_agent_id"),
            "evidence_commit_sha": state.get("evidence_commit_sha"),
            "auditor_agent_id": state.get("auditor_agent_id"),
            "audit_verdict": state.get("audit_verdict"),
            "allowed_transitions": allowed,
            "updated_at": state.get("updated_at"),
        }
        assert_no_prototype_keys(gadget)
        return gadget


__all__ = [
    "KITCHEN_COMMANDS",
    "KitchenWaveWorkflow",
]
