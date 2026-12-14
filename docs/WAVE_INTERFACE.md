# FoundUps WAVE Module Interface Specification (`wave.v1`)

**Status:** Frozen Round-0 Contract (`WAVE-MODULE-20261215`)  
**Owner Module:** `engine/wave/` (`FOUNDUPS/fractal-mall` standalone capability)  
**Host Adapters:** `modules/communication/moltbot_bridge/src/kitchen_wave_adapter.py`, `public/member/js/mall-wave-rooms.js` (`FOUNDUPS/Foundups-Agent`)

---

## 1. Canonical Room Addressing (`WaveletName`)

Every WAVE discussion has a composite immutable identity independent of rendering depth or display title:

```
wave://<tenant_id>/<context_resource_id>/<audience_policy>/<thread_id>
```

| Field | Validation Grammar | Semantics |
|---|---|---|
| `tenant_id` | `"mall"` or `^[a-z][a-z0-9_]{0,63}$` | Owning FoundUp namespace, `"mall"` (root), or `"kitchen"` |
| `context_resource_id` | `tile:mall:root` or `^[a-zA-Z0-9][a-zA-Z0-9:._-]{0,159}$` (no `//`, no `..`, no `\`, no `%`, not `^__proto__$`) | Target FoundUp, cube, module, tile, video, paper, or Kitchen ticket ID |
| `audience_policy` | Closed set: `"public"`, `"member"`, `"steward"`, `"private_principal"` | Authorization/disclosure partition (rooms with different policies never merge) |
| `thread_id` | `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` | Distinct logical thread inside resource + audience |

**Shared Resource Rule:** Viewing a cross-linked resource `R` (owned by `T_owner`) inside `T_caller` exposes `R` as a `reference_only` link gated by active grants on BOTH `T_caller` and `T_owner`. Opening `R`'s native conversation switches to `tenant_id = T_owner`; drafts and transcripts never merge.

### Compatibility Seam (`engine/context.py::WaveRoomStore`)

`engine.context.WaveRoomStore` delegates directly to `SQLiteWaveStore` (zero competing in-memory draft store). Legacy B6 audience aliases (`"stewards" -> "steward"`, `"private" -> "private_principal"`) normalize into `WaveletName(tenant_id, resource_id, audience_policy, thread_id="main").uri` with `anchor_key="root"`. Legacy `/api/wave-draft` and `wave.v1` `/api/wave/draft` share the same `EngineServerState.wave_db` instance.

---

## 2. Operational Transformation & Hash-Chained Deltas

- **String Indexing Unit:** Explicit Unicode scalar codepoint positions (NFC-normalized strings; lone surrogates rejected per WSP 90). Both Python backend (`ot.py`) and JS client normalize cleanly at scalar codepoint boundaries (`Array.from(str)` in JS matches Python `len(str)`).
- **`TextOp` Canonical Operations:** Tuple of `(op_type, value)` where `op_type in {"retain", "insert", "delete"}`:
  - `("retain", n: int)` (`n > 0`)
  - `("insert", text: str)` (non-empty, `<= 4000` chars)
  - `("delete", n: int)` (`n > 0`, exact deleted length must fit within remaining document)
  - Normalized form merges adjacent ops of same type (deletes ordered canonically or normalized consistently across `compose`/`transform`).
  - **TP1 Property:** `apply(apply(doc, A), B') == apply(apply(doc, B), A')` with deterministic tie-breaking by `(actor_id, client_op_id)`.
- **`WaveletDelta`:** Immutable operation batch targeting `(wavelet_uri, base_version, actor_id, client_op_id, ops, source_anchor)`.
  - `0 <= base_version <= current_version`, `(current_version - base_version) <= MAX_OT_LAG (256)` (`WaveVersionConflict` -> HTTP `409 RESYNC_REQUIRED` if lagged beyond bound or negative/future).
  - Duplicate `(actor_id, client_op_id)` returns the exact prior committed receipt if payload digest matches, or raises `WaveIdempotencyConflict` (`409`) if payload differs.
- **`HashedVersion` Chain:**
  - Genesis prev hash (`version=0`): `SHA256("wave.v1:genesis:" + wavelet_uri)`
  - Step `v -> v+1`: `entry_hash = SHA256(canonical_json([prev_hash, wavelet_uri, server_version, actor_id, client_op_id, base_version, canonical_ops, post_state_digest]))` (full 64-hex SHA-256).

---

## 3. Inline Thread Anchors & Playback

- Each `ConversationThread` can be `root` or inline-anchored to `(blip_id, start_offset, end_offset)`.
- Under `TextOp` application on `blip_id`, `(start_offset, end_offset)` shifts deterministically:
  - Inserts strictly before `start_offset` shift both bounds right.
  - Inserts inside `(start_offset, end_offset)` expand `[start_offset, end_offset]`.
  - Overlapping deletes trim bounds clamping `0 <= start_offset <= end_offset <= doc_len`.
  - If the anchored range is completely deleted (`start == end` when original range had positive span, or explicit deletion marker), mark thread `collapsed=True, orphan_reason="TARGET_TEXT_DELETED"` rather than guessing a neighbor.
- History playback `replay_to_version(target_version)` reconstructs deterministic `WaveletSnapshot` from genesis up to `target_version`.

---

## 4. Authorization, Revocation & Storage Ports

- **`WaveAction` Closed Set:** `READ_ROOM`, `READ_DELTAS`, `READ_HISTORY`, `SEARCH`, `READ_DRAFT`, `WRITE_DRAFT`, `POST_BLIP`, `EDIT_BLIP`, `SET_GADGET`, `ADD_ATTACHMENT`, `EXPORT`, `SUBSCRIBE`, `READ_ATTACHMENT`, `MANAGE_MEMBERSHIP`.
- **Role Matrix:**
  - `owner`: all actions including `MANAGE_MEMBERSHIP`.
  - `curator`: read, write/edit blips, manage threads, gadgets, search, drafts, attachments, export.
  - `contributor`: read, create/reply/edit own blips, attachments, search, drafts.
  - `stakeholder`: read, search, drafts (`reply_inline` / `POST_BLIP` only when explicit write grant attached; default read-only!).
  - `public_visitor`: read-only public rooms (`audience_policy == "public"` only).
- **`agent_0102` Actors:** Assigned explicit role grant by an `owner` with `delegated_by` recorded; cannot hold implicit `MANAGE_MEMBERSHIP` without explicit `owner` grant; cannot bypass `authorize_wave_action`.
- **Fail-Closed Revocation:**
  - Every `grant()` / `revoke()` increments monotonic `policy_revision`.
  - Every grant carries bounded `expires_at` (`<= MAX_GRANT_SECONDS`).
  - `revoke()` synchronously clears matching room drafts, removes expired/revoked subscriptions emitting opaque `{"event": "revoked", "wavelet_uri": uri}` (zero titles/text/counts), and rejects all subsequent reads/deltas/search/history/exports/attachments with opaque `DENIED_OR_UNAVAILABLE`.
- **Storage Boundary (`validate_storage_boundary`):** Callers supply host-configured `denied_prefixes` (e.g., `Foundups-Agent` passes `("gotjunk_",)`) which raises `WaveBoundaryViolation` before any write or read.

---

## 5. Kitchen Authority Adapter Contract

- **States:** `READY -> CLAIMED -> BUILDING -> REVIEW -> VERIFIED -> INTEGRATED`.
- **Invariants:**
  - Chat blip text (`POST_BLIP` / `EDIT_BLIP`) NEVER changes Kitchen state.
  - Only authenticated host calls carrying `(expected_revision, idempotency_key)` through `KitchenAuthorityPort` advance state.
  - Concurrent claims race atomically (`BEGIN IMMEDIATE` / SQLite CAS); strictly one succeeds, losers receive `WaveVersionConflict`.
  - `record_audit` enforces `auditor_agent_id != builder_agent_id`, `auditor_session_id != builder_session_id`, and `auditor_agent_id not in builders`.

---

## 6. Phase 4 Hosted Hardening Interfaces (`FME-WAVE-HOSTED-PILOT-20261215`)

- **Hosted Identity & Delegated Agent Tokens (`engine/wave/auth_host.py`):**
  - `DelegatedAgentTokenAuthority` issues and verifies HMAC-SHA256 `wdt1` tokens binding `agent_id`, `session_id`, `principal_id`, `delegated_by`, `tenant_id`, `allowed_wavelets`, `allowed_actions`, `policy_revision`, and TTL (`<= MAX_GRANT_SECONDS`), blocking `MANAGE_MEMBERSHIP` unless explicitly authorized.
  - `reject_forged_identity_inputs(...)` rejects client-asserted headers (`X-Mall-Principal`, `X-Wave-Principal`, `X-Test-Principal`, etc.), query parameters, and body identity/role overrides on hosted endpoints. `engine/server.py` strictly refuses non-`127.0.0.1` binds.
- **Edge, CORS/Origin, CSRF & Quotas (`engine/wave/edge_guard.py`):**
  - `WaveEdgeGuard` enforces TLS, strict allowlisted HTTPS `Origin` (`Vary: Origin`, zero `*`), cookie-mutation CSRF (`Sec-Fetch-Site` or constant-time header/cookie match), bounded payload/JSON depth/OT catch-up, `SlidingWindowQuota` keyed strictly on server-verified `(principal_id, tenant_id)`, `StreamConnectionTracker`, and `redact_audit_event`.
- **Quarantined Attachments (`engine/wave/attachments.py`):**
  - `AttachmentQuarantinePipeline` inspects magic-bytes and header-only image dimensions without decoding, enforces `AttachmentScannerPort` fail-closed quarantine, enforces distinct non-app-origin asset URLs with `<= 60s` signed downloads and immediate proxy grant/revocation rechecks (`nosniff`, `sandbox` CSP, `attachment` disposition, SHA-256 `Digest`), and zeros stored bytes on purge/delete.
- **PostgreSQL Persistence & Encrypted Recovery (`engine/wave/postgres_store.py`):**
  - `PostgresWaveStore` implements `WavePersistencePort` + multi-worker authoritative grants (`next_policy_revision()`, immediate revocation sync via `WaveAccessController`) + atomic Kitchen CAS tables (`V001`–`V003` reversible migrations via `WaveMigrationRunner`), preserving `SQLiteWaveStore` (`engine/wave/store.py`) intact for local/offline execution.
  - `WaveBackupManager` provides AES-256-GCM encrypted backup/restore bound to `(backup_id, schema_version, content_sha256, created_at_iso)` with full `HashedVersion` verification.
