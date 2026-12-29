"""B4-B7 Playwright verification of empty standalone engine and unfamiliar FoundUp attachment."""

import argparse
import hashlib
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.mapper import map_repository
from engine.server import EngineServerState, create_engine_server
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


def check_layout_geometry(page, tag):
    m = page.evaluate("""() => {
      const vw = window.innerWidth, vh = window.innerHeight;
      const docOverflow = document.documentElement.scrollWidth - vw;
      const buttons = Array.from(document.querySelectorAll('#engineDock button, .engine-tab-btn, .engine-rail-btn, .engine-action-btn'))
        .filter(el => {
          const s = getComputedStyle(el);
          const r = el.getBoundingClientRect();
          return s.display !== 'none' && s.visibility !== 'hidden' && !el.closest('[hidden]') && r.width > 0;
        })
        .map(el => {
          const r = el.getBoundingClientRect();
          return { id: el.id || el.className, w: r.width, h: r.height, x: r.x, right: r.right, bottom: r.bottom };
        });
      const small = buttons.filter(b => b.w < 43.5 || b.h < 43.5);
      const clipped = buttons.filter(b => b.x < -1 || b.right > vw + 1 || b.bottom > vh + 1);
      const boxOf = id => {
        const node = document.getElementById(id);
        if (!node || node.hasAttribute('hidden')) return null;
        const r = node.getBoundingClientRect();
        return { x: Math.round(r.x * 10) / 10, y: Math.round(r.y * 10) / 10, width: Math.round(r.width * 10) / 10, height: Math.round(r.height * 10) / 10 };
      };
      return {
        vw, vh, docOverflow, small, clipped,
        stage: boxOf('engineStage'),
        rail: boxOf('engineRail'),
        dock: boxOf('engineDockZone'),
      };
    }""")
    assert m["docOverflow"] <= 1, {tag: "horizontal_overflow", "metrics": m}
    assert not m["small"], {tag: "small_touch_targets", "metrics": m}
    assert not m["clipped"], {tag: "clipped_controls", "metrics": m}
    return m


def max_edge_delta(a, b):
    return max(
        abs(a["x"] - b["x"]),
        abs(a["y"] - b["y"]),
        abs(a["width"] - b["width"]),
        abs(a["height"] - b["height"]),
    )


def check_caller_permissions(page, state, base_url):
    """Keep the public caller while updating the private tiles around it."""
    principal = "field_researcher"
    private_id = "tile:workshop:private_key_note"
    access = state.access_control
    access.grant(principal, "workshop", private_id)
    try:
        page.goto(f"{base_url}/?principal={principal}", wait_until="domcontentloaded")
        for name in ("root", "block", "notes"):
            page.locator(f'.engine-tile[data-tile-id="tile:workshop:{name}"]').click()
        sibling = page.locator(f'#engineRail [data-tile-id="{private_id}"]')
        expect(sibling).to_be_visible()
        page.locator('[data-cross-link-target="tile:observatory:module"]').click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("Calibration module")
        access.revoke(principal, "workshop", private_id)
        page.locator("#engineBtnBack").click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("bench_notes.md")
        expect(sibling).to_have_count(0)
        expect(page.locator('#engineRail [data-tile-id="tile:workshop:notes"]')).to_be_visible()

        # A second Back must use the newly projected child count as well.
        page.locator("#engineBtnBack").click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("Bench block")
        expect(page.locator("#engineGrid .engine-tile")).to_have_count(1)
        expect(page.locator("#engineGrid")).not_to_contain_text("private_audit_log.md")

        def visit_private_then_public():
            access.grant(principal, "workshop", private_id)
            page.reload(wait_until="domcontentloaded")
            for name in ("root", "block", "private_key_note"):
                page.locator(f'.engine-tile[data-tile-id="tile:workshop:{name}"]').click()
            expect(page.locator("#engineStageTitle")).to_have_text("private_audit_log.md")
            page.locator('#engineRail [data-tile-id="tile:workshop:notes"]').click()
            expect(page.locator("#engineBreadcrumb")).to_have_text("bench_notes.md")

        # A revoked caller cannot be restored from history, even if its
        # sibling is still public. The permitted fallback is the Mall root.
        visit_private_then_public()
        access.revoke(principal, "workshop", private_id)
        page.locator("#engineBtnBack").click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("Mall Root")
        expect(page.locator("#engineGrid .engine-tile")).to_have_count(3)
        expect(page.locator("body")).not_to_contain_text("private_audit_log.md")

        # Revoke after Back has refreshed the graph but before the tile read.
        # The denial screen must not repeat the revoked identifier or title.
        visit_private_then_public()

        def revoke_before_read(route):
            access.revoke(principal, "workshop", private_id)
            route.continue_()

        page.route("**/api/tile?*", revoke_before_read, times=1)
        page.locator("#engineBtnBack").click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("Access denied")
        expect(page.locator("#engineStagePin")).to_be_empty()
        expect(page.locator("body")).not_to_contain_text(private_id)
        expect(page.locator("body")).not_to_contain_text("private_audit_log.md")
        page.get_by_role("button", name="Return to Caller").click()
        expect(page.locator("#engineBreadcrumb")).to_have_text("Bench block")
        expect(page.locator("#engineGrid .engine-tile")).to_have_count(1)
    finally:
        access.revoke(principal, "workshop", private_id)


def run_browser_checks(screenshot_dir: Path, out_json: Path) -> dict:
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    pre_hashes = engine_file_hashes()

    state = EngineServerState()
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
        with tempfile.TemporaryDirectory() as tmp:
            built = build_unfamiliar_repo(Path(tmp) / "botanical_atlas")
            mapped = map_repository(built["repo_root"], built["initial_commit"], built["adapter"])
            baseline = load_baseline_packages()

            with sync_playwright() as pw:
                for engine_type in (pw.chromium, pw.webkit):
                    browser = engine_type.launch()
                    try:
                        for width, height in ((390, 844), (1440, 900)):
                            is_phone = width < 768
                            ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=is_phone, has_touch=is_phone)
                            page = ctx.new_page()
                            page.set_default_timeout(10000)
                            errors = []
                            page.on("pageerror", lambda err: errors.append(str(err)))
                            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

                            try:
                                # Stage 1: Empty Engine Verification (0 FoundUps attached)
                                state.registry.stage_and_commit([])
                                page.goto(base_url + "/", wait_until="domcontentloaded")
                                page.wait_for_function("() => window.fractalEngine?.getState()?.engineState === 'empty'")
                                expect(page.locator("#engineGrid .engine-empty")).to_be_visible()
                                expect(page.locator("#engineGrid .engine-empty")).to_contain_text("No FoundUps attached")
                                empty_metrics = check_layout_geometry(page, f"{engine_type.name}-{width}-empty")
                                if engine_type.name == "chromium":
                                    page.screenshot(path=screenshot_dir / f"empty-engine-{width}.png")

                                # Stage 2: Attach baseline + unfamiliar FoundUp strictly via contracts
                                state.registry.stage_and_commit(baseline + [{"manifest": mapped["manifest"], "graph": mapped["graph"]}])
                                state.register_media_from_mapped(mapped)

                                page.goto(base_url + "/", wait_until="domcontentloaded")
                                page.wait_for_function("() => document.querySelectorAll('#engineGrid .engine-tile').length === 3")
                                tile_names = page.locator("#engineGrid .engine-tile .engine-tile-name").all_inner_texts()
                                assert sorted(tile_names) == ["Botanical Atlas", "Observatory", "Workshop"], tile_names
                                root_metrics = check_layout_geometry(page, f"{engine_type.name}-{width}-root-attached")
                                if engine_type.name == "chromium":
                                    page.screenshot(path=screenshot_dir / f"unfamiliar-attached-{width}.png")

                                # Negative privacy search
                                page.locator("#engineSearchInput").fill("SECRET_CANARY_DO_NOT_LEAK_9481")
                                page.locator("#engineBtnSearch").click()
                                page.wait_for_function("() => window.fractalEngine?.getState()?.engineState === 'empty-search'")
                                page.locator("#engineBtnClear").click()
                                page.wait_for_function("() => document.querySelectorAll('#engineGrid .engine-tile').length === 3")

                                # Drill into unfamiliar botanical_atlas -> Field Notes -> field_guide.md
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:root"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:grp_field_notes"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:field_guide"]').click()
                                expect(page.locator("#engineStage")).to_be_visible()
                                expect(page.locator("#engineRail")).to_have_attribute("data-rail-mode", "chapters")

                                # Select Chapter 2
                                ch2 = page.locator('#engineRail .engine-rail-btn[data-chapter-index="1"]')
                                ch2.click()
                                expect(page.locator("#engineStageBody h2")).to_have_text("2. Root Symbiosis")
                                box_doc = check_layout_geometry(page, f"{engine_type.name}-{width}-doc")

                                # Selectable text check
                                selected_len = page.evaluate("""() => {
                                  const el = document.querySelector('#engineStageBody .engine-prose');
                                  const range = document.createRange();
                                  range.selectNodeContents(el);
                                  const sel = window.getSelection();
                                  sel.removeAllRanges();
                                  sel.addRange(range);
                                  const len = sel.toString().trim().length;
                                  sel.removeAllRanges();
                                  return len;
                                }""")
                                assert selected_len > 10, {"selectable_text_len": selected_len}

                                # Cross-link from botanical_atlas -> observatory -> Back restores Chapter 2
                                page.locator('.engine-action-btn[data-cross-link-target="tile:observatory:module"]').click()
                                expect(page.locator("#engineBreadcrumb")).to_have_text("Calibration module")
                                page.locator("#engineBtnBack").click()
                                expect(page.locator("#engineBreadcrumb")).to_have_text("field_guide.md")
                                expect(page.locator("#engineStageBody h2")).to_have_text("2. Root Symbiosis")

                                # Check stable frame geometry (<= 1px drift) between document, media, and denied embed
                                page.locator("#engineBtnBack").click()
                                page.locator("#engineBtnBack").click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:grp_recordings"]').click()
                                page.locator('.engine-tile[data-tile-id="tile:botanical_atlas:rain_audio"]').click()
                                expect(page.locator("#engineStageBody audio")).to_have_count(1)
                                box_media = check_layout_geometry(page, f"{engine_type.name}-{width}-media")
                                assert page.evaluate("() => window.fractalEngine.getState().activeMediaElements") == 1

                                # Open denied-embed sibling via rail -> tears down prior audio & keeps frame stable
                                page.locator('#engineRail .engine-rail-btn[data-tile-id="tile:botanical_atlas:denied_clip"]').click()
                                expect(page.locator("#engineStageBody .engine-denied-poster")).to_be_visible()
                                box_denied = check_layout_geometry(page, f"{engine_type.name}-{width}-denied-embed")
                                assert page.evaluate("() => window.fractalEngine.getState().activeMediaElements") == 0

                                drift_stage = max(
                                    max_edge_delta(box_doc["stage"], box_media["stage"]),
                                    max_edge_delta(box_doc["stage"], box_denied["stage"]),
                                )
                                drift_rail = max(
                                    max_edge_delta(box_doc["rail"], box_media["rail"]),
                                    max_edge_delta(box_doc["rail"], box_denied["rail"]),
                                )
                                drift_dock = max(
                                    max_edge_delta(box_doc["dock"], box_media["dock"]),
                                    max_edge_delta(box_doc["dock"], box_denied["dock"]),
                                )
                                assert max(drift_stage, drift_rail, drift_dock) <= 1.0, {
                                    "stage": drift_stage, "rail": drift_rail, "dock": drift_dock,
                                }

                                # Home returns to Mall root from deep view
                                page.locator("#engineBtnHome").click()
                                page.wait_for_function("() => document.querySelectorAll('#engineGrid .engine-tile').length === 3")

                                # Revoked grant denied via direct route + zero secret leakage
                                secret_tid = "tile:botanical_atlas:secret_coords"
                                state.access_control.grant("field_researcher", "botanical_atlas", secret_tid)
                                page.goto(f"{base_url}/?tile={secret_tid}&principal=field_researcher", wait_until="domcontentloaded")
                                expect(page.locator("#engineStageBody")).to_contain_text("SECRET_CANARY_DO_NOT_LEAK_9481")

                                state.access_control.revoke("field_researcher", "botanical_atlas", secret_tid)
                                page.goto(f"{base_url}/?tile={secret_tid}&principal=field_researcher", wait_until="domcontentloaded")
                                page.wait_for_function("() => window.fractalEngine?.getState()?.engineState === 'denied'")
                                body_text = page.locator("body").inner_text()
                                assert "SECRET_CANARY_DO_NOT_LEAK_9481" not in body_text
                                page.locator("#engineBtnHome").click()
                                page.wait_for_function("() => document.querySelectorAll('#engineGrid .engine-tile').length === 3")

                                check_caller_permissions(page, state, base_url)

                                # Ignore expected HTTP 403 console error from the intentional denied-access probe above; fail on pageerrors
                                non_denied_errors = [e for e in errors if "403" not in e]
                                assert not non_denied_errors, {"errors": non_denied_errors}

                                report["runs"].append({
                                    "engine": engine_type.name,
                                    "viewport": [width, height],
                                    "max_frame_drift_px": max(drift_stage, drift_rail, drift_dock),
                                    "selectable_text_len": selected_len,
                                    "empty_metrics": empty_metrics,
                                    "root_metrics": root_metrics,
                                    "passed": True,
                                })
                            finally:
                                ctx.close()
                    finally:
                        browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    post_hashes = engine_file_hashes()
    report["engine_hashes_identical"] = pre_hashes == post_hashes
    report["engine_file_count"] = len(post_hashes)
    assert report["engine_hashes_identical"], "engine files modified during test run"
    report["passed"] = len(report["runs"]) == 4 and all(r["passed"] for r in report["runs"])
    out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot-dir", type=Path, default=Path(tempfile.gettempdir()) / "fractal_mall_shots")
    parser.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "fractal_mall_browser_report.json")
    args = parser.parse_args()
    res = run_browser_checks(args.screenshot_dir.resolve(), args.out.resolve())
    print(json.dumps({"passed": res["passed"], "runs": len(res["runs"]), "engine_hashes_identical": res["engine_hashes_identical"]}))
    if not res["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
