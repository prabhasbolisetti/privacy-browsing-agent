// Exercise the production message handlers with deterministic detector and canvas doubles.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../offscreen/offscreen.js", import.meta.url), "utf8");
function offscreen(pipeline, size = { width: 500, height: 200 }) {
  const masks = [];
  let listener, encoded = false;
  const ctx = {
    save() {}, restore() {}, strokeRect() {}, fillText() {}, drawImage() {},
    fillRect(...args) { masks.push(args); }
  };
  const canvas = {
    getContext: () => ctx,
    toDataURL() { encoded = true; return "data:image/webp;base64,YQ=="; }
  };
  vm.runInNewContext(source.replace(/^import .*;$/m, ""), {
    pipeline, RawImage: { fromCanvas: () => ({}) }, env: {},
    performance, console: { warn() {} },
    chrome: { runtime: { onMessage: { addListener(fn) { listener = fn; } }, sendMessage: async () => {} } },
    document: { createElement: () => canvas },
    fetch: async () => ({ blob: async () => ({}) }),
    createImageBitmap: async () => ({ ...size, close() {} })
  });
  return {
    send: (type = "REDACT_SCREENSHOT", payload = {}) => new Promise(resolve =>
      listener({ type, payload: { viewportWidth: 500, viewportHeight: 200, devicePixelRatio: 1, ...payload } }, {}, resolve)),
    encoded: () => encoded, masks, canvas
  };
}

const fail = async () => { throw new Error("detector unavailable"); };
for (const [name, pipeline, payload] of [
  ["all loader attempts fail", fail],
  ["inference throws", async () => fail],
  ["result missing", async () => async () => null],
  ["malformed detection", async () => async () => [{}]],
  ["invalid person box", async () => async () => [{ label: "person", score: 0.93, box: {} }]],
  ["invalid DOM mask", async () => async () => [], { piiRegions: [{ box: { width: -1 } }] }],
  ["disabled vision", async () => async () => [], { runVisionDetection: false }]
]) {
  test(name + " blocks screenshot", async () => {
    const worker = offscreen(pipeline);
    const response = await worker.send("REDACT_SCREENSHOT", payload);
    assert.equal(response.ok, false);
    assert.equal(worker.encoded(), false);
    assert.equal(response.imageBase64, undefined);
    assert.equal(response.sanitizedPreviewUrl, undefined);
    assert.ok(!worker.canvas.width);
  });
}
test("warmup reports failure instead of claiming a DOM-only success", async () => {
  assert.equal((await offscreen(fail).send("WARMUP_OFFSCREEN_MODEL")).ok, false);
});
test("zero detections after successful inference is valid", async () => {
  const worker = offscreen(async () => async () => []);
  const result = await worker.send();
  assert.equal(result.ok, true);
  assert.equal(result.redactionSummary.backend, "wasm");
  assert.equal(result.redactionSummary.vision_redactions, 0);
  assert.equal(worker.canvas.width, 0);
});
test("opaque masks cover small people and DOM text in scaled screenshots", async () => {
  const worker = offscreen(async () => async () => [
    { label: "person", score: 0.85, box: { xmin: 100, ymin: 40, xmax: 105, ymax: 45 } }
  ], { width: 2560, height: 1400 });
  const result = await worker.send("REDACT_SCREENSHOT", {
    viewportWidth: 2560, viewportHeight: 1400,
    piiRegions: [{ reason: "pii_mobile", box: { x: 10, y: 30, width: 100, height: 10 } }]
  });
  assert.equal(result.redactionSummary.total_redactions, 2);
  assert.deepEqual(worker.masks, [[99, 39, 7, 7], [4, 14, 52, 7]]);
  assert.equal(result.redactedRegions[1].box.x, 200);
});
for (const [name, size, ratio, ok] of [
  ["a shorter capture is blocked", { width: 500, height: 180 }, 1, false],
  ["a cropped capture is blocked", { width: 400, height: 200 }, 1, false],
  ["a missing pixel ratio is blocked", { width: 500, height: 200 }, undefined, false],
  ["a matching high-density capture is allowed", { width: 1000, height: 400 }, 2, true],
  ["fractional zoom rounding is allowed", { width: 550, height: 221 }, 1.1, true]
]) {
  test(name, async () => {
    const worker = offscreen(async () => async () => [], size);
    const result = await worker.send("REDACT_SCREENSHOT", { devicePixelRatio: ratio });
    assert.equal(result.ok, ok);
    assert.equal(worker.encoded(), ok);
  });
}
