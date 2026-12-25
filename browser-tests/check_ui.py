"""Drive the chat panel itself against the synthetic report page. Takes about 30 seconds.

Pass --shots DIR to also save panel screenshots for the documentation.
"""

import base64
import sys
from contextlib import contextmanager
from pathlib import Path

from smoke import ROOT, chrome, serve

GOAL = "Search for cloud and open the first result"
SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None


def click(panel, selector):
    # The agent acts on the active tab, so the panel must stay a background tab here.
    # DOM clicks avoid bringing it to the front. They still respect disabled controls.
    panel.wait_for_function(
        "s => { const e = document.querySelector(s); return e && !e.disabled }", arg=selector
    )
    panel.evaluate("s => document.querySelector(s).click()", selector)


def text(panel, selector):
    return panel.evaluate("s => [...document.querySelectorAll(s)].at(-1)?.innerText || ''", selector)


def write(panel, goal):
    panel.evaluate(
        """goal => { const e = document.querySelector("#goal-input"); e.value = goal;
        e.dispatchEvent(new Event("input", {bubbles: true})); }""",
        goal,
    )


def send(panel, goal):
    write(panel, goal)
    click(panel, "#send-btn")


def idle(panel):
    panel.wait_for_function("() => !document.body.classList.contains('running')", timeout=30000)


def shot(panel, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        panel.wait_for_timeout(900)
        data = panel.context.new_cdp_session(panel).send("Page.captureScreenshot")["data"]
        (SHOTS / f"{name}.png").write_bytes(base64.b64decode(data))


def resize(panel, width, height):
    # Playwright's own resize changes the whole window, including the page being captured.
    session = panel.context.new_cdp_session(panel)
    session.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": height, "deviceScaleFactor": 2, "mobile": False},
    )


@contextmanager
def panel_on_reports(server):
    with chrome() as (panel, page):
        errors = []
        panel.on("pageerror", lambda error: errors.append(str(error)))
        resize(panel, 400, 760)
        page.route(
            server + "/reports", lambda route: route.fulfill(path=ROOT / "test-page/reports.html")
        )
        page.goto(server + "/reports")
        panel.evaluate(
            """url => { const e = document.querySelector("#server-url"); e.value = url;
            e.dispatchEvent(new Event("change")); }""",
            server,
        )
        yield panel, page
        assert not errors, errors


def check():
    with serve() as server, panel_on_reports(server) as (panel, page):
        panel.wait_for_function("() => document.querySelector('#status-btn').dataset.state === 'online'")
        shot(panel, "panel-welcome")
        print("PASS – panel reports a connected planner", flush=True)

        send(panel, "Search for demo.user@oksbi")
        assert "personal data" in text(panel, "#composer-error")
        assert not panel.evaluate("document.querySelectorAll('.goal').length")
        write(panel, "")
        print("PASS – a goal with personal data never leaves the composer", flush=True)

        send(panel, GOAL)
        panel.wait_for_selector(".live", state="attached")
        shot(panel, "panel-working")
        expected = ["Type “cloud” into Search reports", "Click Search", "Click Cloud capacity review"]
        for number, action in enumerate(expected, 1):
            panel.wait_for_function(
                "n => document.querySelector('.ask-title')?.innerText.includes(`Step ${n} `)",
                arg=number,
                timeout=30000,
            )
            assert text(panel, ".ask-action") == action, text(panel, ".ask-action")
            if number == 1:
                assert page.locator("input[type=search]").input_value() == "", "acted before approval"
                shot(panel, "panel-approval")
            click(panel, ".ask .primary")
        idle(panel)
        assert page.locator("#status").inner_text() == "Opened report"
        steps = panel.evaluate("[...document.querySelectorAll('.step > div > div')].map(e => e.innerText)")
        assert steps == [
            "Typed “cloud” into Search reports",
            "Clicked Search",
            "Clicked Cloud capacity review",
        ], steps
        assert text(panel, ".closing p") == "I clicked it. Check that the page shows what you wanted."
        shot(panel, "panel-done")
        print("PASS – approved each step, then finished", flush=True)

        send(panel, "Select Hindi from Language")
        panel.wait_for_selector(".ask", state="attached", timeout=30000)
        click(panel, ".ask .quiet")
        idle(panel)
        assert "Cancelled" in text(panel, ".closing p")
        assert page.locator("select").input_value() == "English"
        print("PASS – Cancel leaves the page unchanged", flush=True)

        send(panel, "Select Hindi from Language")
        panel.wait_for_selector(".ask", state="attached", timeout=30000)
        click(panel, "#send-btn")
        idle(panel)
        assert text(panel, ".closing p") == "Stopped.", text(panel, ".closing p")
        assert page.locator("select").input_value() == "English"
        print("PASS – the send button stops an active run", flush=True)

        click(panel, "#new-btn")
        send(panel, f"Go to {server}/reports, {GOAL.lower()}, then select Hindi from Language")
        click(panel, ".ask .all")
        idle(panel)
        assert text(panel, ".closing p").startswith("All 3 tasks ran"), text(panel, ".closing p")
        assert page.locator("#status").inner_text() == "Opened report"
        assert page.locator("select").input_value() == "Hindi"
        shot(panel, "panel-bulk")
        print("PASS – one message ran three tasks after one approval", flush=True)

        click(panel, "#new-btn")
        click(panel, "#preview-btn")
        idle(panel)
        assert "Masked" in text(panel, ".shot figcaption")
        shot(panel, "panel-masking")
        print("PASS – the masking preview appears in the chat", flush=True)

        before = panel.evaluate("document.querySelectorAll('.goal').length")
        assert panel.evaluate("document.querySelector('#attach-item').getAttribute('aria-disabled')") == "true"
        click(panel, "#attach-item")
        assert panel.evaluate("document.querySelectorAll('.goal').length") == before

        panel.evaluate(
            """() => { const e = document.querySelector("#server-url"); e.value = "http://127.0.0.1:9";
            e.dispatchEvent(new Event("change")); }"""
        )
        panel.wait_for_function("() => document.querySelector('#status-btn').dataset.state === 'offline'")
        send(panel, "Click Search")
        idle(panel)
        assert "can't reach the local planner" in text(panel, ".closing p")
        shot(panel, "panel-offline")
        print("PASS – an offline planner is explained", flush=True)

        for width in (320, 400, 640):
            resize(panel, width, 700)
            assert panel.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        print("PASS – no sideways scrolling from 320 to 640 pixels", flush=True)


if __name__ == "__main__":
    check()
