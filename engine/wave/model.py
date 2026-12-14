"""Portable wave.v1 Wavelet, Blip, inline thread, and hash-chained delta engine.

Zero-tenant stdlib implementation of contracts.WaveEnginePort grounded in
Apache Wave (Apache-2.0) concurrency control and HashedVersion concepts.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .contracts import (
    FORBIDDEN_KEY_NAMES,
    HEX_REVISION_RE,
    MAX_ATTACHMENT_BYTES,
    MAX_BLIPS_PER_WAVELET,
    MAX_OP_CHARS,
    MAX_OT_LAG,
    PARTICIPANT_ID_RE,
    RESOURCE_ID_RE,
    THREAD_ID_RE,
    TRAVERSAL_MARKERS,
    WAVE_CONTRACT_VERSION,
    HashedVersion,
    Participant,
    SourceAnchor,
    WaveEnginePort,
    WaveIdempotencyConflict,
    WaveInvalidOperation,
    WaveVersionConflict,
    WaveletDelta,
    WaveletName,
    WaveletSnapshot,
    assert_no_prototype_keys,
    canonical_json,
    compute_step_hash,
    genesis_hash,
    normalize_nfc_text,
    sha256_hex,
)
from .ot import (
    TextOpComponent,
    apply_text_op,
    parse_text_op,
    serialize_text_op,
    text_op_base_length,
    transform_span,
    transform_text_ops,
)

MIME_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$")
SHA256_HEX_RE = re.compile(r"^[a-f0-9]{64}$")
MAX_TITLE_CHARS = 240
MAX_FILENAME_CHARS = 255


def _validate_id(value: Any, pattern: re.Pattern[str], label: str) -> str:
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


def _validate_filename(value: Any) -> str:
    filename = normalize_nfc_text(value, max_len=MAX_FILENAME_CHARS, allow_newlines=False)
    if filename != filename.strip():
        raise WaveInvalidOperation("Attachment filename must not have leading/trailing whitespace.")
    lowered = filename.lower()
    if filename in FORBIDDEN_KEY_NAMES or lowered in FORBIDDEN_KEY_NAMES:
        raise WaveInvalidOperation("Forbidden attachment filename.")
    if filename in (".", "..") or "/" in filename:
        raise WaveInvalidOperation("Attachment filename must be a plain filename without paths.")
    for marker in TRAVERSAL_MARKERS:
        if marker in lowered:
            raise WaveInvalidOperation("Illegal traversal sequence in attachment filename.")
    return filename


def _validate_mime_type(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise WaveInvalidOperation("Missing attachment mime_type.")
    if value != value.strip() or len(value) > 127:
        raise WaveInvalidOperation("Invalid attachment mime_type.")
    lowered = value.lower()
    if not MIME_TYPE_RE.match(lowered):
        raise WaveInvalidOperation("Invalid attachment mime_type syntax.")
    return lowered


def _validate_json_inert(value: Any) -> Any:
    """Validate and deep-clone inert JSON-compatible data (rejecting NaN/Inf and prototype keys)."""
    assert_no_prototype_keys(value)
    if isinstance(value, Mapping):
        return {str(k): _validate_json_inert(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_validate_json_inert(item) for item in value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WaveInvalidOperation("Non-finite float values are forbidden.")
        return value
    return value


def _parse_source_anchor(raw: Any) -> Optional[SourceAnchor]:
    if raw is None:
        return None
    if isinstance(raw, SourceAnchor):
        return raw
    if not isinstance(raw, Mapping):
        raise WaveInvalidOperation("Invalid source_anchor payload.")
    return SourceAnchor(
        foundup_id=raw["foundup_id"],
        tile_id=raw["tile_id"],
        level=raw.get("level", 0),
        source_revision=raw.get("source_revision"),
        anchor_ref=raw.get("anchor_ref"),
    )


class WaveletEngine(WaveEnginePort):
    """Stateful deterministic WAVE wavelet engine with TP1 OT and SHA-256 hash chain."""

    def __init__(self, wavelet_name: WaveletName) -> None:
        if not isinstance(wavelet_name, WaveletName):
            raise WaveInvalidOperation("wavelet_name must be a WaveletName instance.")
        self.wavelet_name = wavelet_name
        self.root_thread_id = wavelet_name.thread_id
        self.version: int = 0
        self.history_hash: str = genesis_hash(wavelet_name.uri)

        self._participants: Dict[str, Dict[str, Any]] = {}
        self._blips: Dict[str, Dict[str, Any]] = {}
        self._threads: Dict[str, Dict[str, Any]] = {
            self.root_thread_id: {
                "thread_id": self.root_thread_id,
                "kind": "root",
                "parent_blip_id": None,
                "start_offset": None,
                "end_offset": None,
                "collapsed": False,
                "orphan_reason": None,
                "blip_ids": [],
            }
        }
        self._attachments: List[Dict[str, Any]] = []
        self._attachment_ids: set[str] = set()
        self._gadgets: Dict[str, Dict[str, Any]] = {}
        self._history: List[Dict[str, Any]] = []
        self._seen_ops: Dict[Tuple[str, str], Tuple[str, Dict[str, Any]]] = {}

    @property
    def hashed_version(self) -> HashedVersion:
        return HashedVersion(version=self.version, history_hash=self.history_hash)

    def _build_snapshot(
        self,
        *,
        version: int,
        history_hash: str,
        participants: Mapping[str, Dict[str, Any]],
        blips: Mapping[str, Dict[str, Any]],
        threads: Mapping[str, Dict[str, Any]],
        attachments: Sequence[Dict[str, Any]],
        gadgets: Mapping[str, Dict[str, Any]],
    ) -> WaveletSnapshot:
        sorted_participants = tuple(
            copy.deepcopy(participants[pid]) for pid in sorted(participants.keys())
        )
        return WaveletSnapshot(
            schema_version=WAVE_CONTRACT_VERSION,
            wavelet_name=self.wavelet_name,
            version=version,
            history_hash=history_hash,
            root_thread_id=self.root_thread_id,
            participants=sorted_participants,
            blips=copy.deepcopy(dict(blips)),
            threads=copy.deepcopy(dict(threads)),
            attachments=tuple(copy.deepcopy(item) for item in attachments),
            gadgets=copy.deepcopy(dict(gadgets)),
        )

    def snapshot(self) -> WaveletSnapshot:
        return self._build_snapshot(
            version=self.version,
            history_hash=self.history_hash,
            participants=self._participants,
            blips=self._blips,
            threads=self._threads,
            attachments=self._attachments,
            gadgets=self._gadgets,
        )

    def _intervening_edit_ops(
        self, since_version: int, blip_id: str
    ) -> List[Tuple[List[TextOpComponent], Tuple[str, str]]]:
        """Collect committed TextOps targeting blip_id across versions (since_version, self.version]."""
        edits: List[Tuple[List[TextOpComponent], Tuple[str, str]]] = []
        for rec in self._history[since_version:]:
            tie = (rec["actor_id"], rec["client_op_id"])
            for applied_op in rec["applied_ops"]:
                if applied_op.get("kind") == "edit_blip" and applied_op.get("blip_id") == blip_id:
                    edits.append((parse_text_op(applied_op["text_op"]), tie))
        return edits

    def _execute_delta_ops(
        self,
        delta: WaveletDelta,
        *,
        new_version: int,
        server_time_iso: str,
        participants: Dict[str, Dict[str, Any]],
        blips: Dict[str, Dict[str, Any]],
        threads: Dict[str, Dict[str, Any]],
        attachments: List[Dict[str, Any]],
        attachment_ids: set[str],
        gadgets: Dict[str, Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Validate and apply all ops in delta onto working state copies.

        Returns (canonical_submitted_ops, applied_ops).
        """
        submitted_ops: List[Dict[str, Any]] = []
        applied_ops: List[Dict[str, Any]] = []
        delta_tie = (delta.actor_id, delta.client_op_id)
        created_in_delta: set[str] = set()
        intervening_cache: Dict[str, List[Tuple[List[TextOpComponent], Tuple[str, str]]]] = {}

        for raw_op in delta.ops:
            if not isinstance(raw_op, Mapping):
                raise WaveInvalidOperation("Each delta op must be a mapping.")
            assert_no_prototype_keys(raw_op)
            kind = raw_op.get("kind")
            if not isinstance(kind, str) or not kind:
                raise WaveInvalidOperation("Delta op missing 'kind'.")

            if kind == "add_participant":
                p_raw = raw_op.get("participant")
                if not isinstance(p_raw, Mapping):
                    raise WaveInvalidOperation("add_participant requires a 'participant' mapping.")
                participant = Participant(
                    participant_id=p_raw.get("participant_id"),
                    kind=p_raw.get("kind"),
                    role=p_raw.get("role"),
                    session_id=p_raw.get("session_id"),
                    delegated_by=p_raw.get("delegated_by"),
                )
                p_dict = participant.to_dict()
                participants[participant.participant_id] = p_dict
                op_canon = {"kind": "add_participant", "participant": copy.deepcopy(p_dict)}
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            elif kind == "remove_participant":
                pid = _validate_id(raw_op.get("participant_id"), PARTICIPANT_ID_RE, "participant_id")
                if pid not in participants:
                    raise WaveInvalidOperation(f"Participant {pid!r} not found.")
                del participants[pid]
                op_canon = {"kind": "remove_participant", "participant_id": pid}
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            elif kind == "create_blip":
                blip_id = _validate_id(raw_op.get("blip_id"), RESOURCE_ID_RE, "blip_id")
                if blip_id in blips:
                    raise WaveInvalidOperation(f"Blip {blip_id!r} already exists.")
                if len(blips) >= MAX_BLIPS_PER_WAVELET:
                    raise WaveInvalidOperation("Wavelet blip limit reached.")
                thread_id_raw = raw_op.get("thread_id", self.root_thread_id)
                thread_id = _validate_id(thread_id_raw, THREAD_ID_RE, "thread_id")
                body = normalize_nfc_text(
                    raw_op.get("body"),
                    max_len=MAX_OP_CHARS,
                    allow_newlines=True,
                    allow_empty=True,
                )
                title_raw = raw_op.get("title")
                title = (
                    normalize_nfc_text(
                        title_raw,
                        max_len=MAX_TITLE_CHARS,
                        allow_newlines=False,
                        allow_empty=True,
                    )
                    if title_raw is not None
                    else ""
                )
                if thread_id not in threads:
                    threads[thread_id] = {
                        "thread_id": thread_id,
                        "kind": "root" if thread_id == self.root_thread_id else "thread",
                        "parent_blip_id": None,
                        "start_offset": None,
                        "end_offset": None,
                        "collapsed": False,
                        "orphan_reason": None,
                        "blip_ids": [],
                    }
                threads[thread_id]["blip_ids"].append(blip_id)
                blips[blip_id] = {
                    "blip_id": blip_id,
                    "thread_id": thread_id,
                    "author_id": delta.actor_id,
                    "author_kind": delta.actor_kind,
                    "title": title,
                    "body": body,
                    "created_version": new_version,
                    "version": new_version,
                    "created_at": server_time_iso,
                    "updated_at": server_time_iso,
                    "last_editor_id": delta.actor_id,
                    "inline_thread_ids": [],
                    "tombstone": False,
                }
                created_in_delta.add(blip_id)
                op_canon: Dict[str, Any] = {
                    "kind": "create_blip",
                    "blip_id": blip_id,
                    "thread_id": thread_id,
                    "body": body,
                }
                if title_raw is not None:
                    op_canon["title"] = title
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            elif kind == "edit_blip":
                blip_id = _validate_id(raw_op.get("blip_id"), RESOURCE_ID_RE, "blip_id")
                if blip_id not in blips:
                    raise WaveInvalidOperation(f"Blip {blip_id!r} not found.")
                blip = blips[blip_id]
                client_op = parse_text_op(raw_op.get("text_op"))
                serialized_client = serialize_text_op(client_op)

                if blip_id not in created_in_delta:
                    if blip["created_version"] > delta.base_version:
                        raise WaveVersionConflict(
                            f"Blip {blip_id!r} created at v{blip['created_version']} "
                            f"after base_version {delta.base_version}."
                        )
                    if delta.base_version < self.version:
                        if blip_id not in intervening_cache:
                            intervening_cache[blip_id] = self._intervening_edit_ops(
                                delta.base_version, blip_id
                            )
                        intervening = intervening_cache[blip_id]
                        transformed_op = client_op
                        for idx, (srv_op, srv_tie) in enumerate(intervening):
                            transformed_op, srv_after = transform_text_ops(
                                transformed_op, srv_op, delta_tie, srv_tie
                            )
                            intervening[idx] = (srv_after, srv_tie)
                    else:
                        transformed_op = client_op
                else:
                    transformed_op = client_op

                new_body = apply_text_op(blip["body"], transformed_op)
                blip["body"] = new_body
                blip["version"] = new_version
                blip["updated_at"] = server_time_iso
                blip["last_editor_id"] = delta.actor_id

                for inline_tid in blip["inline_thread_ids"]:
                    thread = threads[inline_tid]
                    if thread["collapsed"]:
                        new_s, new_e, _ = transform_span(
                            thread["start_offset"],
                            thread["end_offset"],
                            transformed_op,
                            was_nonempty=True,
                        )
                        thread["start_offset"] = new_s
                        thread["end_offset"] = new_e
                        thread["collapsed"] = True
                        thread["orphan_reason"] = "TARGET_TEXT_DELETED"
                    else:
                        orig_nonempty = thread["end_offset"] > thread["start_offset"]
                        new_s, new_e, collapsed = transform_span(
                            thread["start_offset"],
                            thread["end_offset"],
                            transformed_op,
                            was_nonempty=orig_nonempty,
                        )
                        thread["start_offset"] = new_s
                        thread["end_offset"] = new_e
                        if collapsed:
                            thread["collapsed"] = True
                            thread["orphan_reason"] = "TARGET_TEXT_DELETED"

                submitted_ops.append(
                    {"kind": "edit_blip", "blip_id": blip_id, "text_op": serialized_client}
                )
                applied_ops.append(
                    {
                        "kind": "edit_blip",
                        "blip_id": blip_id,
                        "text_op": serialize_text_op(transformed_op),
                    }
                )

            elif kind == "edit_blip_title":
                blip_id = _validate_id(raw_op.get("blip_id"), RESOURCE_ID_RE, "blip_id")
                if blip_id not in blips:
                    raise WaveInvalidOperation(f"Blip {blip_id!r} not found.")
                title = normalize_nfc_text(
                    raw_op.get("title"),
                    max_len=MAX_TITLE_CHARS,
                    allow_newlines=False,
                    allow_empty=True,
                )
                blip = blips[blip_id]
                blip["title"] = title
                blip["version"] = new_version
                blip["updated_at"] = server_time_iso
                blip["last_editor_id"] = delta.actor_id
                op_canon = {"kind": "edit_blip_title", "blip_id": blip_id, "title": title}
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            elif kind == "reply_inline":
                blip_id = _validate_id(raw_op.get("blip_id"), RESOURCE_ID_RE, "blip_id")
                if blip_id not in blips:
                    raise WaveInvalidOperation(f"Parent blip {blip_id!r} not found.")
                parent_blip = blips[blip_id]
                thread_id = _validate_id(raw_op.get("thread_id"), THREAD_ID_RE, "thread_id")
                if thread_id in threads:
                    raise WaveInvalidOperation(f"Thread {thread_id!r} already exists.")
                reply_blip_id = _validate_id(
                    raw_op.get("reply_blip_id"), RESOURCE_ID_RE, "reply_blip_id"
                )
                if reply_blip_id in blips:
                    raise WaveInvalidOperation(f"Reply blip {reply_blip_id!r} already exists.")
                if len(blips) >= MAX_BLIPS_PER_WAVELET:
                    raise WaveInvalidOperation("Wavelet blip limit reached.")

                start_offset = raw_op.get("start_offset")
                end_offset = raw_op.get("end_offset")
                if type(start_offset) is not int or type(end_offset) is not int:
                    raise WaveInvalidOperation("reply_inline offsets must be integers.")
                if start_offset < 0 or end_offset < start_offset:
                    raise WaveInvalidOperation("reply_inline offsets out of order.")

                reply_body = normalize_nfc_text(
                    raw_op.get("body"),
                    max_len=MAX_OP_CHARS,
                    allow_newlines=True,
                    allow_empty=True,
                )

                shifted_start = start_offset
                shifted_end = end_offset
                collapsed = False
                if blip_id not in created_in_delta and delta.base_version < self.version:
                    if parent_blip["created_version"] > delta.base_version:
                        raise WaveVersionConflict(
                            f"Parent blip {blip_id!r} created at v{parent_blip['created_version']} "
                            f"after base_version {delta.base_version}."
                        )
                    intervening = self._intervening_edit_ops(delta.base_version, blip_id)
                    if intervening:
                        expected_base_len = text_op_base_length(intervening[0][0])
                        if shifted_end > expected_base_len:
                            raise WaveInvalidOperation(
                                "reply_inline offsets exceed parent blip length at base_version."
                            )
                        orig_nonempty = shifted_end > shifted_start
                        for srv_op, _ in intervening:
                            shifted_start, shifted_end, step_collapsed = transform_span(
                                shifted_start,
                                shifted_end,
                                srv_op,
                                was_nonempty=orig_nonempty and not collapsed,
                            )
                            collapsed = collapsed or step_collapsed
                    elif shifted_end > len(parent_blip["body"]):
                        raise WaveInvalidOperation(
                            "reply_inline offsets exceed parent blip body length."
                        )
                else:
                    if shifted_end > len(parent_blip["body"]):
                        raise WaveInvalidOperation(
                            "reply_inline offsets exceed parent blip body length."
                        )

                threads[thread_id] = {
                    "thread_id": thread_id,
                    "kind": "inline",
                    "parent_blip_id": blip_id,
                    "start_offset": shifted_start,
                    "end_offset": shifted_end,
                    "collapsed": collapsed,
                    "orphan_reason": "TARGET_TEXT_DELETED" if collapsed else None,
                    "blip_ids": [reply_blip_id],
                }
                parent_blip["inline_thread_ids"].append(thread_id)
                blips[reply_blip_id] = {
                    "blip_id": reply_blip_id,
                    "thread_id": thread_id,
                    "author_id": delta.actor_id,
                    "author_kind": delta.actor_kind,
                    "title": "",
                    "body": reply_body,
                    "created_version": new_version,
                    "version": new_version,
                    "created_at": server_time_iso,
                    "updated_at": server_time_iso,
                    "last_editor_id": delta.actor_id,
                    "inline_thread_ids": [],
                    "tombstone": False,
                }
                created_in_delta.add(reply_blip_id)

                submitted_ops.append(
                    {
                        "kind": "reply_inline",
                        "blip_id": blip_id,
                        "thread_id": thread_id,
                        "start_offset": start_offset,
                        "end_offset": end_offset,
                        "reply_blip_id": reply_blip_id,
                        "body": reply_body,
                    }
                )
                applied_ops.append(
                    {
                        "kind": "reply_inline",
                        "blip_id": blip_id,
                        "thread_id": thread_id,
                        "start_offset": shifted_start,
                        "end_offset": shifted_end,
                        "reply_blip_id": reply_blip_id,
                        "body": reply_body,
                    }
                )

            elif kind == "set_gadget_state":
                gadget_id = _validate_id(raw_op.get("gadget_id"), RESOURCE_ID_RE, "gadget_id")
                state_raw = raw_op.get("state")
                if not isinstance(state_raw, Mapping):
                    raise WaveInvalidOperation("set_gadget_state requires a 'state' mapping.")
                clean_state = _validate_json_inert(state_raw)
                gadgets[gadget_id] = {
                    "gadget_id": gadget_id,
                    "state": clean_state,
                    "version": new_version,
                    "updated_at": server_time_iso,
                    "updated_by": delta.actor_id,
                }
                op_canon = {
                    "kind": "set_gadget_state",
                    "gadget_id": gadget_id,
                    "state": copy.deepcopy(clean_state),
                }
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            elif kind == "add_attachment_ref":
                att_raw = raw_op.get("attachment")
                if not isinstance(att_raw, Mapping):
                    raise WaveInvalidOperation(
                        "add_attachment_ref requires an 'attachment' mapping."
                    )
                attachment_id = _validate_id(
                    att_raw.get("attachment_id"), RESOURCE_ID_RE, "attachment_id"
                )
                if attachment_id in attachment_ids:
                    raise WaveInvalidOperation(f"Duplicate attachment_id {attachment_id!r}.")
                filename = _validate_filename(att_raw.get("filename"))
                mime_type = _validate_mime_type(att_raw.get("mime_type"))
                byte_size = att_raw.get("byte_size")
                if type(byte_size) is not int or byte_size <= 0 or byte_size > MAX_ATTACHMENT_BYTES:
                    raise WaveInvalidOperation(
                        f"Attachment byte_size must be between 1 and {MAX_ATTACHMENT_BYTES}."
                    )
                sha256_val = att_raw.get("sha256")
                if not isinstance(sha256_val, str) or not SHA256_HEX_RE.match(sha256_val):
                    raise WaveInvalidOperation("Attachment sha256 must be 64 lowercase hex chars.")

                attachment_ids.add(attachment_id)
                att_canon = {
                    "attachment_id": attachment_id,
                    "filename": filename,
                    "mime_type": mime_type,
                    "byte_size": byte_size,
                    "sha256": sha256_val,
                }
                attachments.append(
                    {
                        **att_canon,
                        "uploaded_by": delta.actor_id,
                        "version": new_version,
                        "added_at": server_time_iso,
                    }
                )
                op_canon = {"kind": "add_attachment_ref", "attachment": att_canon}
                submitted_ops.append(op_canon)
                applied_ops.append(copy.deepcopy(op_canon))

            else:
                raise WaveInvalidOperation(f"Unsupported delta op kind: {kind!r}.")

        return submitted_ops, applied_ops

    def apply_delta(self, delta: WaveletDelta, *, server_time_iso: str) -> Dict[str, Any]:
        """Validate, OT-transform if lagged, and atomically commit a WaveletDelta."""
        if not isinstance(delta, WaveletDelta):
            raise WaveInvalidOperation("delta must be a WaveletDelta instance.")
        if delta.wavelet_name != self.wavelet_name:
            raise WaveInvalidOperation("Delta wavelet_name does not match engine wavelet.")
        norm_time = normalize_nfc_text(server_time_iso, max_len=64, allow_newlines=False)

        payload_digest = sha256_hex(canonical_json(delta.to_dict()))
        op_key = (delta.actor_id, delta.client_op_id)
        if op_key in self._seen_ops:
            prior_digest, prior_record = self._seen_ops[op_key]
            if prior_digest != payload_digest:
                raise WaveIdempotencyConflict(
                    "client_op_id already committed for actor with different payload."
                )
            return copy.deepcopy(prior_record)

        if delta.base_version < 0 or delta.base_version > self.version:
            raise WaveVersionConflict(
                f"base_version {delta.base_version} out of bounds for current version {self.version}."
            )
        if (self.version - delta.base_version) > MAX_OT_LAG:
            raise WaveVersionConflict(
                f"OT lag {self.version - delta.base_version} exceeds MAX_OT_LAG ({MAX_OT_LAG})."
            )

        new_version = self.version + 1
        prev_hash = self.history_hash

        # Execute against working copies so failures never leave partial mutations.
        participants_w = copy.deepcopy(self._participants)
        blips_w = copy.deepcopy(self._blips)
        threads_w = copy.deepcopy(self._threads)
        attachments_w = copy.deepcopy(self._attachments)
        attachment_ids_w = set(self._attachment_ids)
        gadgets_w = copy.deepcopy(self._gadgets)

        submitted_ops, applied_ops = self._execute_delta_ops(
            delta,
            new_version=new_version,
            server_time_iso=norm_time,
            participants=participants_w,
            blips=blips_w,
            threads=threads_w,
            attachments=attachments_w,
            attachment_ids=attachment_ids_w,
            gadgets=gadgets_w,
        )

        pre_hash_snapshot = self._build_snapshot(
            version=new_version,
            history_hash=prev_hash,
            participants=participants_w,
            blips=blips_w,
            threads=threads_w,
            attachments=attachments_w,
            gadgets=gadgets_w,
        )
        post_state_digest = sha256_hex(canonical_json(pre_hash_snapshot.to_dict()))
        entry_hash = compute_step_hash(
            prev_hash,
            self.wavelet_name.uri,
            new_version,
            delta.actor_id,
            delta.client_op_id,
            delta.base_version,
            applied_ops,
            post_state_digest,
        )

        record: Dict[str, Any] = {
            "wavelet_uri": self.wavelet_name.uri,
            "server_version": new_version,
            "base_version": delta.base_version,
            "actor_id": delta.actor_id,
            "actor_kind": delta.actor_kind,
            "client_op_id": delta.client_op_id,
            "server_time_iso": norm_time,
            "source_anchor": delta.source_anchor.to_dict() if delta.source_anchor else None,
            "ops": submitted_ops,
            "applied_ops": applied_ops,
            "payload_digest": payload_digest,
            "prev_hash": prev_hash,
            "post_state_digest": post_state_digest,
            "entry_hash": entry_hash,
            "history_hash": entry_hash,
        }

        self.version = new_version
        self.history_hash = entry_hash
        self._participants = participants_w
        self._blips = blips_w
        self._threads = threads_w
        self._attachments = attachments_w
        self._attachment_ids = attachment_ids_w
        self._gadgets = gadgets_w
        self._history.append(record)
        self._seen_ops[op_key] = (payload_digest, record)

        return copy.deepcopy(record)

    def _record_to_delta(self, rec: Mapping[str, Any]) -> WaveletDelta:
        raw_ops = rec.get("ops")
        if not isinstance(raw_ops, (list, tuple)) or not raw_ops:
            raise WaveInvalidOperation("Delta record missing non-empty ops.")
        return WaveletDelta(
            wavelet_name=self.wavelet_name,
            base_version=rec["base_version"],
            actor_id=rec["actor_id"],
            actor_kind=rec["actor_kind"],
            client_op_id=rec["client_op_id"],
            ops=tuple(raw_ops),
            source_anchor=_parse_source_anchor(rec.get("source_anchor")),
        )

    def replay_to_version(self, target_version: int) -> WaveletSnapshot:
        """Deterministically reconstruct WaveletSnapshot at target_version (0..self.version)."""
        if type(target_version) is not int or target_version < 0:
            raise WaveInvalidOperation("target_version must be a non-negative integer.")
        if target_version > self.version:
            raise WaveVersionConflict(
                f"target_version {target_version} exceeds current version {self.version}."
            )
        replay = WaveletEngine(self.wavelet_name)
        for rec in self._history[:target_version]:
            delta = replay._record_to_delta(rec)
            replay.apply_delta(delta, server_time_iso=rec["server_time_iso"])
        return replay.snapshot()

    def catch_up(self, since_version: int) -> List[Dict[str, Any]]:
        """Return ordered committed delta records strictly after since_version."""
        if type(since_version) is not int or since_version < 0:
            raise WaveInvalidOperation("since_version must be a non-negative integer.")
        if since_version > self.version:
            raise WaveVersionConflict(
                f"since_version {since_version} exceeds current version {self.version}."
            )
        return copy.deepcopy(self._history[since_version:])

    def verify_hash_chain(self) -> bool:
        """Verify full genesis-to-head SHA-256 chain and post-state digests."""
        if len(self._history) != self.version:
            return False

        replay = WaveletEngine(self.wavelet_name)
        expected_prev = genesis_hash(self.wavelet_name.uri)

        for idx, rec in enumerate(self._history, start=1):
            try:
                if not isinstance(rec, Mapping):
                    return False
                if rec.get("wavelet_uri") != self.wavelet_name.uri:
                    return False
                if rec.get("server_version") != idx:
                    return False
                if rec.get("prev_hash") != expected_prev:
                    return False
                entry_hash = rec.get("entry_hash")
                if not isinstance(entry_hash, str) or not HEX_REVISION_RE.match(entry_hash):
                    return False
                if rec.get("history_hash", entry_hash) != entry_hash:
                    return False

                delta = replay._record_to_delta(rec)
                receipt = replay.apply_delta(delta, server_time_iso=rec["server_time_iso"])
                if receipt["applied_ops"] != rec.get("applied_ops"):
                    return False
                if receipt["post_state_digest"] != rec.get("post_state_digest"):
                    return False
                if receipt["entry_hash"] != entry_hash:
                    return False
                expected_prev = entry_hash
            except Exception:
                return False

        if expected_prev != self.history_hash:
            return False

        live_digest = sha256_hex(canonical_json(self.snapshot().to_dict()))
        replay_digest = sha256_hex(canonical_json(replay.snapshot().to_dict()))
        return live_digest == replay_digest

    @classmethod
    def recover_from_deltas(
        cls,
        wavelet_name: WaveletName,
        delta_records: Sequence[Mapping[str, Any]],
    ) -> "WaveletEngine":
        """Recover a WaveletEngine deterministically from persisted delta records.

        Preserves any recorded chain metadata on loaded records so callers can
        detect tampering via verify_hash_chain().
        """
        engine = cls(wavelet_name)
        for rec in delta_records:
            if not isinstance(rec, Mapping):
                raise WaveInvalidOperation("Each delta record must be a mapping.")
            delta = engine._record_to_delta(rec)
            receipt = engine.apply_delta(delta, server_time_iso=rec["server_time_iso"])

            stored = copy.deepcopy(dict(rec))
            if "entry_hash" in stored and isinstance(stored["entry_hash"], str):
                engine.history_hash = stored["entry_hash"]
            engine._history[-1] = stored
            op_key = (delta.actor_id, delta.client_op_id)
            engine._seen_ops[op_key] = (receipt["payload_digest"], stored)
        return engine
