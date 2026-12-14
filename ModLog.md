# Fractal Mall Engine ModLog

## 2026-12-15 — Phase 4 Hosted Hardening Capabilities (`FME-WAVE-HOSTED-PILOT-20261215`)

- **Hosted Identity & Delegated `0102` Tokens (`engine/wave/auth_host.py`, `tests/test_wave_phase4_auth.py`):** Added `HostedIdentityContext`, `DelegatedAgentTokenAuthority` (HMAC-SHA256 `wdt1` tokens with `jti`/session/policy_revision revocation and `MANAGE_MEMBERSHIP` escalation guard), `reject_forged_identity_inputs`, `bind_hosted_identity`, and explicit tests verifying `engine/server.py` refuses non-`127.0.0.1` binds.
- **Edge Protection & Quotas (`engine/wave/edge_guard.py`, `tests/test_wave_phase4_edge.py`):** Added `WaveEdgePolicy`, `WaveEdgeGuard`, `SlidingWindowQuota` (server-verified `(principal_id, tenant_id)` keying), `StreamConnectionTracker`, and `redact_audit_event`.
- **Quarantined Attachments (`engine/wave/attachments.py`, `tests/test_wave_phase4_attachments.py`):** Added magic-byte + header-only dimension validation (`inspect_attachment_payload`), fail-closed `AttachmentScannerPort` quarantine, non-app-origin short-TTL (`<= 60s`) signed downloads, immediate proxy grant/revocation rechecks, `sandbox` + `nosniff` headers, and zeroing purge.
- **PostgreSQL Persistence, Migrations & Encrypted Recovery (`engine/wave/postgres_store.py`, `tests/test_wave_phase4_postgres_recovery.py`, `engine/wave/access.py`, `engine/wave/__init__.py`):** Added `validate_postgres_dsn`, reversible `WaveMigrationRunner` (`V001`–`V003`), transactional `PostgresWaveStore`, DB-authoritative `WaveAccessController` refresh + `next_policy_revision()`, and AES-256-GCM `WaveBackupManager` while preserving `SQLiteWaveStore` for local/offline execution.

## 2026-12-15 (Follow-up) — Main Convergence & Unified `WaveRoomStore` Compatibility

- Reconciled `FOUNDUPS/fractal-mall` B0–B7 standalone engine PR #4 (`f1f706753b79`) into `main` (`e70b9ca4e8ba`) after independent exact-head audit `PASS` (`13/13` Python unittest, `4/4` `acceptance.mjs`, `8/8` `continuity.mjs`, `4/4` Playwright `B4-B7` Chromium/WebKit `0px` drift).
- Unified `engine/context.py::WaveRoomStore` onto `SQLiteWaveStore` (removing the duplicate in-memory dict, normalizing `"stewards" -> "steward"` and `"private" -> "private_principal"`, enforcing tenant-resource ownership match on `read_draft`/`/api/wave-draft`, and sharing `EngineServerState.wave_db` cleanly). Preserved 100% backwards compatibility for `test_b0_b7_engine.py`.

## 2026-12-15 — Portable WAVE Module (`wave.v1`, `WAVE-MODULE-20261215`)

- **Ticket / Scope:** `WAVE-MODULE-20261215` (`WSP_00`, `WSP_15`, `WSP_22`, `WSP_71`, `WSP_91`, `WSP_97`, `WSP_110`). Isolated worktree `feat/wave-module-v1` branched from `f1f706753b7965a28186855fc650b28a3115076d`.
- **Source Archaeology (`W1`):** Audited `FOUNDUPS/incubator-retired-wave@e4cb87ffce3b7c65832ffefae22835c64724adbd` (4,030 tree entries, Apache-2.0) into [WAVE Source Reuse Map](docs/WAVE_SOURCE_REUSE_MAP.md). Ported full 256-bit SHA-256 `HashedVersion`, `DeltaSequence` contiguity, and TP1 OT concepts; adapted `WaveletName` and `ConversationThread` inline anchors; rejected retired Java/GWT/Jetty/JAAS/OpenSocial gadgets/SHA1-RSA server dependencies.
- **Frozen Contracts (`Round 0`):** Froze zero-tenant [wave.v1 Interface](docs/WAVE_INTERFACE.md), [Hardened Swarm Protocol v2](docs/WAVE_SWARM_EXECUTION_PROTOCOL.md), and `engine/wave/contracts.py` (SHA-256 `47a4bd6ecb6c4c913193f453b8913e2868df81dd1ea9c6005bf20a7bd7fa034b`).
- **Core Capabilities Built (`W2`–`W5` + Integration):**
  - `engine/wave/ot.py`, `engine/wave/model.py`: Canonical NFC Unicode-scalar TP1 OT (`TextOp`), `WaveletEngine` supporting concurrent human + `agent_0102` edits, inline anchor shifting with `TARGET_TEXT_DELETED` orphan marking, `MAX_OT_LAG=256`, history playback (`replay_to_version`), reconnect `catch_up`, and full 256-bit `HashedVersion` recovery (`recover_from_deltas`).
  - `engine/wave/store.py`, `engine/wave/access.py`, `engine/wave/service.py`: SQLite WAL persistence, idempotency conflict checks (`409`), role matrix + bounded TTL + cross-tenant `reference_only` fail-closed enforcement (including omitted `resource_owner_tenant` hardening), immediate mid-session revocation with draft wipe and synchronous subscription eviction, scoped search, and upfront pre-auth before wavelet materialization.
  - `engine/wave/kitchen.py`: Fenced SQLite CAS Kitchen workflow (`READY -> CLAIMED -> BUILDING -> REVIEW -> VERIFIED -> INTEGRATED`), non-self-audit (`auditor_agent_id != builder_agent_id`, `auditor_session_id != builder_session_id`), and strict data-plane chat non-execution.
  - `engine/server.py`, `engine/viewer/{index.html,engine.js,wave_panel.js,wave_panel.css}`: Wired `/api/wave/*`, `/media/` tile ACL, dock `WAVE` drawer at every depth preserving media/scroll/drafts, `goBack()` search revalidation, zero-`innerHTML` DOM rendering, and async draft-clear race protection.
- **Independent Verification (`S1` + `S2` PASS at `3b3e0af29d8c54d4b63301e2d9618aa7e488dfc1`):**
  - `31/31` Python `unittest` (`test_b0_b7_engine`, `test_wave_ot_engine`, `test_wave_persistence_auth`, `test_inventory`, `test_source_atlas`, `test_source_change`).
  - `7/7` `tests/test_wave_panel_vm.mjs`, `4/4` `cases/scoped-search/acceptance.mjs`, `8/8` `cases/scoped-search/continuity.mjs`.
  - `4/4` `tests/test_b4_b7_browser.py` & `4/4` `tests/test_wave_e2e_browser.py` across Playwright Chromium + WebKit (`1280x800`, `1440x900`, `390x844`), `engine_hashes_identical=true`, `0` canary violations, `0` lingering processes.
- **External Holds:** Remote push, PR merge, CI, hosted deployment, live Firebase/Clerk auth, and physical mobile device testing remain `UNEXECUTED` / `HELD_EXTERNAL_AUTHORITY`.
