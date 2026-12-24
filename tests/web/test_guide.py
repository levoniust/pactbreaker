"""Tests for the web guide: the rules page (#/rules) and the first-game guide overlay.

Headless Chromium (playwright) against the real server, at 1280x800, 820x1180 and
390x844: nothing wider than the screen, keyboard works, no console errors. The
main.js and base.css stand-ins live in the test's temporary web folder, never in src.
"""

from __future__ import annotations

import os
import shutil
import threading

import pytest

from pactbreaker import server as srv

SIZES = [(1280, 800), (820, 1180), (390, 844)]

MAIN_STANDIN = """
// tiny stand-in for js/main.js: the router, for guide tests only
import { show } from "./guide.js";
const app = document.getElementById("app");
function route() {
  if (location.hash === "#/rules" || location.hash === "" || location.hash === "#/") show(app, {});
}
window.addEventListener("hashchange", route);
route();
"""

INDEX_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pactbreaker guide test</title>
<link rel="stylesheet" href="css/base.css"></head>
<body>
<div id="app"></div>
<div id="toasts" aria-live="polite"></div>
<script type="module" src="js/main.js"></script>
</body>
</html>
"""


@pytest.fixture
def site(tmp_path, browser):
    """The real server serving a temporary web folder: the real guide files plus stand-ins."""
    src_web = os.path.join(os.path.dirname(srv.__file__), "web")
    web = tmp_path / "web"
    (web / "js").mkdir(parents=True)
    (web / "css").mkdir()
    for name in ("guide.js", "ui.js"):
        shutil.copy(os.path.join(src_web, "js", name), web / "js" / name)
    shutil.copy(os.path.join(src_web, "css", "guide.css"), web / "css" / "guide.css")
    (web / "js" / "main.js").write_text(MAIN_STANDIN, encoding="utf-8")
    (web / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (web / "css" / "base.css").write_text("body { margin: 0; font-family: sans-serif; background: #fff; color: #111; }\n", encoding="utf-8")
    httpd = srv.GameServer(("127.0.0.1", 0), str(tmp_path / "data"), web_dir=str(web))
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:%d" % httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def open_page(browser, site, width, height):
    """A page with console errors collected. Returns (page, errors)."""
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.goto(site + "/#/rules")
    page.wait_for_selector(".gu")
    return ctx, page, errors


# --- the rules page -------------------------------------------------------------------------


def test_rules_page_renders(browser, site):
    ctx, page, errors = open_page(browser, site, 1280, 800)
    try:
        assert page.locator(".gu-title").inner_text() == "How to play Pactbreaker"
        assert page.locator(".gu-toc-link").count() == 10
        for sid in ["idea", "setup", "turn", "armies", "fight", "talk", "pacts", "death", "plague", "win"]:
            assert page.locator("#gu-" + sid).count() == 1, sid
        # the three small drawings: attack with dice, cut-off land, pact with a stake
        assert page.locator("svg.gu-draw").count() == 3
        assert page.locator("svg.gu-draw[role=img][aria-label]").count() == 3
        # a table of the Black Death example
        assert page.locator(".gu-table tbody tr").count() == 6
        # the css link was added exactly once
        assert page.locator("link[href$='guide.css']").count() == 1
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("width,height", SIZES)
def test_nothing_wider_than_the_screen(browser, site, width, height):
    ctx, page, errors = open_page(browser, site, width, height)
    try:
        overflow = page.evaluate(
            """() => {
                const bad = [];
                const w = document.documentElement.clientWidth;
                if (document.documentElement.scrollWidth > w + 1) bad.push("document");
                for (const n of document.querySelectorAll(".gu *")) {
                    const r = n.getBoundingClientRect();
                    if (r.width > 0 && (r.right > w + 1 || r.left < -1)) bad.push(n.className || n.tagName);
                }
                return bad;
            }"""
        )
        assert not overflow, overflow
        assert not errors, errors
    finally:
        ctx.close()


def test_keyboard_toc_and_focus(browser, site):
    ctx, page, errors = open_page(browser, site, 1280, 800)
    try:
        # Tab from the top reaches the table of contents links
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.textContent") == "Back"  # the way back comes first
        page.keyboard.press("Tab")
        first = page.evaluate("() => document.activeElement.className")
        assert "gu-toc-link" in first, first
        # Enter on a link jumps to the section and focuses its heading
        page.keyboard.press("Enter")
        assert page.evaluate("() => document.activeElement.id") == "gu-idea"
        # the address did not change: still on the rules page
        assert page.evaluate("() => location.hash") == "#/rules"
        assert not errors, errors
    finally:
        ctx.close()


def test_guide_overlay_steps(browser, site):
    ctx, page, errors = open_page(browser, site, 1280, 800)
    try:
        page.evaluate(
            """async () => {
                const m = await import("/js/guide.js");
                window.__guide = m.startGuide(document.getElementById("app"), {});
            }"""
        )
        assert page.locator(".gu-overlay").count() == 1
        assert page.locator(".gu-step-count").inner_text() == "Step 1 of 6"
        assert page.locator(".gu-btn[disabled]").count() == 1  # Back disabled on the first step
        for i in range(2, 7):
            page.keyboard.press("Tab")  # focus stays inside the dialog
            page.locator(".gu-primary").click()
            assert page.locator(".gu-step-count").inner_text() == "Step %d of 6" % i
        assert page.locator(".gu-primary").inner_text() == "Play"
        page.keyboard.press("Escape")
        assert page.locator(".gu-overlay").count() == 0
        assert not errors, errors
    finally:
        ctx.close()


def test_the_introduction_can_be_skipped(browser, site):
    ctx, page, errors = open_page(browser, site, 390, 844)
    try:
        page.evaluate("""async () => {
            const m = await import("/js/guide.js");
            m.startGuide(document.getElementById("app"), { onClose: () => { window.guideClosed = true; } });
        }""")
        skip = page.get_by_role("button", name="Skip", exact=True)
        for _step in range(5):
            assert skip.is_visible()
            page.locator(".gu-primary").click()
        assert skip.is_hidden()  # the last step has "Play"
        page.get_by_role("button", name="Back", exact=True).last.click()
        skip.click()
        assert page.locator(".gu-overlay").count() == 0 and page.evaluate("window.guideClosed") is True
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("width, height", [(390, 844), (360, 640), (320, 480), (844, 390)])
def test_the_buttons_of_the_introduction_never_leave_the_screen(browser, site, width, height):
    ctx, page, errors = open_page(browser, site, width, height)
    try:
        page.evaluate("""async () => { (await import("/js/guide.js")).startGuide(document.getElementById("app"), {}); }""")
        for step in range(6):
            box = page.locator(".gu-primary").bounding_box()
            assert box["y"] >= 0 and box["y"] + box["height"] <= height, (step, box)
            assert page.locator(".gu-step-body").evaluate("n => n.clientHeight") > 40, step
            page.locator(".gu-primary").click()
        assert page.locator(".gu-overlay").count() == 0
        assert not errors, errors
    finally:
        ctx.close()


# --- odd inputs -----------------------------------------------------------------------------


def test_odd_inputs_do_not_break(browser, site):
    ctx, page, errors = open_page(browser, site, 390, 844)
    try:
        result = page.evaluate(
            """async () => {
                const m = await import("/js/guide.js");
                const app = document.getElementById("app");
                const out = [];
                try { m.show(null, {}); out.push("null-ok"); } catch (e) { out.push("null-fail"); }
                try { m.show(app, null); m.show(app, { section: "nope" }); out.push("params-ok"); } catch (e) { out.push("params-fail"); }
                try { m.show(app, "not-an-object"); out.push("string-params-ok"); } catch (e) { out.push("string-params-fail"); }
                try { m.startGuide(app); out.push("guide-no-opts-ok"); } catch (e) { out.push("guide-no-opts-fail"); }
                try { m.startGuide(null, {}); out.push("guide-null-ok"); } catch (e) { out.push("guide-null-fail"); }
                try { m.startGuide(app, { onClose: "not a function" }); out.push("guide-bad-onclose-ok"); } catch (e) { out.push("guide-bad-onclose-fail"); }
                // two guides at once: the second replaces the first, never stacks
                m.startGuide(app, {});
                m.startGuide(app, {});
                out.push("overlays:" + document.querySelectorAll(".gu-overlay").length);
                // show() twice: the page is replaced, not doubled, and the css link stays single
                m.show(app, {});
                out.push("overlays-after-show:" + document.querySelectorAll(".gu-overlay").length);
                out.push("sections:" + document.querySelectorAll(".gu-sec").length);
                out.push("css-links:" + document.querySelectorAll("link[href$='guide.css']").length);
                return out;
            }"""
        )
        assert "null-fail" not in result and "params-fail" not in result and "string-params-fail" not in result
        assert "guide-no-opts-fail" not in result and "guide-null-fail" not in result
        assert "guide-bad-onclose-fail" not in result
        assert "overlays:1" in result
        assert "overlays-after-show:0" in result
        assert "sections:10" in result  # show() replaced the overlay page, sections not doubled
        assert "css-links:1" in result
        assert not errors, errors
    finally:
        ctx.close()