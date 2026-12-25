import { readFileSync } from "node:fs";
import { test } from "node:test";
import assert from "node:assert/strict";
import "../content/privacy.js";

const cases = JSON.parse(readFileSync(new URL("../../shared/privacy-cases.json", import.meta.url)));
const { scrub } = globalThis.agentPrivacy;
for (const value of cases.private) {
  test(`redact ${value}`, () => {
    assert.equal(scrub(`Value is ${value}.`), "Value is [REDACTED_PII].");
  });
}
for (const value of cases.public) {
  test(`preserve ${value}`, () => assert.equal(scrub(value), value));
}
test("scrub repeated identifiers before truncation", () => {
  const line = "x".repeat(79) + " 9876543210, abcde1234f, abcde1234f.";
  assert.equal(scrub(line).match(/REDACTED/g).length, 3);
  assert.ok(!scrub(line).slice(0, 83).includes("987"));
});
