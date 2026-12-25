"""Run against synthetic data in an isolated Chrome for Testing profile."""

import json

from smoke import ROOT, chrome, message, run, serve


def extract(panel):
    return panel.evaluate(
        """async () => {
      const [tab] = await chrome.tabs.query({active:true,lastFocusedWindow:true});
      const response = await chrome.tabs.sendMessage(tab.id, {type:"EXTRACT_DOM_CONTEXT",fullPage:false});
      if (!response?.ok) throw Error(response?.error || "No DOM response");
      return response.data;
    }"""
    )


def leaked_pixels(panel, preview):
    """Count strongly magenta pixels, the colour given to private text before capture."""
    return panel.evaluate(
        """async url => {
        const img = new Image(); img.src = url; await img.decode();
        const c = document.createElement("canvas"); c.width = img.width; c.height = img.height;
        const ctx = c.getContext("2d"); ctx.drawImage(img, 0, 0);
        const d = ctx.getImageData(0, 0, c.width, c.height).data;
        let count = 0;
        for (let i = 0; i < d.length; i += 4)
          if (d[i] > d[i+1] + 60 && d[i+2] > d[i+1] + 60) count++;
        return count;
    }""",
        preview["sanitizedPreviewUrl"],
    )


def check():
    with serve() as server, chrome() as (panel, page):
        page.route(
            server + "/reports*", lambda route: route.fulfill(path=ROOT / "test-page/reports.html")
        )
        page.goto(server + "/reports?token=not-for-the-model")
        page.evaluate(
            """() => {
          document.title += " 9123456789";
          document.body.insertAdjacentHTML("beforeend", `
            <span data-pii><b>Private Name</b></span>
            <a href="/secret?token=hidden">Safe link</a>
            <input name="pan_number" value="not-a-real-pan">
            <input name="aadhaarNumber">
            <input placeholder="UPI ID">
            <input value="9888800000">
            <div hidden>Not visible</div>
            <div id="host"></div>`);
          document.querySelector("#host").attachShadow({mode:"open"}).innerHTML =
            '<input name="upi_id" value="private-shadow">';
        }"""
        )
        page.wait_for_timeout(300)
        data = extract(panel)
        for private in [
            "2345",
            "6789",
            "0123",
            "ABCDE1234F",
            "demo.user@oksbi",
            "9876543210",
            "9123456789",
            "not-for-the-model",
            "Private Name",
            "token=hidden",
            "Not visible",
            "not-a-real-pan",
            "9888800000",
            "private-shadow",
        ]:
            assert private not in json.dumps(
                [data["page"], data["elements"]], ensure_ascii=False
            ), private
        assert sum(e["sensitive"] for e in data["elements"]) == 5
        assert any(e["in_shadow_dom"] and e["sensitive"] for e in data["elements"])
        reasons = {r["reason"] for r in data["piiRegions"]}
        assert {
            "pii_aadhaar",
            "pii_pan",
            "pii_mobile",
            "pii_upi",
            "explicit_pii_text",
        } <= reasons, reasons
        preview = message(panel, "PREVIEW_REDACTION")
        assert preview["ok"], preview.get("error")
        # Inspect actual encoded pixels near the top-left of every text mask.
        assert panel.evaluate(
            """async ({url, regions, width, height}) => {
            const img = new Image(); img.src=url; await img.decode();
            const c = document.createElement("canvas");
            c.width=img.width; c.height=img.height;
            const ctx = c.getContext("2d"); ctx.drawImage(img,0,0);
            return regions.every(({box:b}) => {
                const x = (b.x + Math.min(3,b.width/2))*img.width/width;
                const y = (b.y + Math.min(3,b.height/2))*img.height/height;
                const [r,g,blue] = ctx.getImageData(x,y,1,1).data;
                return r+g+blue < 180;
            });
        }""",
            dict(url=preview["sanitizedPreviewUrl"], regions=data["piiRegions"], **data["viewport"]),
        )
        print("PASS – private values absent from DOM payload and masked in the WebP preview", flush=True)
        # Dark masks prove nothing if they miss, so colour the private text and look for leftovers.
        page.add_style_tag(content="dd { color: #f0f !important }")
        assert leaked_pixels(panel, message(panel, "PREVIEW_REDACTION")) == 0
        # The same test must be able to fail: public text in that colour has to be found.
        page.add_style_tag(content="h1 { color: #f0f !important }")
        assert leaked_pixels(panel, message(panel, "PREVIEW_REDACTION")) > 100
        print("PASS – masks cover every pixel of the private text", flush=True)
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 2})
        page.wait_for_timeout(300)
        zoomed = message(panel, "PREVIEW_REDACTION")
        assert not zoomed["ok"] and "pinch-zoomed" in zoomed["error"], zoomed
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
        page.wait_for_timeout(300)
        print("PASS – a pinch-zoomed page is blocked", flush=True)
        assert run(panel, server, "Select Hindi from Language", 2) == ["select", "done"]
        assert page.locator("select").input_value() == "Hindi"
        assert run(panel, server, "Search for cloud and open the first result", 4) == [
            "type",
            "click",
            "click",
            "done",
        ]
        assert page.url.endswith("#cloud") and page.locator("#status").inner_text() == "Opened report"
        print("PASS – exact option and multi-step search, submit, open and stop", flush=True)
        panel.evaluate("events.length=0")
        message(
            panel,
            "START_AGENT",
            payload=dict(goal="Search for ocean", serverUrl=server, requireApproval=True),
        )
        panel.wait_for_function("() => events.some(m => m.type === 'AGENT_APPROVAL_REQUIRED')")
        pending = message(panel, "GET_RUN_STATE")["pendingApproval"]
        page.locator("input[type=search]").evaluate("el=>el.type='password'")
        message(panel, "APPROVE_ACTION", sessionId=pending["sessionId"], step=pending["step"])
        panel.wait_for_function("() => events.some(m=>m.type === 'AGENT_RUN_STATE' && !m.running)")
        assert panel.evaluate("events.some(m=>m.exec_error?.includes('changed since planning'))")
        assert page.locator("input[type=password]").input_value() == "cloud"
        print("PASS – a field changed to password during approval is rejected", flush=True)


if __name__ == "__main__":
    check()
