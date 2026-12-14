"""Full end-to-end WAVE integration, concurrency, recovery, security, and Chromium/WebKit browser E2E suite."""

import argparse
import hashlib
import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.mapper import map_repository
from engine.server import EngineServerState, create_engine_server
from engine.wave.contracts import (
    WaveAuthDenied,
    WaveVersionConflict,
    WaveletDelta,
    WaveletName,
)
from engine.wave.model import WaveletEngine
from engine.wave.service import WaveService
from engine.wave.store import SQLiteWaveStore
from engine.wave.access import WaveAccessController
from fixtures.unfamiliar_foundup.build_unfamiliar_repo import build_unfamiliar_repo


def load_baseline_packages():
    base = ROOT / "fixtures/baseline_packages"
    out = []
    for pkg_dir in sorted(base.iterdir()):
        if not pkg_dir.is_dir():
            continue
        manifest = json.loads((pkg_dir / "foundup_manifest.json").read_text(encoding="utf-8"))
        resources = json.loads((pkg_dir / "resources.json").read_text(encoding="utf-8"))
        out.append((manifest, resources))
    return out


def engine_file_hashes():
    engine_dir = ROOT / "engine"
    return {
        p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(engine_dir.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, principal: str | None = None):
    headers = {}
    data = None
    if principal:
        headers["X-Mall-Principal"] = principal
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def check_wave_panel_geometry(page, tag: str) -> dict:
    m = page.evaluate("""() => {
      const vw = window.innerWidth, vh = window.innerHeight;
      const docOverflow = document.documentElement.scrollWidth - vw;
      const waveBtn = document.getElementById('engineBtnWave');
      const panel = document.querySelector('.wave-panel');
      const wr = waveBtn ? waveBtn.getBoundingClientRect() : null;
      const pr = panel && !panel.hasAttribute('hidden') ? panel.getBoundingClientRect() : null;
      return {
        vw, vh, docOverflow,
        waveBtn: wr ? { w: wr.width, h: wr.height, x: wr.x, right: wr.right, bottom: wr.bottom } : null,
        panel: pr ? { x: pr.x, y: pr.y, right: pr.right, bottom: pr.bottom, width: pr.width, height: pr.height } : null,
      };
    }""")
    assert m["docOverflow"] <= 1, {tag: "horizontal_overflow", "metrics": m}
    assert m["waveBtn"] and m["waveBtn"]["w"] >= 43.5 and m["waveBtn"]["h"] >= 43.5, {tag: "wave_btn_size", "metrics": m}
    if m["panel"]:
        assert m["panel"]["x"] >= -1 and m["panel"]["right"] <= m["vw"] + 1, {tag: "panel_x", "metrics": m}
        assert m["panel"]["y"] >= -1 and m["panel"]["bottom"] <= m["vh"] + 1, {tag: "panel_y", "metrics": m}
    return m


def verify_real_wave_backend_and_recovery(tmp_dir: Path) -> None:
    """Verify real WaveService + WaveletEngine concurrency, SQLite restart recovery, and Kitchen HTTP flow."""
    db_path = tmp_dir / "wave_e2e.sqlite"
    store1 = SQLiteWaveStore(db_path)
    try:
        auth1 = WaveAccessController(store1)
        svc1 = WaveService(store1, auth1)

        room_name = WaveletName("workshop", "tile:workshop:root", "member", "main")
        svc1.grant_access("human_alice", name=room_name, role="owner")
        svc1.grant_access("human_bob", name=room_name, role="curator")
        svc1.grant_access("human_contrib", name=room_name, role="contributor")
        svc1.grant_access("agent_0102", name=room_name, role="curator", delegated_by="human_alice")

        svc1.submit_delta(
            "human_alice",
            WaveletDelta(
                wavelet_name=room_name,
                base_version=0,
                actor_id="human_alice",
                actor_kind="human",
                client_op_id="op_init",
                ops=(
                    {"kind": "create_blip", "blip_id": "b1", "body": "Engine ready."},
                    {"kind": "reply_inline", "blip_id": "b1", "thread_id": "th_in", "start_offset": 7, "end_offset": 12, "reply_blip_id": "r1", "body": "Anchor note"},
                ),
            ),
        )

        # Contributor cannot overwrite another participant's blip (author ownership guard)
        try:
            svc1.submit_delta(
                "human_contrib",
                WaveletDelta(
                    wavelet_name=room_name,
                    base_version=1,
                    actor_id="human_contrib",
                    actor_kind="human",
                    client_op_id="op_contrib_illegal",
                    ops=({"kind": "edit_blip", "blip_id": "b1", "text_op": [["insert", "x"], ["retain", 13]]},),
                ),
            )
            raise AssertionError("Expected contributor edit of another author's blip to be denied")
        except WaveAuthDenied:
            pass

        # Concurrent lagged edits from human_bob and agent_0102 both at base_version=1
        svc1.submit_delta(
            "human_bob",
            WaveletDelta(
                wavelet_name=room_name,
                base_version=1,
                actor_id="human_bob",
                actor_kind="human",
                client_op_id="op_bob",
                ops=({"kind": "edit_blip", "blip_id": "b1", "text_op": [["insert", "v1 "], ["retain", 13]]},),
            ),
        )
        svc1.submit_delta(
            "agent_0102",
            WaveletDelta(
                wavelet_name=room_name,
                base_version=1,
                actor_id="agent_0102",
                actor_kind="agent_0102",
                client_op_id="op_agent",
                ops=({"kind": "edit_blip", "blip_id": "b1", "text_op": [["retain", 13], ["insert", " [verified]"]]},),
            ),
        )

        live_before_close = svc1.open_room("human_alice", room_name)
        body_text = live_before_close["snapshot"]["blips"]["b1"]["body"]
        assert body_text == "v1 Engine ready. [verified]", body_text
        assert live_before_close["snapshot"]["threads"]["th_in"]["start_offset"] == 10
        assert live_before_close["snapshot"]["threads"]["th_in"]["end_offset"] == 15
    finally:
        store1.close()

    # Reopen from SQLite on disk and verify full hash chain + playback
    store2 = SQLiteWaveStore(db_path)
    try:
        auth2 = WaveAccessController(store2)
        svc2 = WaveService(store2, auth2)
        deltas = store2.load_deltas(room_name.uri)
        recovered_engine = WaveletEngine.recover_from_deltas(room_name, deltas)
        assert recovered_engine.verify_hash_chain()
        assert recovered_engine.snapshot().blips["b1"]["body"] == "v1 Engine ready. [verified]"
        v1_snap = svc2.playback("human_alice", room_name, 1)["snapshot"]
        assert v1_snap["blips"]["b1"]["body"] == "Engine ready."

        # Shared cross-link isolation: another tenant cannot read workshop room without explicit grant
        other_room = WaveletName("observatory", "tile:observatory:root", "private_principal", "main")
        svc2.grant_access("obs_owner", name=other_room, role="owner")
        try:
            svc2.open_room("human_alice", other_room)
            raise AssertionError("Expected cross-room denial")
        except WaveAuthDenied:
            pass
    finally:
        store2.close()


def run_wave_e2e_checks(screenshot_dir: Path, out_json: Path) -> dict:
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    pre_hashes = engine_file_hashes()

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        verify_real_wave_backend_and_recovery(tmp_path)

        built = build_unfamiliar_repo(tmp_path / "botanical_atlas")
        mapped = map_repository(built["repo_root"], built["initial_commit"], built["adapter"])
        baseline = load_baseline_packages()

        wave_db = tmp_path / "server_wave.sqlite"
        state = EngineServerState(wave_db_path=wave_db)
        state.registry.stage_and_commit(baseline + [{"manifest": mapped["manifest"], "graph": mapped["graph"]}])
        state.register_media_from_mapped(mapped)

        # Grant explicit WAVE rooms across L0, baseline FoundUps, and unfamiliar botanical_atlas
        principal_member = "member_alice"
        l0_room = WaveletName("mall", "tile:mall:root", "public", "main")
        obs_room = WaveletName("observatory", "tile:observatory:root", "public", "main")
        work_room = WaveletName("workshop", "tile:workshop:root", "public", "main")
        bot_guide_room = WaveletName("botanical_atlas", "tile:botanical_atlas:field_guide", "public", "main")
        bot_audio_room = WaveletName("botanical_atlas", "tile:botanical_atlas:rain_audio", "public", "main")
        kitchen_room = WaveletName("kitchen", "WAVE-MODULE-20261215", "steward", "main")

        for r in (l0_room, obs_room, work_room, bot_guide_room, bot_audio_room):
            state.wave_service.grant_access(principal_member, name=r, role="contributor")
        state.wave_service.grant_access("agent_0102", name=bot_guide_room, role="contributor", delegated_by=principal_member)
        state.wave_service.grant_access(principal_member, name=kitchen_room, role="owner")

        # Seed initial delta in botanical_atlas field_guide with both human + 0102 agent participation
        state.wave_service.submit_delta(
            "agent_0102",
            WaveletDelta(
                wavelet_name=bot_guide_room,
                base_version=0,
                actor_id="agent_0102",
                actor_kind="agent_0102",
                client_op_id="seed_0102_1",
                ops=(
                    {"kind": "create_blip", "blip_id": "b_seed", "title": "Root Note", "body": "Initial botanical anchor context."},
                    {"kind": "reply_inline", "blip_id": "b_seed", "thread_id": "th_bot", "start_offset": 8, "end_offset": 17, "reply_blip_id": "r_seed", "body": "Synced note from 0102 agent"},
                ),
            ),
        )

        # Restrict a synthetic private media blob to verify /media/ ACL
        private_media_file = tmp_path / "secret_audio.txt"
        private_media_file.write_text("SECRET_MEDIA_BYTES", encoding="utf-8")
        state.register_media_file("/media/private_note.txt", private_media_file, tile_id="tile:botanical_atlas:secret_coords")

        server = create_engine_server(state, host="127.0.0.1", port=0, max_lifetime_seconds=600.0)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        report = {
            "base_url": base_url,
            "physical_devices": "UNEXECUTED",
            "real_auth": "UNEXECUTED",
            "runs": [],
        }

        try:
            # Verify /media/ ACL denies unauthorized principal and allows granted principal
            st_deny, _ = _http_json(f"{base_url}/media/private_note.txt?principal={principal_member}")
            assert st_deny == 403, st_deny
            state.access_control.grant(principal_member, "botanical_atlas", "tile:botanical_atlas:secret_coords")
            req_ok = urllib.request.Request(f"{base_url}/media/private_note.txt?principal={principal_member}")
            with urllib.request.urlopen(req_ok, timeout=5.0) as r_ok:
                assert r_ok.status == 200 and r_ok.read() == b"SECRET_MEDIA_BYTES"
            state.access_control.revoke(principal_member, "botanical_atlas", "tile:botanical_atlas:secret_coords")

            # Verify Kitchen HTTP workflow + self-audit denial + chat non-execution
            st, _ = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="012",
                body={
                    "command": "create_direction",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "012",
                    "actor_session_id": "sess_012",
                    "expected_revision": 0,
                    "idempotency_key": "k_dir_1",
                    "payload": {"wavelet_uri": kitchen_room.uri, "summary": "Execute Kitchen WAVE test"},
                },
            )
            assert st == 200, st
            st, res_t = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="012",
                body={
                    "command": "create_ticket",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "012",
                    "actor_session_id": "sess_012",
                    "expected_revision": 0,
                    "idempotency_key": "k_tkt_1",
                    "payload": {"title": "Kitchen WAVE integration", "wsp15_score": 19, "owned_files": ["engine/wave/kitchen.py"]},
                },
            )
            assert st == 200 and res_t["ticket"]["status"] == "READY", (st, res_t)
            st, res_c = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="0102",
                body={
                    "command": "claim_ticket",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "builder_w4",
                    "actor_session_id": "sess_w4",
                    "expected_revision": 1,
                    "idempotency_key": "k_clm_1",
                    "payload": {"claim_id": "clm_1", "lease_expires_at": "2099-01-01T00:00:00+00:00"},
                },
            )
            assert st == 200 and res_c["ticket"]["status"] == "CLAIMED", (st, res_c)
            # Concurrent claim must fail with 409
            st_race, _ = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="0102",
                body={
                    "command": "claim_ticket",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "builder_other",
                    "actor_session_id": "sess_other",
                    "expected_revision": 1,
                    "idempotency_key": "k_clm_2",
                    "payload": {"claim_id": "clm_2", "lease_expires_at": "2099-01-01T00:00:00+00:00"},
                },
            )
            assert st_race == 409, st_race
            st_bld, res_bld = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="0102",
                body={
                    "command": "submit_build",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "builder_w4",
                    "actor_session_id": "sess_w4",
                    "expected_revision": 2,
                    "idempotency_key": "k_bld_1",
                    "payload": {"commit_sha": "abcdef1", "test_summary": "102 passed"},
                },
            )
            assert st_bld == 200 and res_bld["ticket"]["status"] == "REVIEW", (st_bld, res_bld)
            # Self-audit rejected (403)
            st_self, _ = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="0102",
                body={
                    "command": "record_audit",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "builder_w4",
                    "actor_session_id": "sess_w4",
                    "expected_revision": 3,
                    "idempotency_key": "k_aud_self",
                    "payload": {"verdict": "PASS"},
                },
            )
            assert st_self == 403, st_self
            # Independent auditor passes (200)
            st_aud, res_aud = _http_json(
                f"{base_url}/api/wave/kitchen",
                method="POST",
                principal="0102",
                body={
                    "command": "record_audit",
                    "ticket_id": "TKT_WAVE_E2E_1",
                    "actor_agent_id": "sentinel_s1",
                    "actor_session_id": "sess_s1",
                    "expected_revision": 3,
                    "idempotency_key": "k_aud_indep",
                    "payload": {"verdict": "PASS"},
                },
            )
            assert st_aud == 200 and res_aud["ticket"]["status"] == "VERIFIED", (st_aud, res_aud)

            with sync_playwright() as pw:
                for engine_type in (pw.chromium, pw.webkit):
                    browser = engine_type.launch()
                    try:
                        for width, height in ((1280, 800), (390, 844)):
                            is_phone = width < 768
                            ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=is_phone, has_touch=is_phone)
                            page = ctx.new_page()
                            page.set_default_timeout(10000)
                            errors = []
                            page.on("pageerror", lambda err: errors.append(str(err)))

                            try:
                                # Re-ensure grant at start of viewport run
                                state.wave_service.grant_access(principal_member, name=obs_room, role="contributor")
                                state.wave_service.grant_access(principal_member, name=bot_guide_room, role="contributor")
                                state.wave_service.grant_access(principal_member, name=bot_audio_room, role="contributor")

                                # 1. L0 Mall Root WAVE
                                page.goto(f"{base_url}/?principal={principal_member}", wait_until="domcontentloaded")
                                page.wait_for_function("() => document.querySelectorAll('#engineGrid .engine-tile').length === 3")
                                check_wave_panel_geometry(page, f"{engine_type.name}-{width}-root")
                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-panel")).to_be_visible()
                                expect(page.locator(".wave-room-badge")).to_contain_text("mall / tile:mall:root / public / main")
                                check_wave_panel_geometry(page, f"{engine_type.name}-{width}-l0-wave")
                                page.locator(".wave-close-btn").click()
                                expect(page.locator(".wave-panel")).to_be_hidden()

                                # 2. Multi-FoundUp room isolation & live Blip submit + playback on unfamiliar botanical_atlas
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:root"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:grp_field_notes"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:field_guide"]').click()
                                page.locator('#engineRail .engine-rail-btn[data-chapter-index="1"]').click()
                                expect(page.locator("#engineStageBody h2")).to_have_text("2. Root Symbiosis")

                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-panel")).to_be_visible()
                                expect(page.locator(".wave-room-badge")).to_contain_text("botanical_atlas / tile:botanical_atlas:field_guide")
                                expect(page.locator(".wave-anchor-badge")).to_contain_text("#ch:2")
                                expect(page.locator(".wave-thread-body")).to_contain_text("Initial botanical anchor context.")

                                # Type draft in botanical_atlas -> close -> open observatory -> verify draft is NOT leaked -> return -> verify draft preserved
                                draft_bot = f"Unsent botanical draft {engine_type.name}-{width}"
                                page.locator(".wave-composer-input").fill(draft_bot)
                                page.locator(".wave-close-btn").click()

                                # Clear any prior observatory draft for clean viewport check, then type + submit + test playback draft preservation
                                state.wave_db.clear_drafts(principal_id=principal_member, wavelet_uri=obs_room.uri)
                                page.locator("#engineBtnHome").click()
                                page.locator('.engine-tile[data-tile-id="tile:observatory:root"]').click()
                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-room-badge")).to_contain_text("observatory / tile:observatory:root")
                                expect(page.locator(".wave-composer-input")).to_have_value("")

                                # Submit real Blip in observatory room via UI composer
                                obs_msg = f"Observatory check {engine_type.name} {width}"
                                page.locator(".wave-composer-input").fill(obs_msg)
                                page.locator(".wave-composer-submit").click()
                                expect(page.locator(".wave-thread-body")).to_contain_text(obs_msg)
                                expect(page.locator(".wave-composer-input")).to_have_value("")
                                check_wave_panel_geometry(page, f"{engine_type.name}-{width}-wave-open")
                                if engine_type.name == "chromium":
                                    page.screenshot(path=screenshot_dir / f"wave-open-{width}.png")

                                # Verify playback slider works without erasing a newly typed draft
                                page.locator(".wave-composer-input").fill("Keep live draft during playback")
                                slider = page.locator(".wave-playback-slider")
                                slider.fill("0")
                                slider.dispatch_event("change")
                                expect(page.locator(".wave-playback-label")).to_contain_text("Playback v0")
                                expect(page.locator(".wave-composer-input")).to_have_value("Keep live draft during playback")
                                page.locator(".wave-live-btn").click()
                                expect(page.locator(".wave-playback-label")).to_contain_text("Live v")
                                page.locator(".wave-close-btn").click()

                                # Verify botanical_atlas draft was preserved untouched across observatory switch!
                                page.locator("#engineBtnHome").click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:root"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:grp_field_notes"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:field_guide"]').click()
                                page.locator('#engineRail .engine-rail-btn[data-chapter-index="1"]').click()
                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-composer-input")).to_have_value(draft_bot)

                                # Close WAVE, go to rain_audio, confirm audio element stays mounted when toggling WAVE
                                page.locator(".wave-close-btn").click()
                                page.locator("#engineBtnHome").click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:root"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:grp_recordings"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:rain_audio"]').click()
                                expect(page.locator("#engineStageBody audio")).to_have_count(1)
                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-panel")).to_be_visible()
                                expect(page.locator("#engineStageBody audio")).to_have_count(1)

                                # Mid-session revocation wipes room & shows opaque denial
                                state.wave_service.revoke_access(principal_member, wavelet_uri=bot_audio_room.uri)
                                page.locator(".wave-close-btn").click()
                                page.locator("#engineBtnWave").click()
                                expect(page.locator(".wave-denied")).to_be_visible()
                                expect(page.locator(".wave-denied")).to_contain_text("Room is redacted, revoked, or unavailable.")

                                assert not errors, {"errors": errors}
                                report["runs"].append({
                                    "engine": engine_type.name,
                                    "viewport": [width, height],
                                    "passed": True,
                                })
                            finally:
                                ctx.close()
                    finally:
                        browser.close()

            # HTTP Sentinel Blockers verification:
            # 1) GET /api/wave/search without candidates parameter must use list_active_grants_for_principal cleanly
            st_srch, res_srch = _http_json(
                f"{base_url}/api/wave/search?q=botanical&principal={principal_member}"
            )
            assert st_srch == 200 and res_srch["total"] >= 1, (st_srch, res_srch)
            # 2) Cross-tenant reference_only grant cannot be bypassed by omitting resource_owner_tenant in HTTP POST
            xref_room = WaveletName("observatory", "tile:observatory:xref", "member", "main")
            state.wave_service.grant_access(
                "xref_visitor",
                name=xref_room,
                role="contributor",
                resource_owner_tenant="workshop",
            )
            st_xref_read, res_xref_read = _http_json(
                f"{base_url}/api/wave/room?tenant_id=observatory&context_resource_id=tile:observatory:xref&audience_policy=member&thread_id=main&principal=xref_visitor"
            )
            assert st_xref_read == 200 and res_xref_read["reference_only"] is True and res_xref_read["canWrite"] is False, (st_xref_read, res_xref_read)
            st_xref_write, _ = _http_json(
                f"{base_url}/api/wave/delta",
                method="POST",
                principal="xref_visitor",
                body={
                    "tenant_id": "observatory",
                    "context_resource_id": "tile:observatory:xref",
                    "audience_policy": "member",
                    "thread_id": "main",
                    "base_version": 0,
                    "actor_kind": "human",
                    "client_op_id": "op_xref_bypass",
                    "ops": [{"kind": "create_blip", "blip_id": "b_x", "body": "bypass attempt"}],
                },
            )
            assert st_xref_write == 403, st_xref_write
            # 3) Malformed integer parameter on HTTP delta returns 400 (never 500)
            st_bad_int, _ = _http_json(
                f"{base_url}/api/wave/delta",
                method="POST",
                principal="xref_visitor",
                body={
                    "tenant_id": "observatory",
                    "context_resource_id": "tile:observatory:xref",
                    "audience_policy": "member",
                    "thread_id": "main",
                    "base_version": "not_an_int",
                    "actor_kind": "human",
                    "client_op_id": "op_bad_int",
                    "ops": [{"kind": "create_blip", "blip_id": "b_x", "body": "x"}],
                },
            )
            assert st_bad_int == 400, st_bad_int
        finally:
            server.shutdown()
            server.server_close()
            state.close()
            thread.join(timeout=2.0)

    post_hashes = engine_file_hashes()
    report["engine_hashes_identical"] = pre_hashes == post_hashes
    report["engine_file_count"] = len(post_hashes)
    assert report["engine_hashes_identical"], "engine files modified during E2E test run"
    report["passed"] = len(report["runs"]) == 4 and all(r["passed"] for r in report["runs"])
    out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot-dir", type=Path, default=Path(tempfile.gettempdir()) / "wave_e2e_shots")
    parser.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "wave_e2e_report.json")
    args = parser.parse_args()
    res = run_wave_e2e_checks(args.screenshot_dir.resolve(), args.out.resolve())
    print(json.dumps({"passed": res["passed"], "runs": len(res["runs"]), "engine_hashes_identical": res["engine_hashes_identical"]}))
    if not res["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
