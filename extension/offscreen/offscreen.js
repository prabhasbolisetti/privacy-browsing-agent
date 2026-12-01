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
let activeBackend = "dom-only";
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

    activeBackend = "dom-only";
    notifyProgress({
      modelId,
      device: "dom-only",
      status: "fallback",
      progress: 100,
      error: lastLoadError
    });
    return { detector: null, backend: "dom-only", modelId: activeModelId, error: lastLoadError };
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

function blurRegionOnCanvas(ctx, sourceCanvas, rx, ry, rw, rh) {
  if (rw < 2 || rh < 2) return;
  const cropCanvas = document.createElement("canvas");
  const cWidth = Math.max(1, Math.round(rw));
  const cHeight = Math.max(1, Math.round(rh));
  cropCanvas.width = cWidth;
  cropCanvas.height = cHeight;
  const cropCtx = cropCanvas.getContext("2d");

  try {
    if (cropCtx && "filter" in cropCtx) {
      cropCtx.filter = "blur(14px)";
      cropCtx.drawImage(sourceCanvas, rx, ry, rw, rh, 0, 0, cWidth, cHeight);
      ctx.save();
      ctx.beginPath();
      ctx.rect(rx, ry, rw, rh);
      ctx.clip();
      ctx.drawImage(cropCanvas, rx, ry, rw, rh);
      ctx.fillStyle = "rgba(15, 23, 42, 0.35)";
      ctx.fillRect(rx, ry, rw, rh);
      ctx.restore();
    } else {
      // Pixelation fallback
      const pxSize = Math.max(4, Math.floor(Math.min(rw, rh) / 6));
      const smallW = Math.max(1, Math.floor(rw / pxSize));
      const smallH = Math.max(1, Math.floor(rh / pxSize));
      cropCanvas.width = smallW;
      cropCanvas.height = smallH;
      cropCtx.imageSmoothingEnabled = false;
      cropCtx.drawImage(sourceCanvas, rx, ry, rw, rh, 0, 0, smallW, smallH);
      ctx.save();
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(cropCanvas, 0, 0, smallW, smallH, rx, ry, rw, rh);
      ctx.fillStyle = "rgba(15, 23, 42, 0.35)";
      ctx.fillRect(rx, ry, rw, rh);
      ctx.restore();
    }
  } finally {
    cropCanvas.width = 0;
    cropCanvas.height = 0;
  }
}

function maskDomRegionOnCanvas(ctx, rx, ry, rw, rh) {
  if (rw < 2 || rh < 2) return;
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
    piiRegions = [],
    runVisionDetection = true,
    modelId = DEFAULT_MODEL_ID
  } = payload;

  const canvas = document.getElementById("redaction-canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: false });
  let bitmap = null;

  try {
    bitmap = await decodeImageFromDataUrl(dataUrl);

    const safeVw = Math.max(1, Number(viewportWidth) || bitmap.width);
    const safeVh = Math.max(1, Number(viewportHeight) || bitmap.height);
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

    // 1. Run local Transformers.js vision detection BEFORE masking so detections see natural scene,
    //    or mask DOM PII first? Masking DOM PII after or before: masking DOM PII first prevents any
    //    vision false negatives on text, while faces/people remain visible for detection. Let's mask
    //    DOM PII first if small, or run detector on clean canvas and mask both together.
    //    Running detector on clean canvas gives highest recall on people/avatars!
    let visionMs = 0;
    let backendUsed = "dom-only";
    const visionRedactedRegions = [];

    if (runVisionDetection) {
      const detectorInfo = await ensureDetector(modelId);
      backendUsed = detectorInfo.backend;
      if (detectorInfo.detector) {
        const tVision = performance.now();
        const rawImage = RawImage.fromCanvas(canvas);
        const detections = await detectorInfo.detector(rawImage, {
          threshold: 0.45,
          percentage: false
        });
        visionMs = Math.round((performance.now() - tVision) * 100) / 100;

        for (const det of detections || []) {
          const label = String(det?.label || "").toLowerCase();
          if (!SENSITIVE_VISION_LABELS.has(label)) continue;
          const b = det.box || {};
          const xmin = Math.max(0, Number(b.xmin ?? 0));
          const ymin = Math.max(0, Number(b.ymin ?? 0));
          const xmax = Math.min(targetWidth, Number(b.xmax ?? 0));
          const ymax = Math.min(targetHeight, Number(b.ymax ?? 0));
          const bw = xmax - xmin;
          const bh = ymax - ymin;
          if (bw < 8 || bh < 8) continue;

          blurRegionOnCanvas(ctx, canvas, xmin, ymin, bw, bh);

          visionRedactedRegions.push({
            source: "vision",
            reason: label,
            score: Math.round(Number(det.score ?? 0) * 1000) / 1000,
            element_id: null,
            box: {
              x: Math.round((xmin / scaleX) * 10) / 10,
              y: Math.round((ymin / scaleY) * 10) / 10,
              width: Math.round((bw / scaleX) * 10) / 10,
              height: Math.round((bh / scaleY) * 10) / 10
            }
          });
        }
      }
    }

    // 2. Apply tight DOM PII masks on top
    const domRedactedRegions = [];
    for (const region of piiRegions) {
      const b = region?.box;
      if (!b || b.width <= 0 || b.height <= 0) continue;
      const rx = b.x * scaleX;
      const ry = b.y * scaleY;
      const rw = b.width * scaleX;
      const rh = b.height * scaleY;
      maskDomRegionOnCanvas(ctx, rx, ry, rw, rh);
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
        backend: backendUsed,
        model_id: backendUsed === "dom-only" ? null : activeModelId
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
