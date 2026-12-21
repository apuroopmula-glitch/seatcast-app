import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
const dir = new URL("../", import.meta.url);
const files = readdirSync(dir).filter((f) => /\.(js|html)$/.test(f));

test("the extension asks only Seatcast's API, and nothing else", () => {
  assert.ok(files.includes("lib.js"));
  for (const f of files) {
    const src = readFileSync(new URL(f, dir), "utf8");
    if (f === "background.js") {
      // Its one fetch: Seatcast's own API, for a course's sections or grades.
      assert.equal(src.split("fetch(").length - 1, 1, "background.js has exactly one fetch");
      assert.match(src, /fetch\(SEATCAST \+ path, \{ credentials: "omit" \}\)/);
      assert.match(src, /const SEATCAST = "https:\/\/seatcast\.net\/api\/";/);
    }
    for (const word of [...(f === "background.js" ? [] : ["fetch("]), "XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "<iframe", "importScripts("]) {
      assert.ok(!src.includes(word), `${f} contains ${word}`);
    }
  }
});
test("permissions are storage only", () => {
  const m = JSON.parse(readFileSync(new URL("manifest.json", dir), "utf8"));
  assert.deepEqual(m.permissions, ["storage"]);
  assert.deepEqual(m.host_permissions, ["https://seatcast.net/*"]);
  assert.deepEqual(m.content_scripts.find((c) => c.js.includes("seatcast.js")).matches, ["https://seatcast.net/*"]);
});

test("manifest fits the Chrome Web Store limits", () => {
  const m = JSON.parse(readFileSync(new URL("manifest.json", dir), "utf8"));
  assert.ok(m.description.length <= 132, `description is ${m.description.length} characters`);
  assert.ok(m.name.length <= 75);
});

test("every script parses", async () => {
  const { execFileSync } = await import("node:child_process");
  for (const f of files.filter((f) => f.endsWith(".js"))) execFileSync(process.execPath, ["--check", new URL(f, dir).pathname]);
});
