const $ = id => document.getElementById(id);
const { describe, describeMasks, describeRoute, formatMs, friendlyError, isLocalUrl } = globalThis.agentFormat;

// Must match PANEL_API in service-worker.js.
const PANEL_API = 3;
const DEFAULT_SERVER_URL = "http://127.0.0.1:8000";
// Chrome can stop an idle extension worker after 30 seconds. A pending approval lives in that
// worker, so the panel sends it a message more often than that while a run is active.
const KEEPALIVE_MS = 20000;
const PHASES = [["mask", "Mask"], ["plan", "Plan"], ["act", "Act"]];
const PHASE_TEXT = {
  mask: "Masking private details",
  plan: "Choosing the next step",
  approve: "Waiting for you",
  act: "Acting on the page"
};
const ENDINGS = {
  done: ["ok", "Done."],
  blocked: ["bad", "I stopped before acting."],
  cancelled: ["pause", "Cancelled. I didn't take that step."],
  stopped: ["pause", "Stopped."],
  error: ["bad", "Something went wrong, so I stopped."],
  step_limit: ["pause", "I reached the step limit. Check the page, then send another goal to continue."],
  single: ["pause", "That was one step. Send the goal again to run it in full."]
};
const ICONS = { ok: "check", bad: "alert", pause: "pause" };

const input = $("goal-input");
let running = false;
let outdated = false;
let turn = null;
let keepalive = null;

// Everything from a page or the planner goes through textContent, never innerHTML.
function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter(child => child !== null && child !== undefined));
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  svg.setAttribute("aria-hidden", "true");
  return svg;
}

const badge = kind => el("span", `badge ${kind}`, icon(ICONS[kind]));

function keepInView(change) {
  const scroller = $("scroller");
  const atBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 120;
  change();
  if (atBottom) scroller.scrollTop = scroller.scrollHeight;
}

function addToChat(node) {
  $("welcome").hidden = true;
  $("chat").append(node);
  $("scroller").scrollTop = $("scroller").scrollHeight;
}

function disclosure(label, ...children) {
  const node = el("details", "", el("summary", "", label), ...children);
  node.addEventListener("toggle", () => {
    if (node.open) node.scrollIntoView({ block: "nearest" });
  });
  return node;
}

function shot(url, summary) {
  if (!url) return null;
  const img = el("img");
  img.src = url;
  img.alt = "Masked screenshot of the page";
  return el("figure", "shot", img, el("figcaption", "", describeMasks(summary)));
}

function facts(rows) {
  const list = el("dl", "facts");
  for (const [name, value] of rows) list.append(el("dt", "", name), el("dd", "", value));
  return list;
}

function closing(kind, text, raw) {
  return el("div", "closing", badge(kind),
    el("div", "", el("p", "", text), raw ? disclosure("Technical details", el("div", "raw", raw)) : null));
}

/* Run state */

function setRunning(value) {
  running = value;
  document.body.classList.toggle("running", value);
  $("send-btn").setAttribute("aria-label", value ? "Stop" : "Send");
  for (const id of ["approval-toggle", "preview-btn", "step-btn", "new-btn", "warmup-btn"]) {
    $(id).disabled = value;
  }
  refreshSend();
  clearInterval(keepalive);
  if (value) {
    keepalive = setInterval(() => chrome.runtime.sendMessage({ type: "GET_RUN_STATE" }).catch(() => {}), KEEPALIVE_MS);
    setStatus("busy", "Working");
  } else {
    checkPlanner();
  }
}

function refreshSend() {
  $("send-btn").disabled = !running && (outdated || !input.value.trim());
}

function setStatus(state, text) {
  $("status-btn").dataset.state = state;
  $("status-text").textContent = text;
}

function serverUrl() {
  return $("server-url").value.trim() || DEFAULT_SERVER_URL;
}

async function checkPlanner() {
  const url = serverUrl();
  let state = "offline";
  let note = "Not responding. Start the server, then reopen this panel.";
  if (!isLocalUrl(url)) {
    note = "Use an address on this computer, such as http://127.0.0.1:8000.";
  } else {
    try {
      const response = await fetch(`${new URL(url).origin}/health`, { signal: AbortSignal.timeout(6000) });
      const health = await response.json();
      if (response.ok && health.service === "privacy-browser-agent-server") {
        state = "online";
        note = health.ollama?.model_available
          ? `Connected. ${health.ollama.configured_model} is ready for harder goals.`
          : "Connected for simple goals. Harder ones need Ollama and its vision model.";
      }
    } catch (_) {
      // The offline message already covers a refused or timed out request.
    }
  }
  if (url !== serverUrl()) return;
  $("server-note").textContent = note;
  if (!running) setStatus(state, state === "online" ? "Ready" : "Planner offline");
}

/* Turns */

function startTurn(goal, { single = false } = {}) {
  const steps = el("ol", "steps");
  const node = el("div", "turn", steps);
  turn = { node, steps, single, live: null, ask: null, timer: null, closed: false, confirmed: false };
  if (goal) addToChat(el("div", "goal", goal));
  addToChat(node);
  setPhase("mask");
}

function clearLive() {
  if (!turn) return;
  clearInterval(turn.timer);
  turn.live?.remove();
  turn.live = null;
}

function clearAsk() {
  turn?.ask?.remove();
  if (turn) turn.ask = null;
}

function showTask({ index, total, goal }) {
  if (!turn || turn.closed || total < 2) return;
  turn.task = { index, total };
  turn.ending = null;
  keepInView(() => turn.steps.append(el("li", "task", el("span", "", `${index} of ${total}`), goal)));
}

function setPhase(phase) {
  if (!turn || turn.closed) return;
  if (phase === "approve") return clearLive();
  if (!turn.live) {
    const text = el("div", "live-text");
    const phases = el("div", "phases", ...PHASES.map(([, label]) => el("span", "", label)));
    phases.setAttribute("aria-hidden", "true");
    const mark = el("span", "mark", el("i"), el("i"), el("i"));
    mark.setAttribute("aria-hidden", "true");
    keepInView(() => {
      turn.live = el("div", "live", mark, el("div", "", text, phases));
      turn.node.append(turn.live);
    });
  }
  const current = PHASES.findIndex(([name]) => name === phase);
  turn.live.querySelectorAll(".phases span").forEach((node, index) => {
    node.className = index < current ? "past" : index === current ? "now" : "";
  });
  const text = turn.live.querySelector(".live-text");
  text.textContent = PHASE_TEXT[phase];
  // A local model can take a while. Show that time is passing, without announcing every second.
  clearInterval(turn.timer);
  const clock = el("span");
  clock.setAttribute("aria-hidden", "true");
  text.append(clock);
  const started = Date.now();
  turn.timer = setInterval(() => {
    const seconds = Math.round((Date.now() - started) / 1000);
    if (seconds >= 3) clock.textContent = ` · ${seconds} s`;
  }, 1000);
}

function showApproval({ sessionId, step, command, explanation, response, redaction_summary, sanitizedPreviewUrl, canApproveAll }) {
  if (!turn || turn.closed) startTurn(null);
  clearLive();
  clearAsk();
  const planned = response || { command };
  const action = describe(planned);
  // The page rules often explain a step by restating it. Only show a reason that adds something.
  const plain = text => String(text || "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const reason = plain(explanation) === plain(action) ? "" : explanation;
  const approve = el("button", "primary", "Approve");
  const cancel = el("button", "quiet", "Cancel");
  const all = canApproveAll ? el("button", "quiet all", "Approve all steps in this message") : null;
  for (const button of [approve, cancel, all]) if (button) button.type = "button";

  const answer = (type, extra = {}) => {
    for (const button of [approve, cancel, all]) if (button) button.disabled = true;
    chrome.runtime.sendMessage({ type, sessionId, step, ...extra }, reply => {
      if (chrome.runtime.lastError || !reply?.ok) {
        // The worker no longer holds this approval, so it can never be acted on.
        endTurn("error", "That approval expired, so I didn't act. Send the goal again.",
          reply?.error || chrome.runtime.lastError?.message);
        setRunning(false);
      }
    });
  };
  approve.addEventListener("click", () => answer("APPROVE_ACTION"));
  all?.addEventListener("click", () => answer("APPROVE_ACTION", { all: true }));
  cancel.addEventListener("click", () => answer("CANCEL_ACTION"));

  const card = el("section", "ask",
    el("p", "ask-title", el("span", "", `Step ${step} needs your OK`)),
    el("p", "ask-action", action),
    reason ? el("p", "ask-why", reason) : null,
    sanitizedPreviewUrl
      ? disclosure("See what the planner saw", shot(sanitizedPreviewUrl, redaction_summary)) : null,
    el("div", "ask-buttons", cancel, approve),
    all);
  card.setAttribute("aria-label", `Approve step ${step}`);
  turn.ask = card;
  turn.node.append(card);
  $("scroller").scrollTop = $("scroller").scrollHeight;
}

function showStep(message) {
  if (!turn || turn.closed) startTurn(null);
  const { step, response, cancelled, exec_error, execute_ms, redaction_summary, sanitizedPreviewUrl } = message;
  clearLive();
  clearAsk();

  if (cancelled) return;
  if (response.status === "done") {
    turn.ending = response.command?.summary || response.explanation;
    return;
  }
  if (response.status === "blocked") {
    turn.ending = `I stopped before acting. ${response.policy?.blocked_reason || "The next step wasn't safe."}`;
    return;
  }
  if (exec_error) {
    turn.ending = friendlyError(exec_error, serverUrl());
    turn.raw = exec_error;
    return;
  }

  const t = response.timings_ms || {};
  keepInView(() => turn.steps.append(el("li", "step", badge("ok"), el("div", "",
    el("div", "", describe(response, true)),
    response.command?.action === "navigate" ? null : disclosure("Details",
      shot(sanitizedPreviewUrl, redaction_summary),
      facts([
        ["Step", String(step)],
        ["Chosen by", describeRoute(response)],
        ["Masking", formatMs(t.redact_ms)],
        ["Planning", formatMs(t.server_total_ms)],
        ["Action", formatMs(execute_ms)]
      ]))))));
}

function endTurn(outcome, text, raw) {
  if (!turn || turn.closed) return;
  clearLive();
  clearAsk();
  const [kind, fallback] = ENDINGS[outcome === "step_limit" && turn.single ? "single" : outcome] || ENDINGS.error;
  let message = text || turn.ending || fallback;
  if (turn.task) {
    const { index, total } = turn.task;
    message = outcome === "done"
      ? `All ${total} tasks ran. Check that the page shows what you wanted.`
      : `Stopped at task ${index} of ${total}. ${message}`;
  }
  keepInView(() => turn.node.append(closing(kind, message, raw || turn.raw)));
  turn.closed = true;
}

/* Sending */

function showComposerError(text) {
  $("composer-error").textContent = text || "";
  $("composer-error").hidden = !text;
}

function send({ single = false } = {}) {
  const goal = input.value.trim();
  if (running || outdated) return;
  if (!goal) {
    showComposerError("Type a goal first.");
    input.focus();
    return;
  }
  if (globalThis.agentPrivacy.scrub(goal) !== goal || /\[REDACTED/i.test(goal)) {
    showComposerError("That looks like it contains personal data. Remove it, then send again.");
    input.focus();
    return;
  }
  showComposerError("");
  input.value = "";
  resizeInput();
  startTurn(goal, { single });
  setRunning(true);
  chrome.runtime.sendMessage({
    type: single ? "RUN_SINGLE_STEP" : "START_AGENT",
    payload: {
      goal,
      serverUrl: serverUrl(),
      maxSteps: Number($("max-steps").value) || 8,
      requireApproval: $("approval-toggle").getAttribute("aria-pressed") === "true",
      allowSensitiveActions: $("sensitive-toggle").checked
    }
  }).catch(error => {
    endTurn("error", null, String(error?.message || error));
    setRunning(false);
  });
}

function previewMasking() {
  if (running || outdated) return;
  addToChat(el("div", "goal", "Show me what gets masked here"));
  startTurn(null);
  const current = turn;
  setRunning(true);
  chrome.runtime.sendMessage({ type: "PREVIEW_REDACTION" }, reply => {
    const error = chrome.runtime.lastError?.message || (!reply?.ok && (reply?.error || "No response"));
    turn = current;
    if (error) {
      endTurn("error", friendlyError(error, serverUrl()), error);
    } else {
      clearLive();
      keepInView(() => current.node.append(
        el("p", "", "This is the version a planner would see."),
        shot(reply.sanitizedPreviewUrl, reply.redactionSummary)));
      current.closed = true;
      $("scroller").scrollTop = $("scroller").scrollHeight;
    }
    setRunning(false);
  });
}

function resizeInput() {
  input.style.height = "auto";
  input.style.height = `${Math.min(150, input.scrollHeight)}px`;
  refreshSend();
}

$("composer").addEventListener("submit", event => {
  event.preventDefault();
  if (running) {
    clearAsk();
    chrome.runtime.sendMessage({ type: "STOP_AGENT" }).catch(() => {});
  } else {
    send();
  }
});

input.addEventListener("input", () => {
  showComposerError("");
  resizeInput();
});
input.addEventListener("keydown", event => {
  // isComposing keeps Enter usable for choosing a word in Hindi, Telugu and other input methods.
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  send();
});

$("welcome").addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.action === "preview") return previewMasking();
  input.value = button.dataset.goal;
  resizeInput();
  input.focus();
});

$("approval-toggle").addEventListener("click", () => {
  const ask = $("approval-toggle").getAttribute("aria-pressed") !== "true";
  $("approval-toggle").setAttribute("aria-pressed", String(ask));
  $("approval-toggle").textContent = ask ? "Ask first" : "Acts without asking";
  $("approval-toggle").title = ask ? "Ask before every action" : "Only asks about payment-related steps";
});

$("new-btn").addEventListener("click", () => {
  if (running) return;
  turn = null;
  $("chat").replaceChildren();
  $("welcome").hidden = false;
  input.focus();
});

/* Options menu */

function toggleMenu(open, returnFocus = false) {
  $("plus-menu").hidden = !open;
  $("plus-btn").setAttribute("aria-expanded", String(open));
  if (open) $("plus-menu").querySelector("button:not(:disabled, [aria-disabled])").focus();
  else if (returnFocus) $("plus-btn").focus();
}

$("plus-btn").addEventListener("click", () => toggleMenu($("plus-menu").hidden));
document.addEventListener("pointerdown", event => {
  if (!event.target.closest("#plus-menu, #plus-btn")) toggleMenu(false);
});
$("plus-menu").addEventListener("keydown", event => {
  if (event.key === "Escape" || event.key === "Tab") return toggleMenu(false, event.key === "Escape");
  const items = [...$("plus-menu").querySelectorAll("button:not(:disabled)")];
  const move = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (!move) return;
  event.preventDefault();
  items[(items.indexOf(document.activeElement) + move + items.length) % items.length].focus();
});
$("preview-btn").addEventListener("click", () => {
  toggleMenu(false);
  previewMasking();
});
$("step-btn").addEventListener("click", () => {
  toggleMenu(false);
  send({ single: true });
});

$("reload-btn").addEventListener("click", () => chrome.runtime.reload());

/* Settings */

function openSettings() {
  $("settings").showModal();
  checkPlanner();
}
$("settings-btn").addEventListener("click", openSettings);
$("status-btn").addEventListener("click", openSettings);
$("sensitive-chip").addEventListener("click", openSettings);
$("settings").addEventListener("click", event => {
  if (event.target === $("settings")) $("settings").close();
});

$("sensitive-toggle").addEventListener("change", () => {
  $("sensitive-chip").hidden = !$("sensitive-toggle").checked;
});

// Only convenience settings are remembered. Safety switches return to their safe defaults.
for (const id of ["server-url", "max-steps"]) {
  const saved = localStorage.getItem(id);
  if (saved) $(id).value = saved;
  $(id).addEventListener("change", () => {
    if (id === "max-steps") {
      $(id).value = Math.max(1, Math.min(25, Math.round(Number($(id).value)) || 8));
    }
    localStorage.setItem(id, $(id).value.trim());
    if (id === "server-url") checkPlanner();
  });
}

function setModelProgress(percent) {
  $("model-track").hidden = percent === null || percent >= 100;
  if (percent !== null) $("model-progress").style.transform = `scaleX(${Math.max(0, percent) / 100})`;
}

$("warmup-btn").addEventListener("click", () => {
  $("warmup-btn").disabled = true;
  $("model-status").textContent = "Loading";
  chrome.runtime.sendMessage({ type: "WARMUP_MODEL" }, reply => {
    $("warmup-btn").disabled = running;
    setModelProgress(null);
    $("model-status").textContent = !chrome.runtime.lastError && reply?.ok
      ? `Ready on ${reply.backend === "webgpu" ? "WebGPU" : "WASM"}`
      : "Didn't load. Screenshots stay blocked until it does.";
  });
});

/* Messages from the extension worker */

chrome.runtime.onMessage.addListener(message => {
  switch (message?.type) {
    case "OFFSCREEN_MODEL_PROGRESS":
      if (message.status === "ready") {
        $("model-status").textContent = `Ready on ${message.device === "webgpu" ? "WebGPU" : "WASM"}`;
        setModelProgress(null);
      } else if (message.status === "failed") {
        $("model-status").textContent = "Didn't load. Screenshots stay blocked until it does.";
        setModelProgress(null);
      } else {
        $("model-status").textContent = "Loading";
        if (typeof message.progress === "number") setModelProgress(message.progress);
      }
      break;
    case "AGENT_RUN_STATE":
      if (message.running) {
        // A run can also start from another window's panel.
        if (!turn || turn.closed) startTurn(message.goal);
        turn.confirmed = true;
        setRunning(true);
      } else {
        endTurn(message.outcome || "stopped");
        setRunning(false);
      }
      break;
    case "AGENT_TASK":
      showTask(message);
      break;
    case "AGENT_STAGE":
      if (message.phase) setPhase(message.phase);
      break;
    case "AGENT_APPROVAL_REQUIRED":
      showApproval(message);
      break;
    case "AGENT_STEP_RESULT":
      showStep(message);
      break;
    case "AGENT_LOG":
      if (message.level !== "error" || !turn) break;
      turn.ending = friendlyError(message.message, serverUrl());
      turn.raw = message.message;
      // The run never started, so no final run state will follow.
      if (!turn.confirmed) {
        endTurn("error");
        setRunning(false);
      }
      break;
  }
});

/* Pick up a run that was already in progress when the panel opened. */
chrome.runtime.sendMessage({ type: "GET_RUN_STATE" }, state => {
  if (state && state.api !== PANEL_API) {
    outdated = true;
    $("reload-notice").hidden = false;
    refreshSend();
    return;
  }
  if (chrome.runtime.lastError || !state?.running || turn) return;
  startTurn(state.goal);
  turn.confirmed = true;
  setRunning(true);
  if (state.pendingApproval) showApproval(state.pendingApproval);
});
checkPlanner();
