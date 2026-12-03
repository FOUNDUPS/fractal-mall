"""Optional offline browser checks for Case 003. Requires Playwright and its browsers."""

from pathlib import Path
from playwright.sync_api import expect, sync_playwright


FILE = Path(__file__).resolve().parents[1] / "cases/source-return/index.html"
URL = "https://fixture.invalid/"


def exercise(page):
    page.goto(URL)
    at = page.locator
    page.set_default_timeout(4000)
    expect(at("#position")).to_contain_text("HPC / vote.contact")
    at("#another").click()
    origin = at("#position").inner_text()
    assert "§2" in origin
    for lens in ["Module", "Skill"]:
        at('[data-view="' + lens + '"]').click()
        expect(at("#" + lens)).to_be_visible()
        expect(at("#reply")).to_be_hidden()
        at("#back").click()
        expect(at("#position")).to_have_text(origin)
        expect(at('[data-view="Paper"]')).to_be_focused()
    at("#reply").click()
    expect(at("#origin")).to_have_text(origin)
    at("#save").click()
    expect(at("#notice")).to_contain_text("Consent required")
    at("#consent").check()
    at("#length").fill("61")
    at("#save").click()
    expect(at("#notice")).to_contain_text("from 1 to 60")
    at("#length").fill("60")
    at("#save").click()
    expect(at("#notice")).to_contain_text("Nothing published")
    at("#save").click()
    expect(at("#notice")).to_contain_text("One receipt")
    at("#return").click()
    expect(at("#reply")).to_be_focused()
    expect(at("#count")).to_have_text("1 reply")
    expect(at("#attachment")).to_contain_text("60 seconds")
    expect(at("#position")).to_have_text(origin)
    expect(at("#score button")).to_have_count(7)
    for n in (0, -3, 3):
        at('#score button[value="' + str(n) + '"]').click()
        expect(at("#value")).to_have_text("Your rating " + str(n))
    at("#clear").click()
    expect(at("#value")).to_have_text("Unrated")

    at('[data-caller="Vote"]').click()
    expect(at("#responses")).to_be_hidden()
    at('[data-view="Video"]').click()
    at("#time").press("ArrowRight")
    video = at("#position").inner_text()
    assert "55s" in video and "Vote" in video
    for scenario in ["denied", "expired", "changed", "failed", "cancel"]:
        at("#reply").click()
        expect(at("#origin")).to_have_text(video)
        if scenario != "cancel":
            at("#consent").check()
            at("#condition").select_option(scenario)
            at("#save").click()
            expect(at("#notice")).to_contain_text("Nothing saved")
            at("#condition").select_option("ok")
            at("#save").click()
            expect(at("#notice")).to_contain_text("Request closed")
        at("#return").click()
        expect(at("#position")).to_have_text(video)
        expect(at("#responses")).to_be_hidden()
    at("#reply").click()
    at("#consent").check()
    at("#save").click()
    at("#return").click()
    expect(at("#count")).to_have_text("1 reply")
    expect(at("#time")).to_have_value("55")
    at("#time").press("ArrowLeft")
    expect(at("#responses")).to_be_hidden()
    at("#time").press("ArrowRight")
    expect(at("#responses")).to_be_visible()
    at('[data-caller="HPC"]').click()
    expect(at("#position")).to_have_text(origin)
    expect(at("#attachment")).to_contain_text("60 seconds")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.reload()
    expect(at("#responses")).to_be_hidden()


def main():
    with sync_playwright() as p:
        for engine in (p.chromium, p.webkit):
            with engine.launch() as browser:
                for width, height in [(1280, 800), (390, 844)]:
                    # Serve the fixture in memory. WebKit on Windows can reject file: navigation.
                    context = browser.new_context(viewport={"width": width, "height": height})
                    context.route("**/*", lambda route: route.fulfill(
                        body=FILE.read_bytes(), content_type="text/html; charset=utf-8"
                    ) if route.request.url == URL else route.abort())
                    page = context.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    exercise(page)
                    assert not errors, errors
                    print(engine.name, browser.version, width, height, "passed")
                    context.close()


if __name__ == "__main__":
    main()
