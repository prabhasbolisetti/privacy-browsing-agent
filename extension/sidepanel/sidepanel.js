const goalInput = document.getElementById("goal-input");
const serverUrlInput = document.getElementById("server-url");
const maxStepsInput = document.getElementById("max-steps");
const approvalToggle = document.getElementById("approval-toggle");
const visionToggle = document.getElementById("vision-toggle");
const sensitiveToggle = document.getElementById("sensitive-toggle");

const sendBtn = document.getElementById("send-btn");
const runBtn = document.getElementById("run-btn");
const stepBtn = document.getElementById("step-btn");
const stopBtn = document.getElementById("stop-btn");
const previewBtn = document.getElementById("preview-btn");
const warmupBtn = document.getElementById("warmup-btn");
const clearLogBtn = document.getElementById("clear-log-btn");

const approvalCard = document.getElementById("approval-card");
const approvalStepBadge = document.getElementById("approval-step-badge");
const approvalExplanationEl = document.getElementById("approval-explanation");
const approvalActionDetailEl = document.getElementById("approval-action-detail");
const approvalActionsRow = document.getElementById("approval-actions");
const approveBtn = document.getElementById("approve-btn");
const cancelBtn = document.getElementById("cancel-btn");

const backendBadge = document.getElementById("backend-badge");
const modelStatusEl = document.getElementById("model-status");
const redactionCountEl = document.getElementById("redaction-count");
const clientLatencyEl = document.getElementById("client-latency");
const serverLatencyEl = document.getElementById("server-latency");
const modelProgressEl = document.getElementById("model-progress");
const stageTextEl = document.getElementById("stage-text");
const previewImgEl = document.getElementById("preview-img");
const logListEl = document.getElementById("log-list");

let activePendingMeta = null;

function appendLog(text, level = "info") {
  const item = document.createElement("div");
  item.className = `log-item ${level}`;
  item.textContent = text;
  logListEl.prepend(item);
}

function setRunningUi(isRunning) {
  if (sendBtn) sendBtn.disabled = isRunning;
  runBtn.disabled = isRunning;
  stepBtn.disabled = isRunning;
  stopBtn.disabled = !isRunning;
  backendBadge.textContent = isRunning ? "Running" : "Ready";
}

function formatCommandSummary(cmd) {
  if (!cmd) return "";
  const parts = [`action: ${cmd.action}`];
  if (cmd.target_id) parts.push(`target: ${cmd.target_id}`);
  if (cmd.value !== null && cmd.value !== undefined && cmd.value !== "") {
    parts.push(`value: "${cmd.value}"`);
  }
  if (cmd.scroll_direction) {
    parts.push(`direction: ${cmd.scroll_direction} (${cmd.scroll_amount || 500}px)`);
  }
  if (cmd.key) parts.push(`key: ${cmd.key}`);
  return parts.join(" | ");
}

function showExplanationBox({ sessionId, step, explanation, command, awaitApproval }) {
  approvalCard.style.display = "block";
  approvalStepBadge.textContent = awaitApproval ? `Step ${step} • Pending` : `Step ${step}`;
  approvalExplanationEl.textContent =
    explanation || command?.reasoning || "Ready to proceed with the planned action.";
  approvalActionDetailEl.textContent = formatCommandSummary(command);

  if (awaitApproval) {
    activePendingMeta = { sessionId, step };
    approvalActionsRow.style.display = "flex";
    approveBtn.disabled = false;
    cancelBtn.disabled = false;
    backendBadge.textContent = "Approval";
  } else {
    activePendingMeta = null;
    approvalActionsRow.style.display = "none";
  }
}

function clearPendingApprovalButtons() {
  activePendingMeta = null;
  approvalActionsRow.style.display = "none";
  approveBtn.disabled = true;
  cancelBtn.disabled = true;
}

function applyPreExecutionMetrics(response, redactionSummary, sanitizedPreviewUrl) {
  const sum = redactionSummary || { dom_redactions: 0, vision_redactions: 0, backend: "dom-only" };
  backendBadge.textContent = String(sum.backend || "dom-only").toUpperCase();
  redactionCountEl.textContent = `${sum.dom_redactions} / ${sum.vision_redactions}`;

  const t = response?.timings_ms || {};
  clientLatencyEl.textContent = `${t.dom_ms ?? "-"}ms + ${t.redact_ms ?? "-"}ms`;
  serverLatencyEl.textContent = `${t.vlm_ms ?? "-"}ms VLM / pending`;

  if (sanitizedPreviewUrl) {
    previewImgEl.src = sanitizedPreviewUrl;
    previewImgEl.style.display = "block";
  }
}

function collectPayload() {
  const goal = goalInput.value.trim();
  if (!goal) {
    appendLog("Please enter a goal before running the agent.", "warn");
    return null;
  }
  return {
    goal,
    serverUrl: serverUrlInput.value.trim() || "http://127.0.0.1:8000",
    maxSteps: Number(maxStepsInput.value) || 8,
    requireApproval: approvalToggle.checked,
    runVisionDetection: visionToggle.checked,
    allowSensitiveActions: sensitiveToggle.checked
  };
}

function triggerGoalRun() {
  const payload = collectPayload();
  if (!payload) return;
  approvalCard.style.display = "none";
  clearPendingApprovalButtons();
  appendLog(`Starting goal: "${payload.goal}"`);
  chrome.runtime.sendMessage({ type: "START_AGENT", payload });
}

if (sendBtn) {
  sendBtn.addEventListener("click", triggerGoalRun);
}

runBtn.addEventListener("click", triggerGoalRun);

goalInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    triggerGoalRun();
  }
});

stepBtn.addEventListener("click", () => {
  const payload = collectPayload();
  if (!payload) return;
  approvalCard.style.display = "none";
  clearPendingApprovalButtons();
  appendLog(`Running single step for: "${payload.goal}"`);
  chrome.runtime.sendMessage({ type: "RUN_SINGLE_STEP", payload });
});

stopBtn.addEventListener("click", () => {
  clearPendingApprovalButtons();
  chrome.runtime.sendMessage({ type: "STOP_AGENT" });
  stageTextEl.textContent = "Stopping...";
});

approveBtn.addEventListener("click", () => {
  if (!activePendingMeta) return;
  const { sessionId, step } = activePendingMeta;
  approveBtn.disabled = true;
  cancelBtn.disabled = true;
  stageTextEl.textContent = `Step ${step}: Approved — executing action...`;
  chrome.runtime.sendMessage({ type: "APPROVE_ACTION", sessionId, step }, (resp) => {
    if (!resp?.ok) {
      appendLog(resp?.error || "Failed to approve action.", "error");
    }
  });
});

cancelBtn.addEventListener("click", () => {
  if (!activePendingMeta) return;
  const { sessionId, step } = activePendingMeta;
  approveBtn.disabled = true;
  cancelBtn.disabled = true;
  stageTextEl.textContent = `Step ${step}: Cancelling action...`;
  chrome.runtime.sendMessage({ type: "CANCEL_ACTION", sessionId, step }, (resp) => {
    if (!resp?.ok) {
      appendLog(resp?.error || "Failed to cancel action.", "error");
    }
  });
});

warmupBtn.addEventListener("click", () => {
  warmupBtn.disabled = true;
  stageTextEl.textContent = "Loading local vision model into Cache Storage...";
  chrome.runtime.sendMessage({ type: "WARMUP_MODEL" }, (resp) => {
    warmupBtn.disabled = false;
    if (!resp?.ok) {
      appendLog(`Warmup error: ${resp?.error || "Unknown error"}`, "error");
      stageTextEl.textContent = "Warmup failed.";
      return;
    }
    backendBadge.textContent = resp.backend.toUpperCase();
    modelStatusEl.textContent = `${resp.backend} (${resp.modelId})`;
    modelProgressEl.style.width = "100%";
    stageTextEl.textContent = `Model ready on ${resp.backend}.`;
    appendLog(`Vision model ready on ${resp.backend}.`);
  });
});

previewBtn.addEventListener("click", () => {
  previewBtn.disabled = true;
  stageTextEl.textContent = "Capturing & testing local redaction...";
  chrome.runtime.sendMessage(
    { type: "PREVIEW_REDACTION", runVisionDetection: visionToggle.checked },
    (resp) => {
      previewBtn.disabled = false;
      if (!resp?.ok) {
        appendLog(`Redaction preview failed: ${resp?.error || "Unknown error"}`, "error");
        stageTextEl.textContent = "Redaction preview failed.";
        return;
      }
      const sum = resp.redactionSummary;
      backendBadge.textContent = sum.backend.toUpperCase();
      modelStatusEl.textContent = sum.model_id ? `${sum.backend} (${sum.model_id})` : sum.backend;
      redactionCountEl.textContent = `${sum.dom_redactions} / ${sum.vision_redactions}`;
      clientLatencyEl.textContent = `${resp.dom_ms}ms + ${resp.redact_ms}ms`;
      stageTextEl.textContent = `Preview ready (${resp.elementCount} DOM elements, ${resp.sensitiveCount} sensitive).`;
      if (resp.sanitizedPreviewUrl) {
        previewImgEl.src = resp.sanitizedPreviewUrl;
        previewImgEl.style.display = "block";
      }
      appendLog(
        `Local redaction test: ${sum.dom_redactions} DOM + ${sum.vision_redactions} vision regions masked in ${resp.redact_ms}ms.`
      );
    }
  );
});

clearLogBtn.addEventListener("click", () => {
  logListEl.innerHTML = "";
});

chrome.runtime.onMessage.addListener((message) => {
  if (message?.type === "OFFSCREEN_MODEL_PROGRESS") {
    const pct = typeof message.progress === "number" ? message.progress : null;
    if (pct !== null) {
      modelProgressEl.style.width = `${Math.max(0, Math.min(100, pct))}%`;
    }
    const dev = message.device ? message.device.toUpperCase() : "LOCAL";
    backendBadge.textContent = dev;
    modelStatusEl.textContent = `${message.device || "local"} (${message.status || "loading"})`;
    if (message.file) {
      stageTextEl.textContent = `Caching ${message.file} (${pct ?? "?"}%)`;
    }
  } else if (message?.type === "AGENT_RUN_STATE") {
    setRunningUi(Boolean(message.running));
    if (!message.running) {
      clearPendingApprovalButtons();
      stageTextEl.textContent = "Idle.";
    }
  } else if (message?.type === "AGENT_STAGE") {
    stageTextEl.textContent = `Step ${message.step}: ${message.stage}`;
  } else if (message?.type === "AGENT_LOG") {
    appendLog(message.message, message.level || "info");
  } else if (message?.type === "AGENT_APPROVAL_REQUIRED") {
    const {
      sessionId,
      step,
      explanation,
      command,
      response,
      redaction_summary,
      sanitizedPreviewUrl
    } = message;
    applyPreExecutionMetrics(response, redaction_summary, sanitizedPreviewUrl);
    showExplanationBox({
      sessionId,
      step,
      explanation,
      command,
      awaitApproval: true
    });
    stageTextEl.textContent = `Step ${step}: Review explanation and click Approve & Execute.`;
  } else if (message?.type === "AGENT_STEP_RESULT") {
    const {
      step,
      response,
      execute_ms,
      cancelled,
      exec_error,
      redaction_summary,
      sanitizedPreviewUrl
    } = message;
    clearPendingApprovalButtons();

    const sum = redaction_summary || { dom_redactions: 0, vision_redactions: 0, backend: "dom-only" };
    backendBadge.textContent = String(sum.backend || "dom-only").toUpperCase();
    redactionCountEl.textContent = `${sum.dom_redactions} / ${sum.vision_redactions}`;

    const t = response.timings_ms || {};
    clientLatencyEl.textContent = `${t.dom_ms ?? "-"}ms + ${t.redact_ms ?? "-"}ms`;
    serverLatencyEl.textContent = cancelled
      ? `${t.vlm_ms ?? "-"}ms VLM / cancelled`
      : `${t.vlm_ms ?? "-"}ms VLM / ${execute_ms ?? 0}ms exec`;

    if (sanitizedPreviewUrl) {
      previewImgEl.src = sanitizedPreviewUrl;
      previewImgEl.style.display = "block";
    }

    const cmd = response.command || {};
    showExplanationBox({
      sessionId: response.session_id,
      step,
      explanation: response.explanation,
      command: cmd,
      awaitApproval: false
    });

    if (cancelled) {
      appendLog(`Step ${step} CANCELLED before execution: ${formatCommandSummary(cmd)}`, "warn");
    } else if (exec_error) {
      appendLog(`Step ${step} execution error: ${exec_error}`, "error");
    } else if (response.status === "blocked") {
      appendLog(
        `Step ${step} BLOCKED by policy: ${response.policy?.blocked_reason || "Sensitive target"}`,
        "warn"
      );
    } else if (response.status === "done") {
      appendLog(`Step ${step} DONE: ${cmd.summary || response.explanation || cmd.reasoning || "Goal complete."}`);
    } else {
      appendLog(
        `Step ${step} EXECUTED -> ${formatCommandSummary(cmd)} | ${response.explanation || cmd.reasoning || ""}`
      );
    }
  }
});

chrome.runtime.sendMessage({ type: "GET_RUN_STATE" }, (resp) => {
  if (resp?.ok) {
    setRunningUi(Boolean(resp.running));
    if (resp.pendingApproval) {
      const p = resp.pendingApproval;
      applyPreExecutionMetrics(p.response, p.redaction_summary, p.sanitizedPreviewUrl);
      showExplanationBox({
        sessionId: p.sessionId,
        step: p.step,
        explanation: p.explanation,
        command: p.command,
        awaitApproval: true
      });
      stageTextEl.textContent = `Step ${p.step}: Review explanation and click Approve & Execute.`;
    }
  }
});