import "../content/privacy.js";
import "./tasks.js";

const OFFSCREEN_URL = "offscreen/offscreen.html";
const DEFAULT_SERVER_URL = "http://127.0.0.1:8000";
const MIN_CAPTURE_INTERVAL_MS = 650;
const PAGE_LOAD_WAIT_MS = 8000;
// Raise this here and in sidepanel.js when their messages change. Chrome reads panel files from
// disk but keeps the old worker until the extension reloads, so the two can disagree.
const PANEL_API = 3;
const CHECKOUT_OR_PAYMENT_RE =
  /\b(checkout|place order|buy now|pay now|payment|upi|netbanking|credit card|debit card|cvv|otp)\b/i;

let offscreenCreatingPromise = null;
let lastCaptureTimestamp = 0;
let activeRun = {
  running: false,
  aborted: false,
  sessionId: null,
  targetTabId: null,
  goal: null
};
let pendingApproval = null;

function resolvePendingApproval(result) {
  if (!pendingApproval) return false;
  const current = pendingApproval;
  pendingApproval = null;
  current.resolve(result);
  return true;
}

function waitForUserApproval({
  sessionId,
  step,
  stepResponse,
  redactionSummary,
  sanitizedPreviewUrl,
  canApproveAll
}) {
  if (pendingApproval) {
    resolvePendingApproval({ approved: false, reason: "superseded" });
  }

  return new Promise((resolve) => {
    pendingApproval = {
      sessionId,
      step,
      explanation: stepResponse.explanation || stepResponse.command?.reasoning || "",
      command: stepResponse.command,
      response: stepResponse,
      redaction_summary: redactionSummary,
      sanitizedPreviewUrl,
      canApproveAll,
      resolve
    };

    broadcastToUi({
      type: "AGENT_STAGE",
      step,
      phase: "approve",
      stage: "Waiting for confirmation..."
    });

    broadcastToUi({
      type: "AGENT_APPROVAL_REQUIRED",
      sessionId,
      step,
      explanation: pendingApproval.explanation,
      command: stepResponse.command,
      response: stepResponse,
      redaction_summary: redactionSummary,
      sanitizedPreviewUrl,
      canApproveAll,
      forceApproval: true
    });
  });
}

if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => { });
}

function broadcastToUi(message) {
  chrome.runtime.sendMessage(message).catch(() => { });
}

async function ensureOffscreenDocument() {
  if (!chrome.offscreen) {
    throw new Error("chrome.offscreen API is not available in this browser.");
  }

  if (typeof chrome.runtime.getContexts === "function") {
    const existing = await chrome.runtime.getContexts({
      contextTypes: ["OFFSCREEN_DOCUMENT"],
      documentUrls: [chrome.runtime.getURL(OFFSCREEN_URL)]
    });
    if (existing.length > 0) return;
  } else if (typeof chrome.offscreen.hasDocument === "function") {
    const hasDoc = await chrome.offscreen.hasDocument();
    if (hasDoc) return;
  }

  if (!offscreenCreatingPromise) {
    offscreenCreatingPromise = chrome.offscreen
      .createDocument({
        url: OFFSCREEN_URL,
        reasons: ["DOM_SCRAPING"],
        justification: "Run local WebGPU/WASM person detection and mask the visible tab."
      })
      .finally(() => {
        offscreenCreatingPromise = null;
      });
  }
  await offscreenCreatingPromise;
}

async function getTrackedOrActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab?.id) throw new Error("No active browser tab found.");
  if (activeRun.running && (activeRun.aborted || activeRun.targetTabId !== tab.id)) {
    throw new Error("Run stopped or active tab changed.");
  }
  return tab;
}

async function checkTab(tab) {
  const current = await getTrackedOrActiveTab();
  if (current.id !== tab.id || current.windowId !== tab.windowId) {
    throw new Error("The active tab changed. Screenshot blocked.");
  }
}

async function warmupDetector() {
  await ensureOffscreenDocument();
  // The offscreen page may exist before its module has attached a message listener.
  for (let attempt = 0; attempt < 10; attempt++) {
    const response = await chrome.runtime.sendMessage({ type: "WARMUP_OFFSCREEN_MODEL" });
    if (response?.ok && ["wasm", "webgpu"].includes(response.backend)) return response;
    if (response) throw new Error(response.error || "Person detector unavailable. Screenshot blocked.");
    await sleep(100);
  }
  throw new Error("No response from person detector. Screenshot blocked.");
}

async function ensureContentScripts(tabId) {
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["content/privacy.js", "content/dom-extractor.js", "content/action-executor.js"]
  });
}

async function sendTabMessageWithInject(tabId, payload) {
  try {
    return await chrome.tabs.sendMessage(tabId, payload);
  } catch (_) {
    await ensureContentScripts(tabId);
    return await chrome.tabs.sendMessage(tabId, payload);
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForPageLoad(tab) {
  for (let waited = 0; waited < PAGE_LOAD_WAIT_MS; waited += 200) {
    const current = await getTrackedOrActiveTab();
    if (current.id !== tab.id || current.status !== "loading") return;
    await sleep(200);
  }
}

// Navigation replaces the page while it is being read. Looking again is safe because nothing
// has been planned or clicked yet. Actions themselves are never retried.
async function runRedactionPipeline(tab) {
  await warmupDetector();
  for (let attempt = 1; ; attempt += 1) {
    await waitForPageLoad(tab);
    try {
      return await observePage(tab);
    } catch (err) {
      const navigated = /receiving end does not exist|message (port|channel) .*closed|frame .*removed|document changed/i
        .test(String(err?.message || err));
      if (!navigated || attempt === 3) throw err;
      await sleep(500);
    }
  }
}

async function observePage(tab) {
  const elapsed = performance.now() - lastCaptureTimestamp;
  if (elapsed < MIN_CAPTURE_INTERVAL_MS) await sleep(Math.ceil(MIN_CAPTURE_INTERVAL_MS - elapsed));

  await checkTab(tab);
  const request = { type: "EXTRACT_DOM_CONTEXT", fullPage: false };
  const domResponse = await sendTabMessageWithInject(tab.id, request);
  if (!domResponse?.ok) throw new Error(domResponse?.error || "DOM extraction failed.");
  const domData = domResponse.data;
  // Pinch zoom moves the captured pixels without moving DOM coordinates, so masks would miss.
  if (Math.abs((domData.viewport.scale ?? 1) - 1) > 0.01) {
    throw new Error("The page is pinch-zoomed. Screenshot blocked.");
  }
  await checkTab(tab);
  lastCaptureTimestamp = performance.now();
  const screenshotDataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
  const captureMs = Math.round((performance.now() - lastCaptureTimestamp) * 100) / 100;
  await checkTab(tab);
  const after = await chrome.tabs.sendMessage(tab.id, request);
  const geometry = data => JSON.stringify([data.documentId, data.viewport, data.page.scroll_x, data.page.scroll_y, data.piiRegions]);
  if (after?.ok && after.data.documentId !== domData.documentId) {
    throw new Error("The document changed during capture. Screenshot blocked.");
  }
  if (!after?.ok || geometry(domData) !== geometry(after.data)) {
    throw new Error("Page moved during capture. Screenshot blocked. Retry on a stable page.");
  }

  const redactResponse = await chrome.runtime.sendMessage({
    type: "REDACT_SCREENSHOT",
    payload: {
      dataUrl: screenshotDataUrl,
      viewportWidth: domData.viewport.width,
      viewportHeight: domData.viewport.height,
      devicePixelRatio: domData.viewport.device_pixel_ratio,
      piiRegions: domData.piiRegions
    }
  });

  if (!redactResponse?.ok || !redactResponse.imageBase64 ||
      !["wasm", "webgpu"].includes(redactResponse.redactionSummary?.backend)) {
    throw new Error(redactResponse?.error || "Offscreen canvas redaction failed.");
  }

  return {
    domData: after.data,
    captureMs,
    redactResponse
  };
}

function buildUnifiedContext({
  sessionId,
  step,
  goal,
  allowSensitiveActions,
  history,
  domData,
  captureMs,
  redactResponse
}) {
  return {
    session_id: sessionId,
    step,
    goal,
    allow_sensitive_actions: Boolean(allowSensitiveActions),
    page: domData.page,
    history,
    elements: domData.elements,
    vision: {
      image_base64: redactResponse.imageBase64,
      mime_type: redactResponse.mimeType,
      viewport_width: domData.viewport.width,
      viewport_height: domData.viewport.height,
      image_width: redactResponse.imageWidth,
      image_height: redactResponse.imageHeight,
      device_pixel_ratio: domData.viewport.device_pixel_ratio,
      redacted_regions: redactResponse.redactedRegions,
      redaction_summary: redactResponse.redactionSummary
    },
    client_timings_ms: {
      dom_ms: domData.dom_ms,
      capture_ms: captureMs,
      redact_ms: redactResponse.timings.redact_ms
    }
  };
}

function formatErrorDetail(errJson, fallbackText, statusCode) {
  const raw = errJson && typeof errJson === "object" ? errJson.detail : undefined;
  if (typeof raw === "string" && raw.trim()) {
    return raw.trim();
  }
  if (Array.isArray(raw) && raw.length > 0) {
    const formatted = raw
      .slice(0, 5)
      .map((item) => {
        if (!item || typeof item !== "object") return String(item);
        const loc = Array.isArray(item.loc) ? item.loc.join(".") : "";
        const msg = item.msg || JSON.stringify(item);
        return loc ? `${loc}: ${msg}` : String(msg);
      })
      .join(" | ");
    return `HTTP ${statusCode} — ${formatted}`;
  }
  if (raw !== undefined && raw !== null) {
    return `HTTP ${statusCode} — ${JSON.stringify(raw)}`;
  }
  if (errJson && typeof errJson === "object") {
    return `HTTP ${statusCode} — ${JSON.stringify(errJson)}`;
  }
  if (fallbackText && fallbackText.trim()) {
    return `HTTP ${statusCode} — ${fallbackText.trim().slice(0, 300)}`;
  }
  return `HTTP ${statusCode}`;
}

async function callBackendStep(serverUrl, unifiedContext) {
  const base = new URL(serverUrl || DEFAULT_SERVER_URL);
  if (!["http:", "https:"].includes(base.protocol) ||
      !["127.0.0.1", "localhost", "[::1]"].includes(base.hostname)) {
    throw new Error("Use a local backend on localhost or 127.0.0.1.");
  }
  const cleanBase = base.origin;
  const resp = await fetch(`${cleanBase}/agent/step`, {
    method: "POST",
    redirect: "error",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(unifiedContext)
  });

  if (!resp.ok) {
    const rawText = await resp.text().catch(() => "");
    let parsedJson = null;
    try {
      parsedJson = rawText ? JSON.parse(rawText) : null;
    } catch (_) {
      parsedJson = null;
    }
    throw new Error(`Backend error: ${formatErrorDetail(parsedJson, rawText, resp.status)}`);
  }
  return resp.json();
}

function needsConfirmation(stepResponse, confirmRiskyActions) {
  if (!confirmRiskyActions) return false;
  if (stepResponse?.status === "blocked") return true;
  const cmd = stepResponse?.command || {};
  const text = `${stepResponse?.explanation || ""} ${cmd.reasoning || ""} ${cmd.value || ""}`;
  return CHECKOUT_OR_PAYMENT_RE.test(text);
}

// Opens an address the user typed. No page content is involved, so there is nothing to mask or plan.
async function runNavigation({ url, step, sessionId, requireApproval }) {
  const tab = await getTrackedOrActiveTab();
  const response = {
    session_id: sessionId, step, status: "execute", explanation: "",
    command: { action: "navigate", target_id: null, value: url }, timings_ms: {}
  };
  let approval = { approved: true };
  if (requireApproval || needsConfirmation(response, true)) {
    approval = await waitForUserApproval({ sessionId, step, stepResponse: response, canApproveAll: requireApproval });
  }
  const approved = approval.approved && !activeRun.aborted;
  if (approved) {
    await checkTab(tab);
    broadcastToUi({ type: "AGENT_STAGE", step, phase: "act", stage: "Opening the page..." });
    await chrome.tabs.update(tab.id, { url });
    await sleep(300);
    await waitForPageLoad(tab);
  }
  broadcastToUi({ type: "AGENT_STEP_RESULT", step, response, cancelled: !approved });
  return { outcome: approved ? "done" : activeRun.aborted ? "stopped" : "cancelled", approveAll: approval.all };
}

async function executeGoalLoop({
  goal,
  serverUrl = DEFAULT_SERVER_URL,
  maxSteps = 8,
  allowSensitiveActions = false,
  requireApproval = false,
  confirmRiskyActions = true,
  singleStep = false
}) {
  if (activeRun.running) {
    throw new Error("An agent run is already in progress.");
  }

  if (!goal?.trim() || globalThis.agentPrivacy.scrub(goal) !== goal || /\[REDACTED/i.test(goal)) {
    throw new Error("Enter a goal without personal information or redaction markers.");
  }
  const tasks = globalThis.agentTasks.splitTasks(goal);
  const startTab = await getTrackedOrActiveTab();
  const sessionId = `sess-${Date.now()}`;
  activeRun = {
    running: true,
    aborted: false,
    sessionId,
    targetTabId: startTab.id,
    goal
  };

  // Tells the panel why the run ended. Falling out of the loop means the steps ran out.
  let outcome = "step_limit";
  const effectiveMaxSteps = singleStep ? 1 : Math.max(1, Math.min(25, Number(maxSteps) || 8));

  broadcastToUi({
    type: "AGENT_RUN_STATE",
    running: true,
    sessionId,
    goal
  });

  let step = 0;
  try {
    for (const [index, task] of tasks.entries()) {
      broadcastToUi({ type: "AGENT_TASK", index: index + 1, total: tasks.length, goal: task });
      // Each task is planned on its own, so earlier tasks cannot be mistaken for progress on it.
      const history = [];
      outcome = "step_limit";

      const url = globalThis.agentTasks.navigationUrl(task);
      if (url) {
        step += 1;
        try {
          const result = await runNavigation({ url, step, sessionId, requireApproval });
          outcome = result.outcome;
          if (result.approveAll) requireApproval = false;
        } catch (err) {
          outcome = activeRun.aborted ? "stopped" : "error";
          if (!activeRun.aborted) {
            broadcastToUi({ type: "AGENT_LOG", level: "error", message: `Step ${step} failed: ${err?.message || err}` });
          }
        }
        if (outcome !== "done" || singleStep) break;
        continue;
      }

      for (let taskStep = 1; taskStep <= effectiveMaxSteps; taskStep += 1) {
        step += 1;
        if (activeRun.aborted) {
          outcome = "stopped";
          break;
        }

        try {
          const tab = await getTrackedOrActiveTab();
          broadcastToUi({
            type: "AGENT_STAGE",
            step,
            phase: "mask",
            stage: "Capturing page & redacting..."
          });

          const { domData, captureMs, redactResponse } = await runRedactionPipeline(tab);
          await checkTab(tab);

          const unifiedContext = buildUnifiedContext({
            sessionId,
            step,
            goal: task,
            allowSensitiveActions,
            history,
            domData,
            captureMs,
            redactResponse
          });

          broadcastToUi({
            type: "AGENT_STAGE",
            step,
            phase: "plan",
            stage: "Planning next action..."
          });

          const stepResponse = await callBackendStep(serverUrl, unifiedContext);
          await checkTab(tab);
          let executeMs = 0;
          let execStatus = stepResponse.status;
          let execReason = stepResponse.policy?.blocked_reason || null;
          let wasCancelled = false;

          if (stepResponse.status === "execute") {
            if (requireApproval || needsConfirmation(stepResponse, confirmRiskyActions)) {
              const approval = await waitForUserApproval({
                sessionId,
                step,
                stepResponse,
                redactionSummary: redactResponse.redactionSummary,
                sanitizedPreviewUrl: redactResponse.sanitizedPreviewUrl,
                canApproveAll: requireApproval
              });
              if (approval.approved && approval.all) requireApproval = false;

              if (!approval.approved || activeRun.aborted) {
                execStatus = "cancelled";
                execReason = approval.reason || "cancelled_by_user";
                wasCancelled = true;
              }
            }

            if (!wasCancelled) {
              broadcastToUi({
                type: "AGENT_STAGE",
                step,
                phase: "act",
                stage: `Executing ${stepResponse.command.action}...`
              });
              await checkTab(tab);
              // Never resend a click on a disconnected message port after navigation.
              const execResp = await chrome.tabs.sendMessage(tab.id, {
                type: "EXECUTE_UI_ACTION",
                snapshot: domData.snapshot,
                command: stepResponse.command
              });
              if (!execResp?.ok) {
                execStatus = "error";
                execReason = execResp?.error || "Action execution failed";
              } else {
                execStatus = "executed";
                executeMs = execResp.execute_ms || 0;
                await sleep(300);
                const [current] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
                if (current?.openerTabId === tab.id && current.windowId === tab.windowId &&
                    stepResponse.command.action === "click") {
                  activeRun.targetTabId = current.id;
                }
              }
            }
          }

          history.push({
            step,
            action: stepResponse.command.action,
            target_id: stepResponse.command.target_id,
            value: globalThis.agentPrivacy.scrub(stepResponse.command.value) || null,
            status: execStatus,
            reason: globalThis.agentPrivacy.scrub(execReason) || null
          });

          broadcastToUi({
            type: "AGENT_STEP_RESULT",
            step,
            response: stepResponse,
            execute_ms: executeMs,
            cancelled: wasCancelled,
            cancel_reason: wasCancelled ? execReason : null,
            exec_error: execStatus === "error" ? execReason : null,
            redaction_summary: redactResponse.redactionSummary,
            sanitizedPreviewUrl: redactResponse.sanitizedPreviewUrl
          });

          if (
            wasCancelled || execStatus === "error" ||
            stepResponse.status === "done" ||
            stepResponse.status === "blocked"
          ) {
            outcome = wasCancelled ? (activeRun.aborted ? "stopped" : "cancelled")
              : execStatus === "error" ? "error" : stepResponse.status;
            break;
          }

          if (!singleStep && taskStep < effectiveMaxSteps) {
            await sleep(250);
          }
        } catch (stepErr) {
          if (activeRun.aborted) {
            outcome = "stopped";
            break;
          }
          outcome = "error";
          const errMsg = String(stepErr?.message || stepErr);
          broadcastToUi({
            type: "AGENT_LOG",
            level: "error",
            message: `Step ${step} failed: ${errMsg}`
          });
          break;
        }
      }
      // Later tasks assume this one worked, so never carry on past a problem.
      if (outcome !== "done" || singleStep) break;
    }
  } finally {
    resolvePendingApproval({ approved: false, reason: "run_ended" });
    if (activeRun.aborted && outcome === "step_limit") outcome = "stopped";
    activeRun = { running: false, aborted: false, sessionId: null, targetTabId: null, goal: null };
    broadcastToUi({ type: "AGENT_RUN_STATE", running: false, outcome });
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || !message.type) return false;

  if (message.type === "START_AGENT") {
    executeGoalLoop({ ...(message.payload || {}), singleStep: false }).catch((err) => {
      broadcastToUi({ type: "AGENT_LOG", level: "error", message: String(err?.message || err) });
    });
    sendResponse({ ok: true });
    return false;
  }

  if (message.type === "RUN_SINGLE_STEP") {
    executeGoalLoop({ ...(message.payload || {}), singleStep: true }).catch((err) => {
      broadcastToUi({ type: "AGENT_LOG", level: "error", message: String(err?.message || err) });
    });
    sendResponse({ ok: true });
    return false;
  }

  if (message.type === "STOP_AGENT") {
    activeRun.aborted = true;
    resolvePendingApproval({ approved: false, reason: "stopped_by_user" });
    sendResponse({ ok: true });
    return false;
  }

  if (["APPROVE_ACTION", "CANCEL_ACTION"].includes(message.type) &&
      (pendingApproval?.sessionId !== message.sessionId || pendingApproval?.step !== message.step)) {
    sendResponse({ ok: false, error: "Approval expired." });
    return false;
  }

  if (message.type === "APPROVE_ACTION") {
    const ok = resolvePendingApproval({ approved: true, all: Boolean(message.all) });
    sendResponse({ ok });
    return false;
  }

  if (message.type === "CANCEL_ACTION") {
    const ok = resolvePendingApproval({ approved: false, reason: "cancelled_by_user" });
    sendResponse({ ok });
    return false;
  }

  if (message.type === "GET_RUN_STATE") {
    sendResponse({
      ok: true,
      api: PANEL_API,
      running: activeRun.running,
      sessionId: activeRun.sessionId,
      goal: activeRun.goal,
      pendingApproval: pendingApproval
        ? {
          sessionId: pendingApproval.sessionId,
          step: pendingApproval.step,
          explanation: pendingApproval.explanation,
          command: pendingApproval.command,
          response: pendingApproval.response,
          redaction_summary: pendingApproval.redaction_summary,
          sanitizedPreviewUrl: pendingApproval.sanitizedPreviewUrl,
          canApproveAll: pendingApproval.canApproveAll
        }
        : null
    });
    return false;
  }

  if (message.type === "WARMUP_MODEL") {
    (async () => {
      try {
        sendResponse(await warmupDetector());
      } catch (err) {
        sendResponse({ ok: false, error: String(err?.message || err) });
      }
    })();
    return true;
  }

  if (message.type === "PREVIEW_REDACTION") {
    (async () => {
      try {
        const tab = await getTrackedOrActiveTab();
        const { domData, redactResponse } = await runRedactionPipeline(tab);
        sendResponse({
          ok: true,
          dom_ms: domData.dom_ms,
          redact_ms: redactResponse.timings.redact_ms,
          elementCount: domData.elements.length,
          sensitiveCount: domData.elements.filter((e) => e.sensitive).length,
          redactionSummary: redactResponse.redactionSummary,
          sanitizedPreviewUrl: redactResponse.sanitizedPreviewUrl
        });
      } catch (err) {
        sendResponse({ ok: false, error: String(err?.message || err) });
      }
    })();
    return true;
  }

  return false;
});