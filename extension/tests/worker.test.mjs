import { test } from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import assert from "node:assert/strict";
import "../content/privacy.js";
import "../background/tasks.js";

const source = readFileSync(new URL("../background/service-worker.js", import.meta.url), "utf8");

async function simulate({ warmup = true, switched = false, shifted = false,
                          backend = "webgpu", inference = true, goal = "Click Help",
                          serverUrl = "http://127.0.0.1:8000", stopDuringScan = false, scale = 1, navigations = 0, reply = {status:"done", command:{action:"done"}},
                          approve = null } = {}) {
  let captures = 0, requests = 0, scans = 0;
  let listener, losses = navigations;
  const events = [], goals = [], opened = [];
  const chrome = {
    scripting: { executeScript: async () => {} },
    offscreen: { hasDocument: async () => true },
    runtime: {
      onMessage: { addListener(fn) { listener = fn; } },
      async sendMessage(msg) {
        if (msg.type === "WARMUP_OFFSCREEN_MODEL") return { ok: warmup, backend: "webgpu" };
        if (msg.type === "REDACT_SCREENSHOT") return {
          ok: inference, imageBase64: "masked", redactionSummary: {backend}, timings: {}
        };
        events.push(msg);
        if (msg.type === "AGENT_APPROVAL_REQUIRED") {
          listener({ ...approve, sessionId: msg.sessionId, step: msg.step }, {}, () => {});
        }
      }
    },
    tabs: {
      query: async () => [{ id: switched && captures ? 2 : 1, windowId: 100 }],
      update: async (_id, { url }) => { opened.push(url); },
      captureVisibleTab: async () => { captures++; return "raw"; },
      async sendMessage() {
        if (stopDuringScan) listener({ type: "STOP_AGENT" }, {}, () => {});
        if (losses-- > 0) throw new Error("Could not establish connection. Receiving end does not exist.");
        return { ok: true, data: {
          viewport: { width: 800, height: 600, device_pixel_ratio: 1, scale },
          page: { scroll_y: shifted ? ++scans : 0 }, piiRegions: [], elements: []
        }};
      }
    }
  };
  const scope = vm.createContext({
    chrome, agentPrivacy: globalThis.agentPrivacy, agentTasks: globalThis.agentTasks, URL, setTimeout: fn => setTimeout(fn, 0), performance: {now: () => 1000},
    fetch: async (url, req) => {
      requests++;
      assert.equal(JSON.parse(req.body).vision.image_base64, "masked");
      goals.push(JSON.parse(req.body).goal);
      return {ok:true, json: async () => reply};
    }
  });
  vm.runInContext(source.replace(/^import .*;$/gm, ""), scope);
  await scope.executeGoalLoop({ goal, serverUrl, maxSteps: 3, requireApproval: Boolean(approve) });
  return { captures, requests, events, goals, opened };
}

for (const [name, args, expected] of [
  ["warmup failure blocks capture", {warmup:false}, 0],
  ["inference failure blocks upload", {inference:false}, 1],
  ["legacy DOM-only output blocks upload", {backend:"dom-only"}, 1],
  ["tab switch blocks upload", {switched:true}, 1],
  ["scroll during capture blocks upload", {shifted:true}, 1],
  ["pinch zoom blocks capture", {scale:2}, 0],
  ["non-local backend blocked", {serverUrl:"https://example.org"}, 1],
]) {
  test(name, async () => {
    const { captures, requests, events } = await simulate(args);
    assert.equal(captures, expected);
    assert.equal(requests, 0);
    assert.equal(events.filter(e=>e.level === "error").length, 1);
    assert.ok(!events.some(e=>e.sanitizedPreviewUrl));
  });
}
test("a private goal is rejected before capture", async () => {
  await assert.rejects(simulate({goal:"Find demo@ybl"}), /personal information/);
});
test("a valid masked image is sent once", async () => {
  const { requests, events } = await simulate();
  assert.equal(requests, 1);
  assert.ok(events.some(e=>e.response?.status==="done"));
});
test("the panel is told why each run ended", async () => {
  const outcome = async args => (await simulate(args)).events.at(-1);
  assert.equal((await outcome()).outcome, "done");
  assert.equal((await outcome({ inference: false })).outcome, "error");
  assert.equal((await outcome({ stopDuringScan: true })).outcome, "stopped");
});
test("pressing Stop is not reported as an error", async () => {
  const { requests, events } = await simulate({ stopDuringScan: true });
  assert.equal(requests, 0);
  assert.ok(!events.some(e => e.level === "error"));
});
test("a page that navigates while being read is looked at again", async () => {
  const { requests, events } = await simulate({ navigations: 2 });
  assert.equal(requests, 1);
  assert.ok(!events.some(e => e.level === "error"));
});
test("a page that never answers stops after three looks", async () => {
  const { captures, requests, events } = await simulate({ navigations: 99 });
  assert.deepEqual([captures, requests], [0, 0]);
  assert.equal(events.filter(e => e.level === "error").length, 1);
});
test("the panel and worker agree on their message version", () => {
  const panel = readFileSync(new URL("../sidepanel/sidepanel.js", import.meta.url), "utf8");
  const version = text => text.match(/const PANEL_API = (\d+);/)[1];
  assert.equal(version(panel), version(source));
});
const LIST = "Go to example.org, click Help, then click Contact";
test("one message runs its tasks in order", async () => {
  const { goals, opened, events } = await simulate({ goal: LIST });
  assert.deepEqual(opened, ["https://example.org/"]);
  assert.deepEqual(goals, ["click Help", "click Contact"]);
  assert.equal(events.at(-1).outcome, "done");
});
test("a problem in one task stops the rest", async () => {
  const { goals, events } = await simulate({
    goal: LIST, reply: { status: "blocked", command: { action: "click" }, policy: { blocked_reason: "Sensitive" } }
  });
  assert.deepEqual(goals, ["click Help"]);
  assert.equal(events.at(-1).outcome, "blocked");
});
test("nothing opens when the first step is cancelled", async () => {
  const { goals, opened, events } = await simulate({ goal: LIST, approve: { type: "CANCEL_ACTION" } });
  assert.deepEqual([goals, opened], [[], []]);
  assert.equal(events.at(-1).outcome, "cancelled");
});
const asks = events => events.filter(e => e.type === "AGENT_APPROVAL_REQUIRED").length;
const TWO = "Go to example.org, then go to example.com";
test("Approve covers one step and Approve all covers the message", async () => {
  assert.equal(asks((await simulate({ goal: TWO, approve: { type: "APPROVE_ACTION" } })).events), 2);
  assert.equal(asks((await simulate({ goal: TWO, approve: { type: "APPROVE_ACTION", all: true } })).events), 1);
});
test("payment steps still ask after Approve all", async () => {
  const { events } = await simulate({
    goal: "Go to example.org, then go to example.com/checkout", approve: { type: "APPROVE_ACTION", all: true }
  });
  assert.equal(asks(events), 2);
});
