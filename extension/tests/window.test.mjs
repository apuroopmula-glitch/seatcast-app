import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const src = readFileSync(new URL("../background.js", import.meta.url), "utf8");

// Runs background.js with a stand-in for Chrome and returns the window it asks for.
async function opened(screen) {
  let listener, made;
  const event = { addListener: () => {} };
  const chrome = {
    storage: { session: { get: async () => ({}), set: async () => {}, remove: async () => {} } },
    runtime: { id: "ext", onMessage: { addListener: (f) => { listener = f; } } },
    windows: { create: async (w) => { made = w; return { id: 1 }; }, onRemoved: event },
  };
  vm.runInNewContext(src, { chrome, URL, fetch: () => { throw new Error("no network"); } });
  await new Promise((done) => listener({ type: "open-grades", url: "https://udc.vt.edu/irdata/data/courses/grades?dtmgr=x", screen }, { id: "ext" }, done));
  return made;
}

test("the grades window is wide enough that VT's page doesn't blur its table", async () => {
  const w = await opened({ left: 0, top: 25, width: 1800, height: 1054 });
  assert.ok(w.width >= 1024 + 16, `${w.width}: VT blurs it under 1024, and Windows borders take about 16`);
  assert.equal(w.left + w.width, 1800); // docked at the right
});

test("on a screen narrower than that, the window stays on the screen", async () => {
  const w = await opened({ left: 0, top: 0, width: 960, height: 700 });
  assert.deepEqual([w.left, w.width], [0, 960]);
});
