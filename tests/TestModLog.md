# Fractal Mall Engine TestModLog

## 2026-12-29 — Recheck access when returning to a caller

- The Workshop fixture grants a private sibling, visits an Observatory cross-link and withdraws the grant before Back. The public notes must reopen with only permitted siblings. A second Back verifies the filtered grid.
- A separate return to a withdrawn caller must open the Mall root with the private title absent. If revocation occurs after the graph response, the denied view must omit the tile ID and title. Return to Caller must still open the authorized parent.
- Local verification in Chromium and WebKit at 390 × 844 and 1440 × 900 passed all four viewer runs and four WAVE runs. The fixtures use synthetic access and loopback storage.

## 2026-12-15 (Follow-up) — Unified `WaveRoomStore` & Merged B0–B7 Main Verification

- Added `test_unified_wave_room_store_shares_sqlite_backing_and_revocation` in `tests/test_wave_persistence_auth.py` proving `WaveRoomStore(store=store)` and `WaveService` share the exact same `SQLiteWaveStore` storage, enforce legacy alias normalization + cross-tenant denial, and wipe drafts on revocation.
- Merged `feat/wave-module-v1` onto converged `origin/main` (`e70b9ca4e8ba`); preserved all B0–B7 unit, VM, and Playwright Chromium/WebKit checks.

## 2026-12-15 — WAVE Module Verification Matrix (`WAVE-MODULE-20261215`)

- **Candidate Verified by `S1` & `S2` (`PASS`):** `O:/fractal-mall-wave-worktree` `3b3e0af29d8c54d4b63301e2d9618aa7e488dfc1`, `engine/wave/contracts.py` SHA-256 `47a4bd6ecb6c4c913193f453b8913e2868df81dd1ea9c6005bf20a7bd7fa034b`.
- **Unit & OT Concurrency / Recovery (`tests/test_wave_ot_engine.py`, `tests/test_wave_persistence_auth.py`, `tests/test_b0_b7_engine.py` + atlas/inventory/source-recovery):** `31/31` PASS (`unittest discover -s tests -v`), including 200-trial TP1 fuzzing, 2 human + 1 `agent_0102` concurrent edits, omitted-`resource_owner_tenant` `reference_only` hardening, and unauthorized `submit_delta` non-materialization.
- **Viewer VM & Continuity (`tests/test_wave_panel_vm.mjs`, `cases/scoped-search/{acceptance,continuity}.mjs`):** `7/7`, `4/4`, `8/8` PASS.
- **Playwright Chromium & WebKit (`tests/test_b4_b7_browser.py`, `tests/test_wave_e2e_browser.py`):** `4/4` (`B4-B7`) and `4/4` (`WAVE E2E` across `1280x800` and `390x844`) PASS with `engine_hashes_identical=true`.
- **Untested / Held Outside Local Scope:** Physical mobile handsets, live Firebase/Clerk auth, and hosted deployment remain `UNEXECUTED`.
