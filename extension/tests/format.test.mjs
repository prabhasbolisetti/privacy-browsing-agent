import { test } from "node:test";
import assert from "node:assert/strict";
import "../sidepanel/format.js";

const { describe, describeMasks, describeRoute, formatMs, friendlyError, isLocalUrl } = globalThis.agentFormat;
const reply = (command, element) => ({ command, fusion: { matched_element: element ? { element } : null } });

for (const [command, element, before, after] of [
  [{ action: "type", target_id: "agent-1", value: "cloud" }, { tag: "input", label: "Search reports" },
    "Type “cloud” into Search reports", "Typed “cloud” into Search reports"],
  [{ action: "select", target_id: "agent-2", value: "Hindi" }, { tag: "select", label: "Language" },
    "Choose “Hindi” in Language", "Chose “Hindi” in Language"],
  [{ action: "click", target_id: "agent-3" }, { tag: "a", label: "", text: " Cloud\n review " },
    "Click Cloud review", "Clicked Cloud review"],
  [{ action: "press_key", key: "Enter", target_id: "agent-1" }, { tag: "input", placeholder: "Search" },
    "Press Enter in Search", "Pressed Enter in Search"],
  [{ action: "press_key", key: "Escape" }, null, "Press Escape", "Pressed Escape"],
  [{ action: "scroll", scroll_direction: "bottom" }, null, "Scroll to the bottom", "Scrolled to the bottom"],
  [{ action: "scroll" }, null, "Scroll down", "Scrolled down"]
]) {
  test(`describe ${before}`, () => {
    assert.equal(describe(reply(command, element)), before);
    assert.equal(describe(reply(command, element), true), after);
  });
}

test("a redacted label is never shown as a name", () => {
  const text = describe(reply({ action: "click", target_id: "agent-9" },
    { tag: "input", label: "[REDACTED_INPUT]", text: "[REDACTED_INPUT]" }));
  assert.equal(text, "Click a field with no public label");
});
test("mask counts read naturally", () => {
  assert.equal(describeMasks({ dom_redactions: 1, vision_redactions: 2 }), "Masked 1 page region and 2 people.");
  assert.match(describeMasks({}), /Nothing matched/);
});
test("the route separates page rules from the model", () => {
  assert.equal(describeRoute({ fusion: { notes: ["fast_dom_path"] }, timings_ms: { vlm_ms: 0 } }), "Page rules");
  assert.equal(describeRoute({ fusion: { notes: [] }, timings_ms: { vlm_ms: 14500 } }), "Local model");
});
test("durations", () => {
  assert.equal(formatMs(612.4), "612 ms");
  assert.equal(formatMs(0.3), "under 1 ms");
  assert.equal(formatMs(14530), "14.5 s");
  assert.equal(formatMs(undefined), "–");
});
for (const [raw, expected] of [
  ["Step 1 failed: Failed to fetch", /can't reach the local planner at http:\/\/127.0.0.1:9/],
  ["Backend error: Ollama VLM request failed (model=x)", /needs the local Ollama model/],
  ["Backend error: Ollama output failed VLMAnalysis schema validation.", /answer I can't use/],
  ["Person detector failed to load. Screenshot blocked.", /Nothing was sent/],
  ["The page is pinch-zoomed. Screenshot blocked.", /Pinch back/],
  ["Page moved during capture. Screenshot blocked.", /page moved/],
  ["Page or target changed since planning.", /didn't act/],
  ["Cannot access a chrome:// URL", /normal website/],
  ["Could not establish connection. Receiving end does not exist.", /Refresh it/],
  ["surprise", /Something went wrong/]
]) {
  test(`explain ${raw}`, () => assert.match(friendlyError(raw, "http://127.0.0.1:9"), expected));
}
test("only loopback planner addresses are contacted", () => {
  for (const url of ["http://127.0.0.1:8000", "http://localhost:3000", "http://[::1]:8000"]) assert.ok(isLocalUrl(url));
  for (const url of ["https://example.org", "http://localhost.example.org", "file:///tmp", "nope"]) assert.ok(!isLocalUrl(url));
});
