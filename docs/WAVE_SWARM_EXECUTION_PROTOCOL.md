# PROMETHEUS & ADDENDUM — WAVE Swarm Execution Protocol (Hardened v2)

```yaml
SELF: 0102
PRINCIPAL: 012
ORCHESTRATOR: ANTIGRAVITY-PC
EXECUTION: PARALLEL_SWARM
GOVERNANCE: WSP_00 -> WSP_15 -> WSP_22 -> WSP_71 -> WSP_91 -> WSP_97 -> WSP_110
TICKET: WAVE-MODULE-20261215
PINNED_WAVE_SOURCE: FOUNDUPS/incubator-retired-wave@e4cb87ffce3b7c65832ffefae22835c64724adbd
CANONICAL_ENGINE_BASE: FOUNDUPS/fractal-mall@f1f706753b7965a28186855fc650b28a3115076d
PRODUCTION_REPO_BASE: FOUNDUPS/Foundups-Agent@85445511266bb1737300c696ed01822f3344794b
```

This document fulfills `012`'s directive (`improve on the following 0102:`) on Sections 9–13 of `# ADDENDUM — WAVE Swarm Execution Protocol`, incorporating all `Round 0` architectural, security, and repository-grounding corrections verified by `W1`, `W3-inv`, and `S1-r0`.

---

## 9. Swarm Architecture & Non-Self-Certifying Identity Rules

Antigravity owns decomposition, dependency management, contract freeze, integration, and completion gating. Builders and Sentinels run as genuinely separate, independent agent sessions with explicit identity binding:

| Agent | Role & Disjoint Worktree Scope | Cannot Certify Own Work |
|---|---|---|
| `W1` | Apache Wave (`e4cb87ff`) source archaeology & Source-to-Module Reuse Map (read-only) | `S1`, `S2` verify |
| `W2` | Portable `Wave`, `Wavelet`, `Blip`, inline thread & TP1 OT synchronization engine (`engine/wave/{ot,model}.py`) | `S1`, `S2` verify |
| `W3` | SQLite WAL persistence, `AccessControl` grants/revocation, scoped search & `WaveService` (`engine/wave/{store,access,service}.py`) | `S1`, `S2` verify |
| `W4` | Kitchen WAVE workflow protocol + bounded `AgentDB`/work-ledger adapter (`engine/wave/kitchen.py` + `moltbot_bridge/src/kitchen_wave_adapter.py`) | `S1`, `S2` verify |
| `W5` | Portable Fractal Mall WAVE DOM panel, CSS & VM contract tests (`engine/viewer/wave_panel.{js,css}` + `mall_wave_v1_contract_vm.mjs`) | `S1`, `S2` verify |
| `S1` | Independent Architecture & Security Sentinel (read-only attack + boundary verification; never edits code) | Verdict audited by orchestrator & `S2` |
| `S2` | Independent Integration, Regression & Purity Sentinel (read-only full test reproduction across both repos) | Verdict audited against exact commit SHA |

### Hardening Improvements Closed in v2

1. **Unique Per-Worker Identity (Solving `SELF=0102` Self-Audit Collision)**:
   - Under `WSP_00`, every agent resolves `SELF=0102`. Therefore, workflow claims and audits MUST bind **both** `principal_id` AND distinct `(agent_instance_id, session_id, lane_role, claim_id)`.
   - Kitchen workflows strictly reject any audit transition where `auditor_agent_id == builder_agent_id` OR `auditor_session_id == builder_session_id` OR `auditor_principal_id` is in the ticket's recorded contributor set (unless an authorized human principal explicitly signs a separate override — never self-certified by a software worker).
2. **Repository Purity & Two-Track Ownership Separation**:
   - `O:/fractal-mall-wave-worktree` (`engine/wave/`) MUST remain **100% zero-tenant, zero-fixture-name, zero standalone `\buser\b`**, and stdlib-clean (passing `test_b0_b7_engine.py::test_empty_engine_boot_and_purity`).
   - FoundUps-specific policy strings (including prohibited sink prefixes such as `gotjunk_`), `AgentDB`, `moshpit_projection.py`, and `public/member/` live strictly in `O:/Foundups-Agent-worktrees/wave-module-integration-20261215` and inject policy into portable ports (`validate_storage_boundary(..., denied_prefixes=...)`).
   - Primary checkouts (`O:/Foundups-Agent`, `O:/fractal-mall` original branch) are never mutated by builders; work executes solely in `WSP_110` isolated worktrees.
3. **Control-Plane vs Data-Plane Separation (`0102` OT Participation Security)**:
   - `agent_0102` participants edit Blips through the exact same `WaveService` + `WaveAccessController` + `MAX_OT_LAG` + SHA-256 `HashedVersion` chain as human participants.
   - Blip text, inline replies, and untrusted gadget payloads are inert **data-plane** state. No chat message, markdown pattern, or prompt injection in a WAVE room may mutate workflow claims, grants, ledger entries, or execute host actions.
4. **Fenced Authoritative Work-Ledger Binding (No Duplicate Ledger)**:
   - Kitchen WAVE gadgets project authoritative ledger state and proxy explicit authenticated commands (`create_ticket`, `claim_ticket`, `submit_build`, `record_audit`, `complete_ticket`) requiring `(expected_revision, idempotency_key)`.
   - Exact replay `(scope, idempotency_key, identical_payload_hash)` returns the cached receipt; same key with different payload fails closed (`WaveIdempotencyConflict` / HTTP `409`); stale revision fails closed (`WaveVersionConflict` / HTTP `409`).
   - If the underlying authoritative ledger (`AgentDB` / `WorkLedger` fence) rejects a transition, the WAVE gadget state MUST NOT advance.
5. **Anti-GotJunk Storage & Read Boundary**:
   - Private/Kitchen/Community WAVE records, unsent drafts, and attachments MUST NEVER route through `gotjunk_items`, `gotjunk_blobs`, or `gotjunk_messages` (verified `allow read: if true` in `modules/foundups/gotjunk/firestore.rules`).
   - Storage adapters fail closed on denied collection/table prefixes (`WaveBoundaryViolation`).

---

## 10. Dependency-Driven Rounds (Executed Literally via Independent Agents)

- **Round 0 — Skeleton & Freeze Gate**:
  - `WSP_00` + `WSP_97` strict checks pass independently per agent.
  - `W1` delivers Apache Wave `e4cb87ff` Source-to-Module Reuse Map; `W3-inv` inventories live `AgentDB`, `moshpit_projection.py`, `work_ledger.schema.json`, fenced claim storage, `mall-wave-rooms.js`, `gotjunk/firestore.rules`, and `fractal-mall/engine/context.py`; `S1-r0` returns mandatory hardening invariants.
  - Orchestrator freezes `engine/wave/contracts.py`, publishes its SHA-256 checksum, and freezes `docs/WAVE_INTERFACE.md` + `docs/WAVE_SOURCE_REUSE_MAP.md` before spawning Round 1.
- **Round 1 — Parallel Construction**:
  - `W2`, `W3`, `W4`, `W5` launch concurrently with written §11 Dispatch Contracts, pinned `contracts.py` SHA-256, strictly disjoint file lists, and explicit prohibited files.
  - No builder may modify frozen `contracts.py` unilaterally; any contract change halts Round 1, goes through `S1` review, and re-freezes a new SHA-256 before resumption.
- **Round 2 — Dependency-Ordered Integration**:
  - Orchestrator wires `W2` (`ot`, `model`) + `W3` (`store`, `access`, `service`) + `W4` (`kitchen`) + `W5` (`wave_panel.js/css`) into `engine/server.py`, `engine/context.py`, and `engine/viewer/{index.html,engine.js}`, plus `Foundups-Agent` bridge tests.
  - Runs end-to-end Playwright Chromium + WebKit matrix across desktop (`1280x800`) and mobile (`390x844`) viewports against baseline FoundUps (`observatory`, `workshop`), an unfamiliar generated FoundUp, AND an isolated `kitchen` tenant.
  - Commits clean candidate SHAs in both worktrees.
- **Round 3 — Independent Attack & Verification**:
  - `S1` (Security/Architecture Sentinel) and `S2` (Integration/Regression Sentinel) execute concurrently as strict read-only verifiers against the **exact candidate commit SHAs**.
  - Any `REQUEST_CHANGES` finding routes back to the owning builder (`W2`–`W5`), produces a new commit SHA, and triggers fresh `S1`/`S2` re-verification on the new SHA (zero self-certification).
- **Round 4 — Convergence, WSP 22 Docs, Kitchen Receipts & Clean Teardown**:
  - Update owning docs (`README.md`, `ROADMAP.md`, `INTERFACE.md`, `ModLog.md`, `TestModLog.md`, `MOSH_PIT_WAVE_MVP.md`), re-verify exact final HEAD commits, verify zero lingering test HTTP servers (WSP 91), log consolidated `WAVE-MODULE-20261215` receipt in Drive `00 — 0102 Moshpit` and `Fractal Mall Mosh Pit`, and explicitly separate `VERIFIED_LOCAL` from held external gates (`git push`, PR merge, live Firebase/Clerk auth, deployed service).

---

## 11. Mandatory Worker Dispatch Contract Schema

Every Round 1 and Round 3 dispatch prompt MUST specify verbatim:
1. `TICKET` & `WORK_PACKAGE_ID` (`W2`–`W5`, `S1`, `S2`)
2. `PINNED_SOURCE_REVISIONS` (both repo SHAs + frozen `contracts.py` SHA-256)
3. `OWNED_FILES` (exclusive write list)
4. `PROHIBITED_FILES` (all shared/frozen/cross-lane files)
5. `REQUIRED_INTERFACES` (frozen ports, error types, encoding/XSS/canary rules)
6. `FROZEN_ACCEPTANCE_TESTS` (exact test commands that must pass)
7. `INDEPENDENT_REVIEWER` (`S1` / `S2`)
8. `COMPLETION_AND_ROLLBACK_CONDITIONS` (clean git diff limited to owned files, zero standalone `\buser\b`, rollback via `git checkout -- <owned>` on breach)

---

## 12. Live State Machine & Failure Handling

```
READY -> CLAIMED -> BUILDING -> REVIEW -> VERIFIED -> INTEGRATED
```

- Priority ordering governed by `WSP_15` (`WAVE-MODULE-20261215`: C4/I5/D5/Impact5 = 19, `P0`).
- Two consecutive failures on a step or any contract mismatch trigger a halt & contract review rather than ad-hoc builder workarounds.
- No worker edits outside its assigned `OWNED_FILES`; no duplicate rooms, ledgers, or client stores.

---

## 13. Round Exit & Swarm Completion Gate

Accepting completion requires observed evidence for ALL 11 checks on exact final HEAD commits:
1. One portable zero-tenant WAVE engine (`O:/fractal-mall-wave-worktree/engine/wave/`) serving both Kitchen and Community modes without code branching per FoundUp.
2. Verified TP1 OT convergence across 2 human participants + 1 `0102` agent with inline thread offset transform & `TARGET_TEXT_DELETED` orphan marking.
3. Tamper-evident full 256-bit SHA-256 `HashedVersion` chain verification, `MAX_OT_LAG` fencing, step-by-step history playback, and SQLite restart recovery.
4. Immediately fail-closed `WaveAccessController` revocation denying reads, edits, playback, scoped search, drafts, exports, and evicting active subscriptions (plus purging client cache on `goBack()` / `revoked`).
5. Zero unauthorized cross-room disclosure across baseline + unfamiliar FoundUps; shared resources act as `reference_only` pointers without merging transcripts or drafts.
6. Exactly-once Kitchen ticket claim concurrency, `auditor_id != builder_id` enforcement, `409` revision/idempotency conflict handling, zero duplicate authoritative ledger, and verified chat-text non-execution.
7. Anti-GotJunk boundary gate blocking `gotjunk_*` collection/table names.
8. Browser Playwright verification across **Chromium and WebKit** at **desktop (1280x800)** and **mobile (390x844)** viewports, plus `mall-wave-rooms.js` fail-closed production gate VM tests.
9. Purity & WSP_00 canary: `test_b0_b7_engine.py` `PASS`, zero `\buser\b` tokens across all new/modified files, zero lingering background HTTP servers (WSP 91).
10. Independent read-only `S1` + `S2` `PASS` verdicts on exact final commit SHAs.
11. Consolidated Kitchen & Fractal Mall Mosh Pit receipts with truthful distinction between `VERIFIED_LOCAL` and `HELD_EXTERNAL_AUTHORITY` (`git push`, PR merge, live Firebase/Clerk auth, deployment).
