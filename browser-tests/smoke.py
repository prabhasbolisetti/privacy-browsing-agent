"""Opt-in Chrome smoke test. Uses a temporary profile and only public, read-only goals."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from app.main import create_app
from app.planner.planner import AgentPlanner
from app.vision.ollama_vlm import OllamaVLMClient, OllamaVLMError


class NoModel(OllamaVLMClient):
    async def analyze(self, context):
        raise OllamaVLMError("No deterministic match. Live benchmark does not run Ollama.")


@contextmanager
def serve(planner=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = create_app(planner or AgentPlanner(vlm_client=NoModel()))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("Could not start local planner")
            time.sleep(0.02)
        try:
            yield "http://127.0.0.1:" + str(sock.getsockname()[1])
        finally:
            server.should_exit = True
            thread.join(timeout=5)


@contextmanager
def chrome():
    extension = ROOT / "extension"
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            profile,
            channel="chromium",
            headless=True,
            # A fixed viewport differs in size from Chrome's own capture, which misplaces masks.
            no_viewport=True,
            args=[
                f"--disable-extensions-except={extension}",
                f"--load-extension={extension}",
                "--window-size=1360,900",
            ],
        )
        try:
            worker = (browser.service_workers or [browser.wait_for_event("serviceworker")])[0]
            panel = browser.new_page()
            panel.goto(worker.url.split("/background/")[0] + "/sidepanel/sidepanel.html")
            panel.evaluate(
                """() => {
                window.events = [];
                chrome.runtime.onMessage.addListener(m => {
                  if (m.type.startsWith("AGENT_")) events.push(m);
                });
            }"""
            )
            page = browser.pages[0]
            page.bring_to_front()
            yield panel, page
        finally:
            browser.close()


def message(panel, kind, **kwargs):
    return panel.evaluate("msg => chrome.runtime.sendMessage(msg)", dict(type=kind, **kwargs))


def run(panel, server, goal, steps):
    panel.evaluate("events.length = 0")
    message(
        panel,
        "START_AGENT",
        payload=dict(goal=goal, serverUrl=server, maxSteps=steps, requireApproval=False),
    )
    panel.wait_for_function(
        """() => events.some(m =>
        (m.type === 'AGENT_RUN_STATE' && !m.running) || (m.type === 'AGENT_LOG' && m.level === 'error') ||
        m.type === 'AGENT_APPROVAL_REQUIRED')""",
        timeout=90000,
    )
    events = panel.evaluate(
        """() => events.map(m => ({
        type:m.type, error:m.message || m.exec_error, status:m.response?.status,
        command:m.response?.command, backend:m.redaction_summary?.backend
    }))"""
    )
    actions = []
    for event in events:
        if (
            event.get("error")
            or event["type"] == "AGENT_APPROVAL_REQUIRED"
            or event.get("status") == "blocked"
        ):
            message(panel, "STOP_AGENT")
            raise AssertionError(event)
        if event.get("command"):
            if event["command"]["action"] != "navigate":
                assert event["backend"] in ("webgpu", "wasm")
            actions.append(event["command"]["action"])
    return actions


def benchmark():
    cases = [
        ("https://www.wikipedia.org/", "Search for Solar System", 2, "**/wiki/Solar_System*"),
        (
            "https://books.toscrape.com/",
            "Open the first result",
            1,
            "**/a-light-in-the-attic_1000/index.html",
        ),
        ("https://quotes.toscrape.com/", "Go to the next page", 2, "**/page/2/"),
        (
            "https://www.selenium.dev/selenium/web/web-form.html",
            "Fill Text input with Bengaluru",
            1,
            None,
        ),
        ("https://docs.python.org/3/", "Click Tutorial", 1, "**/tutorial/*"),
    ]
    results = []
    with serve() as server, chrome() as (panel, page):
        warmup = message(panel, "WARMUP_MODEL")
        print(warmup, flush=True)
        assert warmup["ok"]
        print("Chrome", page.context.browser.version, flush=True)
        for url, goal, steps, destination in cases:
            row = dict(site=url, goal=goal, passed=False)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1000)
                row["actions"] = run(panel, server, goal, steps)
                if destination:
                    page.wait_for_url(destination, timeout=10000, wait_until="domcontentloaded")
                else:
                    assert page.locator('[name="my-text"]').input_value(timeout=5000) == "Bengaluru"
                assert len(row["actions"]) == steps
                row["passed"] = True
            except Exception as exc:
                row["error"] = str(exc)[:400]
            print(json.dumps(row), flush=True)
            results.append(row)
        count = sum(row["passed"] for row in results)
        print(f"{count}/{len(results)} independently verified goals")
        return count == len(results)


if __name__ == "__main__":
    sys.exit(0 if benchmark() else 1)
