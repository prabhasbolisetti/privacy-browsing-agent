import { RawImage, env, pipeline } from "@huggingface/transformers";

const DEFAULT_MODEL_ID = "Xenova/yolos-tiny";
const SENSITIVE_VISION_LABELS = new Set(["person"]);
const MAX_CANVAS_WIDTH = 1280;

env.allowRemoteModels = true;
env.allowLocalModels = false;
env.useBrowserCache = true;
env.useWasmCache = true;
if (env.backends?.onnx?.wasm) {
  env.backends.onnx.wasm.wasmPaths = chrome.runtime.getURL("dist/ort/");
}

let detectorInstance = null;
let detectorLoadingPromise = null;
let activeBackend = null;
let activeModelId = DEFAULT_MODEL_ID;
let lastLoadError = null;

function notifyProgress(payload) {
  try {
    chrome.runtime.sendMessage({ type: "OFFSCREEN_MODEL_PROGRESS", ...payload }).catch(() => {});
  } catch (_) {
    // Ignore when no listeners are active
  }
}

async function hasWebGpuSupport() {
  if (typeof navigator === "undefined" || !navigator.gpu) return false;
  try {
    const adapter = await navigator.gpu.requestAdapter();
    return Boolean(adapter);
  } catch (_) {
    return false;
  }
}

async function tryLoadPipeline(modelId, device, dtype) {
  const options = {
    device,
    progress_callback: (info) => {
      notifyProgress({
        modelId,
        device,
        dtype: dtype || "auto",
        status: info?.status || "loading",
        file: info?.file || "",
        progress: typeof info?.progress === "number" ? Math.round(info.progress * 10) / 10 : null,
        loaded: info?.loaded ?? null,
        total: info?.total ?? null
      });
    }
  };
  if (dtype) {
    options.dtype = dtype;
  }
  return pipeline("object-detection", modelId, options);
}

async function ensureDetector(modelId = DEFAULT_MODEL_ID) {
  if (detectorInstance && activeModelId === modelId) {
    return { detector: detectorInstance, backend: activeBackend, modelId: activeModelId };
  }
  if (detectorLoadingPromise && activeModelId === modelId) {
    return detectorLoadingPromise;
  }

  activeModelId = modelId;
  lastLoadError = null;

  detectorLoadingPromise = (async () => {
    const webgpuAvailable = await hasWebGpuSupport();
    const candidates = webgpuAvailable
      ? [
          { device: "webgpu", dtype: "q4" },
          { device: "webgpu", dtype: "q8" },
          { device: "webgpu", dtype: undefined },
          { device: "wasm", dtype: "q8" },
          { device: "wasm", dtype: undefined }
        ]
      : [
          { device: "wasm", dtype: "q4" },
          { device: "wasm", dtype: "q8" },
          { device: "wasm", dtype: undefined }
        ];

    for (const candidate of candidates) {
      try {
        notifyProgress({
          modelId,
          device: candidate.device,
          dtype: candidate.dtype || "auto",
          status: "init",
          progress: 0
        });
        const instance = await tryLoadPipeline(modelId, candidate.device, candidate.dtype);
        if (typeof instance !== "function") throw new Error("Invalid person detector.");
        detectorInstance = instance;
        activeBackend = candidate.device;
        notifyProgress({
          modelId,
          device: activeBackend,
          dtype: candidate.dtype || "auto",
          status: "ready",
          progress: 100
        });
        return { detector: detectorInstance, backend: activeBackend, modelId: activeModelId };
      } catch (err) {
        lastLoadError = String(err?.message || err);
        console.warn(
          `[offscreen] Failed loading ${modelId} (${candidate.device}/${candidate.dtype || "auto"}):`,
          lastLoadError
        );
      }
    }

    notifyProgress({ modelId, status: "failed", progress: 0, error: lastLoadError });
    throw new Error("Person detector failed to load. Screenshot blocked. " + lastLoadError);
  })();

  try {
    return await detectorLoadingPromise;
  } finally {
    detectorLoadingPromise = null;
  }
}

async function decodeImageFromDataUrl(dataUrl) {
  const response = await fetch(dataUrl);
  const blob = await response.blob();
  const bitmap = await createImageBitmap(blob);
  return bitmap;
}

function maskRegionOnCanvas(ctx, rx, ry, rw, rh) {
  if (![rx, ry, rw, rh].every(Number.isFinite) || rw <= 0 || rh <= 0) {
    throw new Error("Invalid redaction box. Screenshot blocked.");
  }
  const pad = 1;
  const x = Math.max(0, rx - pad);
  const y = Math.max(0, ry - pad);
  const w = rw + pad * 2;
  const h = rh + pad * 2;

  ctx.save();
  ctx.fillStyle = "#0b0f19";
  ctx.fillRect(x, y, w, h);
  ctx.strokeStyle = "#334155";
  ctx.lineWidth = 1;
  ctx.strokeRect(x, y, w, h);
  if (h >= 16 && w >= 68) {
    ctx.fillStyle = "#94a3b8";
    ctx.font = "bold 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textBaseline = "middle";
    ctx.fillText("[REDACTED]", x + 6, y + h / 2, Math.max(10, w - 12));
  }
  ctx.restore();
}

async function redactScreenshot(payload) {
  const tStart = performance.now();
  const {
    dataUrl,
    viewportWidth,
    viewportHeight,
    devicePixelRatio,
    piiRegions = [],
    runVisionDetection = true,
    modelId = DEFAULT_MODEL_ID
  } = payload;

  if (!runVisionDetection) throw new Error("Person detection is required. Screenshot blocked.");
  const { detector, backend } = await ensureDetector(modelId);
  // A preview and a planning request must never share an unmasked canvas.
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: false });
  let bitmap = null;

  try {
    bitmap = await decodeImageFromDataUrl(dataUrl);

    // Masks use page coordinates. If the capture has another size, they would land beside
    // the private text, so refuse it instead of stretching it to fit.
    const matches = (pixels, cssPixels) =>
      Math.abs(pixels - cssPixels * devicePixelRatio) <= Math.max(2, devicePixelRatio);
    if (!matches(bitmap.width, viewportWidth) || !matches(bitmap.height, viewportHeight)) {
      throw new Error("Screenshot size does not match the page. Screenshot blocked.");
    }
    const safeVw = viewportWidth;
    const safeVh = viewportHeight;
    const targetWidth = Math.min(MAX_CANVAS_WIDTH, Math.round(safeVw));
    const scale = targetWidth / safeVw;
    const targetHeight = Math.max(1, Math.round(safeVh * scale));

    canvas.width = targetWidth;
    canvas.height = targetHeight;
    ctx.drawImage(bitmap, 0, 0, targetWidth, targetHeight);
    bitmap.close();
    bitmap = null;

    const scaleX = targetWidth / safeVw;
    const scaleY = targetHeight / safeVh;

    const tVision = performance.now();
    const detections = await detector(RawImage.fromCanvas(canvas), {
      threshold: 0.45,
      percentage: false
    });
    const visionMs = Math.round((performance.now() - tVision) * 100) / 100;
    if (!Array.isArray(detections)) {
      throw new Error("Invalid person detector output. Screenshot blocked.");
    }
    const visionRedactedRegions = [];
    for (const det of detections) {
      if (!det?.label || !Number.isFinite(det.score) || det.score < 0 || det.score > 1) {
        throw new Error("Invalid detection. Screenshot blocked.");
      }
      const label = det.label.toLowerCase();
      if (!SENSITIVE_VISION_LABELS.has(label)) continue;
      const { xmin, ymin, xmax, ymax } = det.box || {};
      if (![xmin, ymin, xmax, ymax].every(Number.isFinite)) {
        throw new Error("Missing person coordinates. Screenshot blocked.");
      }
      const x = Math.max(0, xmin);
      const y = Math.max(0, ymin);
      const w = Math.min(targetWidth, xmax) - x;
      const h = Math.min(targetHeight, ymax) - y;
      maskRegionOnCanvas(ctx, x, y, w, h);
      visionRedactedRegions.push({
        source: "vision", reason: label, score: det.score, element_id: null,
        box: { x: x / scaleX, y: y / scaleY, width: w / scaleX, height: h / scaleY }
      });
    }

    // 2. Apply tight DOM PII masks on top
    const domRedactedRegions = [];
    for (const region of piiRegions) {
      const b = region?.box;

      const rx = b.x * scaleX;
      const ry = b.y * scaleY;
      const rw = b.width * scaleX;
      const rh = b.height * scaleY;
      maskRegionOnCanvas(ctx, rx, ry, rw, rh);
      domRedactedRegions.push({
        source: region.source || "dom",
        reason: region.reason || "pii",
        score: region.score ?? 1.0,
        element_id: region.element_id ?? null,
        box: b
      });
    }

    const sanitizedDataUrl = canvas.toDataURL("image/webp", 0.78);
    const commaIdx = sanitizedDataUrl.indexOf(",");
    const imageBase64 = commaIdx >= 0 ? sanitizedDataUrl.slice(commaIdx + 1) : sanitizedDataUrl;
    const mimeType = sanitizedDataUrl.startsWith("data:image/webp")
      ? "image/webp"
      : "image/png";

    const allRegions = [...domRedactedRegions, ...visionRedactedRegions];
    const totalRedactMs = Math.round((performance.now() - tStart) * 100) / 100;

    return {
      ok: true,
      imageBase64,
      sanitizedPreviewUrl: sanitizedDataUrl,
      mimeType,
      imageWidth: targetWidth,
      imageHeight: targetHeight,
      redactedRegions: allRegions,
      redactionSummary: {
        dom_redactions: domRedactedRegions.length,
        vision_redactions: visionRedactedRegions.length,
        total_redactions: allRegions.length,
        backend,
        model_id: modelId
      },
      timings: {
        vision_ms: visionMs,
        redact_ms: totalRedactMs
      }
    };
  } finally {
    if (bitmap) {
      try {
        bitmap.close();
      } catch (_) {
        // ignore
      }
    }
    canvas.width = 0;
    canvas.height = 0;
  }
}

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "WARMUP_OFFSCREEN_MODEL") {
    ensureDetector(message.modelId || DEFAULT_MODEL_ID)
      .then((res) =>
        sendResponse({
          ok: true,
          backend: res.backend,
          modelId: res.modelId,
          error: res.error || null
        })
      )
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  if (message?.type === "REDACT_SCREENSHOT") {
    redactScreenshot(message.payload)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: String(err?.message || err) }));
    return true;
  }

  return false;
});
