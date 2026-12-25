// Turns planner responses and raw errors into the sentences shown in the chat.
// Kept free of DOM and chrome.* calls so it can be unit tested in Node.
(() => {
  const KINDS = { a: "link", button: "button", input: "field", textarea: "field", select: "dropdown" };

  function targetName(response) {
    const el = response?.fusion?.matched_element?.element;
    if (!el) return "the selected control";
    const name = [el.label, el.text, el.placeholder]
      .map(text => String(text || "").replace(/\s+/g, " ").trim())
      .find(text => text && !/\[REDACTED/i.test(text));
    if (!name) return `a ${KINDS[el.tag] || "control"} with no public label`;
    return name.length > 60 ? `${name.slice(0, 59)}…` : name;
  }

  /** One sentence for a command: "Click Tutorial" before it runs, "Clicked Tutorial" after. */
  function describe(response, past = false) {
    const cmd = response?.command || {};
    const target = targetName(response);
    switch (cmd.action) {
      case "type":
        return `${past ? "Typed" : "Type"} “${cmd.value ?? ""}” into ${target}`;
      case "select":
        return `${past ? "Chose" : "Choose"} “${cmd.value ?? ""}” in ${target}`;
      case "click":
        return `${past ? "Clicked" : "Click"} ${target}`;
      case "press_key":
        return `${past ? "Pressed" : "Press"} ${cmd.key || "a key"}${cmd.target_id ? ` in ${target}` : ""}`;
      case "navigate":
        return `${past ? "Opened" : "Open"} ${String(cmd.value || "").replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "")}`;
      case "scroll": {
        const direction = cmd.scroll_direction || "down";
        return `${past ? "Scrolled" : "Scroll"} ${
          ["top", "bottom"].includes(direction) ? `to the ${direction}` : direction}`;
      }
      default:
        return past ? "Checked the page" : "Check the page";
    }
  }

  function plural(count, one, many) {
    return `${count} ${count === 1 ? one : many}`;
  }

  function describeMasks(summary) {
    const text = Number(summary?.dom_redactions) || 0;
    const people = Number(summary?.vision_redactions) || 0;
    if (!text && !people) return "Nothing matched the masking rules on this view.";
    return `Masked ${plural(text, "page region", "page regions")} and ${plural(people, "person", "people")}.`;
  }

  /** The planner reports 0 ms of model time when the page rules chose the action. */
  function describeRoute(response) {
    return response?.fusion?.notes?.includes("fast_dom_path") || !response?.timings_ms?.vlm_ms
      ? "Page rules" : "Local model";
  }

  function formatMs(value) {
    if (!Number.isFinite(value)) return "–";
    if (value > 0 && value < 1) return "under 1 ms";
    return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${Math.round(value)} ms`;
  }

  const ERRORS = [
    [/at most \d+ tasks/i, () => "That's too many tasks. Send up to 10 in one message."],
    [/failed to fetch|networkerror|load failed/i,
      url => `I can't reach the local planner at ${url}. Start the server, then try again.`],
    [/schema validation|empty response body/i,
      () => "The local model gave an answer I can't use. Try again, or ask for one simple action."],
    [/ollama/i,
      () => "This goal needs the local Ollama model, and the request to it failed. Start Ollama, or ask for a simple action such as “Click Tutorial”."],
    [/use a local backend/i,
      () => "The planner address must be on this computer. Change it in Settings."],
    [/detector|person detect|WARMUP/i,
      () => "The person detector didn't work, so I blocked the screenshot. Nothing was sent to the planner."],
    [/pinch-zoomed|screenshot size/i,
      () => "The page is zoomed in a way that would misplace the masks, so I blocked the screenshot. Pinch back to normal size, then try again."],
    [/page moved during capture/i,
      () => "The page moved while I was masking it, so I blocked the screenshot. Let it settle, then try again."],
    [/changed since planning|no longer present/i,
      () => "The page changed after I planned that step, so I didn't act. Send the goal again."],
    [/active tab changed|run stopped/i,
      () => "The active tab changed, so I stopped. Stay on the tab you want me to use."],
    [/cannot access|cannot be scripted|no active browser tab/i,
      () => "I can't work on this tab. Open a normal website, then try again."]
  ];

  ERRORS.push([/receiving end does not exist|document changed|message (port|channel)/i,
    () => "I lost contact with this page. Refresh it, then send the goal again."]);

  function friendlyError(raw, serverUrl) {
    const text = String(raw || "Unknown error");
    const match = ERRORS.find(([pattern]) => pattern.test(text));
    return match ? match[1](serverUrl) : "Something went wrong, so I stopped.";
  }

  function isLocalUrl(value) {
    try {
      const url = new URL(value);
      return ["http:", "https:"].includes(url.protocol) &&
        ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
    } catch (_) {
      return false;
    }
  }

  globalThis.agentFormat = {
    describe, describeMasks, describeRoute, formatMs, friendlyError, isLocalUrl, targetName
  };
})();
