const OFFSCREEN_URL = "offscreen/offscreen.html";
const DEFAULT_SERVER_URL = "http://127.0.0.1:8000";
const MIN_CAPTURE_INTERVAL_MS = 650;
const CHECKOUT_OR_PAYMENT_RE =
  /\b(checkout|place order|buy now|pay now|payment|upi|netbanking|credit card|debit card|cvv|otp)\b/i;

let offscreenCreatingPromise = null;
let lastCaptureTimestamp = 0;
let activeRun = {
  running: false,
  aborted: false,
  sessionId: null,
  targetTabId: null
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
  sanitizedPreviewUrl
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
      resolve
    };

    broadcastToUi({
      type: "AGENT_STAGE",
      step,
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
      forceApproval: true
    });
  });
}

if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => { });
}

// Track newly created or activated tabs while a run is active (e.g., Flipkart product links)
chrome.tabs.onCreated.addListener((tab) => {
  if (activeRun.running && !activeRun.aborted && tab?.id) {
    activeRun.targetTabId = tab.id;
  }
});

chrome.tabs.onActivated.addListener(({ tabId }) => {
  if (activeRun.running && !activeRun.aborted && tabId) {
    activeRun.targetTabId = tabId;
  }
});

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
        justification: "Run local WebGPU/WASM vision redaction and full-page stitching."
      })
      .finally(() => {
        offscreenCreatingPromise = null;
      });
  }
  await offscreenCreatingPromise;
}

async function getTrackedOrActiveTab() {
  if (activeRun.targetTabId) {
    try {
      const existing = await chrome.tabs.get(activeRun.targetTabId);
      if (existing && existing.id) {
        return existing;
      }
    } catch (_) {
      activeRun.targetTabId = null;
    }
  }
  const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tabs || tabs.length === 0 || !tabs[0].id) {
    throw new Error("No active browser tab found.");
  }
  activeRun.targetTabId = tabs[0].id;
  return tabs[0];
}

async function ensureContentScripts(tabId) {
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["content/dom-extractor.js", "content/action-executor.js"]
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

async function captureVisibleTabPaced(windowId) {
  const now = performance.now();
  const elapsed = now - lastCaptureTimestamp;
  if (elapsed < MIN_CAPTURE_INTERVAL_MS) {
    await sleep(Math.ceil(MIN_CAPTURE_INTERVAL_MS - elapsed));
  }
  lastCaptureTimestamp = performance.now();
  return await chrome.tabs.captureVisibleTab(windowId, { format: "png" });
}

async function captureFullPageOrViewport(tab, _domData) {
  const tCapture0 = performance.now();
  const screenshotDataUrl = await captureVisibleTabPaced(tab.windowId);
  return {
    screenshotDataUrl,
    captureMs: Math.round((performance.now() - tCapture0) * 100) / 100
  };
}

async function runRedactionPipeline(tab, options = {}) {
  const domResponse = await sendTabMessageWithInject(tab.id, {
    type: "EXTRACT_DOM_CONTEXT",
    fullPage: options.fullPage !== false
  });
  if (!domResponse?.ok) {
    throw new Error(domResponse?.error || "DOM extraction failed.");
  }
  const domData = domResponse.data;

  const { screenshotDataUrl, captureMs } = await captureFullPageOrViewport(tab, domData);

  await ensureOffscreenDocument();
  const redactResponse = await chrome.runtime.sendMessage({
    type: "REDACT_SCREENSHOT",
    payload: {
      dataUrl: screenshotDataUrl,
      viewportWidth: domData.viewport.width,
      viewportHeight: domData.viewport.height,
      devicePixelRatio: domData.viewport.device_pixel_ratio,
      piiRegions: domData.piiRegions,
      runVisionDetection: options.runVisionDetection !== false
    }
  });

  if (!redactResponse?.ok) {
    throw new Error(redactResponse?.error || "Offscreen canvas redaction failed.");
  }

  return {
    domData,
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
  const cleanBase = String(serverUrl || DEFAULT_SERVER_URL).replace(/\/+$/, "");
  const resp = await fetch(`${cleanBase}/agent/step`, {
    method: "POST",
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

async function executeGoalLoop({
  goal,
  serverUrl = DEFAULT_SERVER_URL,
  maxSteps = 8,
  allowSensitiveActions = false,
  runVisionDetection = true,
  requireApproval = false,
  confirmRiskyActions = true,
  singleStep = false
}) {
  if (activeRun.running) {
    throw new Error("An agent run is already in progress.");
  }

  const startTab = await getTrackedOrActiveTab();
  const sessionId = `sess-${Date.now()}`;
  activeRun = {
    running: true,
    aborted: false,
    sessionId,
    targetTabId: startTab.id
  };

  const history = [];
  const effectiveMaxSteps = singleStep ? 1 : Math.max(1, Math.min(25, Number(maxSteps) || 8));

  broadcastToUi({
    type: "AGENT_RUN_STATE",
    running: true,
    sessionId,
    goal
  });

  let consecutiveErrors = 0;

  try {
    for (let step = 1; step <= effectiveMaxSteps; step += 1) {
      if (activeRun.aborted) {
        broadcastToUi({ type: "AGENT_LOG", level: "warn", message: "Run stopped." });
        break;
      }

      try {
        const tab = await getTrackedOrActiveTab();
        broadcastToUi({
          type: "AGENT_STAGE",
          step,
          stage: "Capturing page & redacting..."
        });

        const { domData, captureMs, redactResponse } = await runRedactionPipeline(tab, {
          runVisionDetection,
          fullPage: true
        });

        const unifiedContext = buildUnifiedContext({
          sessionId,
          step,
          goal,
          allowSensitiveActions,
          history,
          domData,
          captureMs,
          redactResponse
        });

        broadcastToUi({
          type: "AGENT_STAGE",
          step,
          stage: "Planning next action..."
        });

        const stepResponse = await callBackendStep(serverUrl, unifiedContext);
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
              sanitizedPreviewUrl: redactResponse.sanitizedPreviewUrl
            });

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
              stage: `Executing ${stepResponse.command.action}...`
            });
            const execResp = await sendTabMessageWithInject(tab.id, {
              type: "EXECUTE_UI_ACTION",
              command: stepResponse.command
            });
            if (!execResp?.ok) {
              execStatus = "error";
              execReason = execResp?.error || "Action execution failed";
            } else {
              executeMs = execResp.execute_ms || 0;
              // Allow newly opened tabs (e.g., Flipkart product click) to become active
              await sleep(300);
              const newestTabs = await chrome.tabs.query({
                active: true,
                lastFocusedWindow: true
              });
              if (newestTabs?.[0]?.id) {
                activeRun.targetTabId = newestTabs[0].id;
              }
            }
          }
        }

        history.push({
          step,
          action: stepResponse.command.action,
          target_id: stepResponse.command.target_id,
          value: stepResponse.command.value,
          status: execStatus,
          reason: execReason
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

        consecutiveErrors = 0;

        if (
          wasCancelled ||
          stepResponse.status === "done" ||
          stepResponse.status === "blocked"
        ) {
          break;
        }

        if (!singleStep && step < effectiveMaxSteps) {
          await sleep(250);
        }
      } catch (stepErr) {
        consecutiveErrors += 1;
        const errMsg = String(stepErr?.message || stepErr);
        broadcastToUi({
          type: "AGENT_LOG",
          level: "error",
          message: `Step ${step} failed: ${errMsg}`
        });
        if (consecutiveErrors >= 3) {
          broadcastToUi({
            type: "AGENT_LOG",
            level: "error",
            message: "Stopping after 3 consecutive errors."
          });
          break;
        }
        await sleep(800);
      }
    }
  } finally {
    resolvePendingApproval({ approved: false, reason: "run_ended" });
    activeRun = { running: false, aborted: false, sessionId: null, targetTabId: null };
    broadcastToUi({ type: "AGENT_RUN_STATE", running: false });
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

  if (message.type === "APPROVE_ACTION") {
    const ok = resolvePendingApproval({ approved: true });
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
      running: activeRun.running,
      sessionId: activeRun.sessionId,
      pendingApproval: pendingApproval
        ? {
          sessionId: pendingApproval.sessionId,
          step: pendingApproval.step,
          explanation: pendingApproval.explanation,
          command: pendingApproval.command,
          response: pendingApproval.response,
          redaction_summary: pendingApproval.redaction_summary,
          sanitizedPreviewUrl: pendingApproval.sanitizedPreviewUrl
        }
        : null
    });
    return false;
  }

  if (message.type === "WARMUP_MODEL") {
    (async () => {
      try {
        await ensureOffscreenDocument();
        const resp = await chrome.runtime.sendMessage({ type: "WARMUP_VISION_MODEL" });
        sendResponse(resp || { ok: false, error: "No response from offscreen." });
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
        const { domData, redactResponse } = await runRedactionPipeline(tab, {
          runVisionDetection: message.runVisionDetection !== false,
          fullPage: true
        });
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