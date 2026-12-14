"""Frozen wave.v1 data contracts, validation invariants, and port interfaces.

Zero-tenant portable boundary: contains no FoundUp identifiers, host URLs,
or standalone canary tokens. Implements clean-room contracts grounded in
Apache Wave e4cb87ffce3b7c65832ffefae22835c64724adbd (Apache-2.0 concepts)
and FoundUps FMA-06 / WSP_97 security invariants.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, runtime_checkable

WAVE_CONTRACT_VERSION = "wave.v1"

MAX_OP_CHARS = 4000
MAX_DRAFT_CHARS = 4000
MAX_OT_LAG = 256
MAX_GRANT_SECONDS = 3600
MAX_BLIPS_PER_WAVELET = 500
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_JSON_DEPTH = 16
MAX_JSON_ITEMS = 256

TENANT_RE = re.compile(r"^(?:mall|[a-z][a-z0-9_]{0,63})$")
RESOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,159}$")
THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
PARTICIPANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._@-]{0,127}$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$")
HEX_REVISION_RE = re.compile(r"^[a-f0-9]{7,64}$")

FORBIDDEN_KEY_NAMES = frozenset({"__proto__", "constructor", "prototype"})
TRAVERSAL_MARKERS = ("..", "./", "\\", "%2e", "%2f", "%5c", "\x00")

AUDIENCE_POLICIES = frozenset({"public", "member", "steward", "private_principal"})
PARTICIPANT_KINDS = frozenset({"human", "agent_0102", "system"})
ALLOWED_ROLES = frozenset({"owner", "curator", "contributor", "stakeholder", "public_visitor"})
KITCHEN_STATES = ("READY", "CLAIMED", "BUILDING", "REVIEW", "VERIFIED", "INTEGRATED")
KITCHEN_TRANSITIONS: Mapping[str, Tuple[str, ...]] = {
    "READY": ("CLAIMED",),
    "CLAIMED": ("BUILDING", "READY"),
    "BUILDING": ("REVIEW",),
    "REVIEW": ("VERIFIED", "BUILDING"),
    "VERIFIED": ("INTEGRATED",),
    "INTEGRATED": (),
}

READ_ROLES = frozenset({"owner", "curator", "contributor", "stakeholder", "public_visitor"})
WRITE_ROLES = frozenset({"owner", "curator", "contributor"})


class WaveAction(str, Enum):
    READ_ROOM = "READ_ROOM"
    READ_DELTAS = "READ_DELTAS"
    READ_HISTORY = "READ_HISTORY"
    SEARCH = "SEARCH"
    READ_DRAFT = "READ_DRAFT"
    WRITE_DRAFT = "WRITE_DRAFT"
    POST_BLIP = "POST_BLIP"
    EDIT_BLIP = "EDIT_BLIP"
    SET_GADGET = "SET_GADGET"
    ADD_ATTACHMENT = "ADD_ATTACHMENT"
    EXPORT = "EXPORT"
    SUBSCRIBE = "SUBSCRIBE"
    READ_ATTACHMENT = "READ_ATTACHMENT"
    MANAGE_MEMBERSHIP = "MANAGE_MEMBERSHIP"


WAVE_ACTIONS = frozenset(action.value for action in WaveAction)


class WaveError(Exception):
    """Base fail-closed error for wave.v1."""

    code: str = "WAVE_ERROR"
    http_status: int = 400


class WaveAuthDenied(WaveError):
    code = "DENIED_OR_UNAVAILABLE"
    http_status = 403


class WaveRevokedError(WaveAuthDenied):
    code = "REVOKED"
    http_status = 403


class WaveVersionConflict(WaveError):
    code = "VERSION_CONFLICT"
    http_status = 409


class WaveIdempotencyConflict(WaveError):
    code = "IDEMPOTENCY_KEY_CONFLICT"
    http_status = 409


class WaveInvalidOperation(WaveError):
    code = "INVALID_OPERATION"
    http_status = 400


class WaveBoundaryViolation(WaveError):
    code = "STORAGE_BOUNDARY_VIOLATION"
    http_status = 403


def _reject_control_chars(value: str, *, allow_newlines: bool = False) -> None:
    for ch in value:
        code = ord(ch)
        if code < 32:
            if allow_newlines and ch in ("\n", "\t"):
                continue
            raise WaveInvalidOperation("Control characters are forbidden.")
        if 0xD800 <= code <= 0xDFFF:
            raise WaveInvalidOperation("Lone UTF-16 surrogates are forbidden.")


def normalize_nfc_text(value: Any, *, max_len: int = MAX_OP_CHARS, allow_newlines: bool = True, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise WaveInvalidOperation("Expected string payload.")
    _reject_control_chars(value, allow_newlines=allow_newlines)
    normalized = unicodedata.normalize("NFC", value)
    if not allow_empty and not normalized:
        raise WaveInvalidOperation("Text payload must not be empty.")
    if len(normalized) > max_len:
        raise WaveInvalidOperation(f"Text payload exceeds max length {max_len}.")
    return normalized


def _validate_identifier(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not value:
        raise WaveInvalidOperation(f"Missing {label}.")
    lowered = value.lower()
    if value in FORBIDDEN_KEY_NAMES or lowered in FORBIDDEN_KEY_NAMES:
        raise WaveInvalidOperation(f"Forbidden key identifier for {label}.")
    for marker in TRAVERSAL_MARKERS:
        if marker in lowered:
            raise WaveInvalidOperation(f"Illegal traversal or escape sequence in {label}.")
    if "//" in value or not pattern.match(value):
        raise WaveInvalidOperation(f"Invalid {label} syntax.")
    return value


def assert_no_prototype_keys(obj: Any, *, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise WaveInvalidOperation("Nested structure exceeds maximum depth.")
    if isinstance(obj, Mapping):
        if len(obj) > MAX_JSON_ITEMS:
            raise WaveInvalidOperation("Mapping exceeds maximum item bound.")
        for k, v in obj.items():
            if not isinstance(k, str):
                raise WaveInvalidOperation("Mapping keys must be strings.")
            if k in FORBIDDEN_KEY_NAMES or k.lower() in FORBIDDEN_KEY_NAMES:
                raise WaveInvalidOperation("Forbidden prototype property key.")
            assert_no_prototype_keys(v, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        if len(obj) > MAX_JSON_ITEMS:
            raise WaveInvalidOperation("Sequence exceeds maximum item bound.")
        for item in obj:
            assert_no_prototype_keys(item, depth=depth + 1)
    elif isinstance(obj, (str, int, float, bool)) or obj is None:
        if isinstance(obj, str):
            _reject_control_chars(obj, allow_newlines=True)
    else:
        raise WaveInvalidOperation(f"Unsupported payload type: {type(obj).__name__}.")


def validate_storage_boundary(target: str, denied_prefixes: Sequence[str] = ()) -> None:
    """Host-supplied boundary check preventing writes/reads into public/untrusted sinks."""
    if not isinstance(target, str) or not target.strip():
        raise WaveBoundaryViolation("Storage target must be a non-empty identifier.")
    norm = target.strip().lower()
    for prefix in denied_prefixes:
        if prefix and norm.startswith(prefix.lower()):
            raise WaveBoundaryViolation(f"Target violates storage boundary prefix {prefix!r}.")


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(raw: str | bytes) -> str:
    payload = raw.encode("utf-8") if isinstance(raw, str) else raw
    return hashlib.sha256(payload).hexdigest()


def genesis_hash(wavelet_uri: str) -> str:
    return sha256_hex(f"{WAVE_CONTRACT_VERSION}:genesis:{wavelet_uri}")


def compute_step_hash(
    prev_hash: str,
    wavelet_uri: str,
    server_version: int,
    actor_id: str,
    client_op_id: str,
    base_version: int,
    canonical_ops: Any,
    post_state_digest: str,
) -> str:
    frame = canonical_json([
        prev_hash,
        wavelet_uri,
        server_version,
        actor_id,
        client_op_id,
        base_version,
        canonical_ops,
        post_state_digest,
    ])
    return sha256_hex(frame)


@dataclass(frozen=True, slots=True)
class WaveletName:
    """Collision-free composite identity bound to tenant, resource, policy, and thread."""

    tenant_id: str
    context_resource_id: str
    audience_policy: str
    thread_id: str = "main"

    def __post_init__(self) -> None:
        _validate_identifier(self.tenant_id, TENANT_RE, "tenant_id")
        _validate_identifier(self.context_resource_id, RESOURCE_ID_RE, "context_resource_id")
        if self.audience_policy not in AUDIENCE_POLICIES:
            raise WaveInvalidOperation("Invalid audience_policy.")
        _validate_identifier(self.thread_id, THREAD_ID_RE, "thread_id")

    @property
    def uri(self) -> str:
        return f"wave://{self.tenant_id}/{self.context_resource_id}/{self.audience_policy}/{self.thread_id}"

    @classmethod
    def from_uri(cls, uri: str) -> "WaveletName":
        if not isinstance(uri, str) or not uri.startswith("wave://"):
            raise WaveInvalidOperation("Invalid wavelet URI scheme.")
        parts = uri[len("wave://"):].split("/")
        if len(parts) != 4:
            raise WaveInvalidOperation("Wavelet URI must have 4 segments.")
        return cls(
            tenant_id=parts[0],
            context_resource_id=parts[1],
            audience_policy=parts[2],
            thread_id=parts[3],
        )

    def to_dict(self) -> Dict[str, str]:
        return {
            "tenant_id": self.tenant_id,
            "context_resource_id": self.context_resource_id,
            "audience_policy": self.audience_policy,
            "thread_id": self.thread_id,
            "uri": self.uri,
        }


@dataclass(frozen=True, slots=True)
class SourceAnchor:
    """Provenance anchor binding a WAVE thread/blip/draft to exact source depth/revision."""

    foundup_id: str
    tile_id: str
    level: int = 0
    source_revision: Optional[str] = None
    anchor_ref: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_identifier(self.foundup_id, TENANT_RE, "foundup_id")
        _validate_identifier(self.tile_id, RESOURCE_ID_RE, "tile_id")
        if type(self.level) is not int or self.level < 0 or self.level > 64:
            raise WaveInvalidOperation("Invalid level in SourceAnchor.")
        if self.source_revision is not None and not HEX_REVISION_RE.match(self.source_revision):
            raise WaveInvalidOperation("Invalid source_revision format.")
        if self.anchor_ref is not None:
            normalize_nfc_text(self.anchor_ref, max_len=160, allow_newlines=False)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "foundup_id": self.foundup_id,
            "tile_id": self.tile_id,
            "level": self.level,
        }
        if self.source_revision is not None:
            out["source_revision"] = self.source_revision
        if self.anchor_ref is not None:
            out["anchor_ref"] = self.anchor_ref
        return out


@dataclass(frozen=True, slots=True)
class Participant:
    participant_id: str
    kind: str
    role: str
    session_id: Optional[str] = None
    delegated_by: Optional[str] = None

    def __post_init__(self) -> None:
        _validate_identifier(self.participant_id, PARTICIPANT_ID_RE, "participant_id")
        if self.kind not in PARTICIPANT_KINDS:
            raise WaveInvalidOperation("Invalid participant kind.")
        if self.role not in ALLOWED_ROLES:
            raise WaveInvalidOperation("Invalid participant role.")
        if self.session_id is not None:
            _validate_identifier(self.session_id, IDEMPOTENCY_KEY_RE, "session_id")
        if self.delegated_by is not None:
            _validate_identifier(self.delegated_by, PARTICIPANT_ID_RE, "delegated_by")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "participant_id": self.participant_id,
            "kind": self.kind,
            "role": self.role,
            "session_id": self.session_id,
            "delegated_by": self.delegated_by,
        }


@dataclass(frozen=True, slots=True)
class TextOpComponent:
    """Canonical OT text component over NFC Unicode scalar indices."""

    kind: str  # "retain" | "insert" | "delete"
    value: Any

    def __post_init__(self) -> None:
        if self.kind in ("retain", "delete"):
            if type(self.value) is not int or self.value <= 0:
                raise WaveInvalidOperation(f"{self.kind} count must be positive integer.")
        elif self.kind == "insert":
            normalize_nfc_text(self.value, max_len=MAX_OP_CHARS, allow_newlines=True)
        else:
            raise WaveInvalidOperation(f"Invalid TextOpComponent kind: {self.kind!r}.")

    def to_wire(self) -> List[Any]:
        return [self.kind, self.value]


@dataclass(frozen=True, slots=True)
class HashedVersion:
    version: int
    history_hash: str

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version < 0:
            raise WaveInvalidOperation("Version must be non-negative integer.")
        if not HEX_REVISION_RE.match(self.history_hash):
            raise WaveInvalidOperation("Invalid history_hash format.")

    def to_dict(self) -> Dict[str, Any]:
        return {"version": self.version, "history_hash": self.history_hash}


@dataclass(frozen=True, slots=True)
class WaveletDelta:
    wavelet_name: WaveletName
    base_version: int
    actor_id: str
    actor_kind: str
    client_op_id: str
    ops: Tuple[Mapping[str, Any], ...]
    source_anchor: Optional[SourceAnchor] = None

    def __post_init__(self) -> None:
        if type(self.base_version) is not int or self.base_version < 0:
            raise WaveInvalidOperation("base_version must be non-negative integer.")
        _validate_identifier(self.actor_id, PARTICIPANT_ID_RE, "actor_id")
        if self.actor_kind not in PARTICIPANT_KINDS:
            raise WaveInvalidOperation("Invalid actor_kind.")
        _validate_identifier(self.client_op_id, IDEMPOTENCY_KEY_RE, "client_op_id")
        if not self.ops or len(self.ops) > MAX_JSON_ITEMS:
            raise WaveInvalidOperation("Delta ops must be a non-empty bounded sequence.")
        for op in self.ops:
            assert_no_prototype_keys(op)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "wavelet_uri": self.wavelet_name.uri,
            "base_version": self.base_version,
            "actor_id": self.actor_id,
            "actor_kind": self.actor_kind,
            "client_op_id": self.client_op_id,
            "ops": [dict(o) for o in self.ops],
            "source_anchor": self.source_anchor.to_dict() if self.source_anchor else None,
        }


@dataclass(frozen=True, slots=True)
class WaveletSnapshot:
    schema_version: str
    wavelet_name: WaveletName
    version: int
    history_hash: str
    root_thread_id: str
    participants: Tuple[Dict[str, Any], ...]
    blips: Dict[str, Dict[str, Any]]
    threads: Dict[str, Dict[str, Any]]
    attachments: Tuple[Dict[str, Any], ...] = ()
    gadgets: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "wavelet": self.wavelet_name.to_dict(),
            "version": self.version,
            "history_hash": self.history_hash,
            "root_thread_id": self.root_thread_id,
            "participants": list(self.participants),
            "blips": self.blips,
            "threads": self.threads,
            "attachments": list(self.attachments),
            "gadgets": self.gadgets,
        }


@runtime_checkable
class WaveEnginePort(Protocol):
    def apply_delta(self, delta: WaveletDelta, *, server_time_iso: str) -> Dict[str, Any]:
        ...

    def snapshot(self) -> WaveletSnapshot:
        ...

    def replay_to_version(self, target_version: int) -> WaveletSnapshot:
        ...

    def catch_up(self, since_version: int) -> List[Dict[str, Any]]:
        ...


@runtime_checkable
class WavePersistencePort(Protocol):
    def ensure_wavelet(self, name: WaveletName) -> HashedVersion:
        ...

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
        ...

    def load_deltas(self, wavelet_uri: str, *, since_version: int = 0) -> List[Dict[str, Any]]:
        ...

    def save_draft(
        self,
        *,
        principal_id: str,
        wavelet_uri: str,
        anchor_key: str,
        body: str,
    ) -> Dict[str, Any]:
        ...

    def read_draft(
        self,
        *,
        principal_id: str,
        wavelet_uri: str,
        anchor_key: str,
    ) -> str:
        ...

    def clear_drafts(self, *, principal_id: str, wavelet_uri: Optional[str] = None) -> None:
        ...


@runtime_checkable
class WaveAuthPort(Protocol):
    def grant(
        self,
        *,
        principal_id: str,
        tenant_id: str,
        wavelet_uri: str,
        role: str,
        ttl_seconds: int = MAX_GRANT_SECONDS,
        can_reply_inline: bool = False,
        resource_owner_tenant: Optional[str] = None,
    ) -> Dict[str, Any]:
        ...

    def revoke(
        self,
        *,
        principal_id: str,
        tenant_id: Optional[str] = None,
        wavelet_uri: Optional[str] = None,
    ) -> Dict[str, Any]:
        ...

    def authorize_wave_action(
        self,
        *,
        principal_id: Optional[str],
        name: WaveletName,
        action: WaveAction | str,
        resource_owner_tenant: Optional[str] = None,
        target_author_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ...


@runtime_checkable
class KitchenAuthorityPort(Protocol):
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
        ...

    def get_ticket_state(self, ticket_id: str) -> Dict[str, Any]:
        ...
