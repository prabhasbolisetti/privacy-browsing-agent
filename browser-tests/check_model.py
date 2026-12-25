"""Optional end-to-end test of one local Ollama fallback with a synthetic report page."""

import os

from smoke import ROOT, AgentPlanner, OllamaVLMClient, chrome, run, serve


def check():
    model = OllamaVLMClient(model=os.getenv("OLLAMA_MODEL", "qwen2.5vl:3b"))
    with serve(AgentPlanner(vlm_client=model)) as server, chrome() as (panel, page):
        page.route(
            server + "/reports", lambda route: route.fulfill(path=ROOT / "test-page/reports.html")
        )
        page.goto(server + "/reports")
        actions = run(panel, server, "Use the language picker to switch to Hindi", 1)
        print(actions, panel.evaluate("() => events.find(m=>m.response)?.response?.explanation"))
        latency = panel.evaluate("() => events.find(m=>m.response)?.response?.timings_ms.vlm_ms")
        assert latency > 0
        assert actions == ["select"] and page.locator("select").input_value() == "Hindi"
        print(f"PASS – {model.model} selected Hindi in the browser. Model time {latency} ms")


if __name__ == "__main__":
    check()
