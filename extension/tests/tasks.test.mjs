import { test } from "node:test";
import assert from "node:assert/strict";
import "../background/tasks.js";

const { splitTasks, navigationUrl } = globalThis.agentTasks;
for (const [message, tasks] of [
  ["Click Tutorial", ["Click Tutorial"]],
  ["Go to wikipedia.org, search for Taj Mahal, then click Talk", ["Go to wikipedia.org", "search for Taj Mahal", "click Talk"]],
  ["Go to books.toscrape.com and click Travel and open the first result", ["Go to books.toscrape.com", "click Travel", "open the first result"]],
  ["1. Search for tea\n2. Click History\n3) Go to the next page", ["Search for tea", "Click History", "Go to the next page"]],
  ["Search for tea. Click History.", ["Search for tea", "Click History"]],
  // Stays whole because the planner needs the search words to find results.
  ["Search for cloud and open the first result", ["Search for cloud and open the first result"]],
  ["Search for cloud, open the first result, select Hindi from Language",
    ["Search for cloud and open the first result", "select Hindi from Language"]],
  // Ordinary words and quoted values are not separators.
  ["Search for rock and roll", ["Search for rock and roll"]],
  ["Fill City with Pune, Maharashtra", ["Fill City with Pune, Maharashtra"]],
  ['Fill Notes with "wait, then click Save" and click Submit', ['Fill Notes with "wait, then click Save"', "click Submit"]],
  // Conditions must reach the planner with the action they limit.
  ["Search for tea, and if nothing appears, click Home", ["Search for tea, and if nothing appears, click Home"]],
  ["Fill City with Pune but do not click Submit", ["Fill City with Pune but do not click Submit"]]
]) {
  test(`split ${JSON.stringify(message)}`, () => assert.deepEqual(splitTasks(message), tasks));
}
test("long lists are refused", () => {
  assert.throws(() => splitTasks(Array(11).fill("Click Next").join("\n")), /at most 10/);
});
for (const [task, url] of [
  ["Go to wikipedia.org", "https://wikipedia.org/"],
  ["open https://www.flipkart.com/search?q=tea", "https://www.flipkart.com/search?q=tea"],
  ["Visit http://127.0.0.1:8080/reports.html", "http://127.0.0.1:8080/reports.html"],
  ["Go to the next page", null], ["Open report.pdf", null], ["Click wikipedia.org", null],
  ["Open the first result", null], ["Go to javascript:alert(1)", null], ["Go to https://user:pass@example.org", null]
]) {
  test(`address in ${task}`, () => assert.equal(navigationUrl(task), url));
}
