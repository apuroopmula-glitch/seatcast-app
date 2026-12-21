// End-to-end check of the unpacked extension against stub pages (no real Seatcast or VT traffic).
// Run: NODE_PATH=<dir with playwright>/node_modules node extension/tests/e2e.mjs
import { createRequire } from "node:module";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import assert from "node:assert/strict";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const ext = new URL("..", import.meta.url).pathname;
const stub = (f) => readFileSync(new URL(f, import.meta.url), "utf8");
const ctx = await chromium.launchPersistentContext(mkdtempSync(join(tmpdir(), "sc-ext-")), {
  channel: "chromium", headless: true,
  args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`],
});
const SECTIONS = {
  "CS 2114": [
    { crn: "13488", course: "CS 2114", title: "Softw Des & Data Structures", status: "full", meetings: "T R 9:30AM 10:20AM SURGE 104B", checked: new Date().toISOString(), instructor: "Jane Smith" },
    { crn: "13489", course: "CS 2114", title: "Softw Des & Data Structures", status: "open", meetings: "T R 9:30AM 10:20AM SURGE 104B", checked: new Date().toISOString(), instructor: null },
  ],
  "CS 2104": [
    { crn: "13485", course: "CS 2104", title: "Problem Solving in Computer Science", status: "open", meetings: "M W F 1:25PM 2:15PM", checked: new Date().toISOString(), instructor: null },
    { crn: "13487", course: "CS 2104", title: "Problem Solving in Computer Science", status: "full", meetings: "M W F 9:05AM 9:55AM", checked: new Date().toISOString(), instructor: null },
  ],
  "CMDA 2006": [
    { crn: "13272", course: "CMDA 2006", title: "Integrated Quantitative Sci", status: "open", meetings: "M W 4:00PM 5:15PM SURGE 103A", checked: new Date().toISOString(), instructor: "Ann Lee" },
  ],
};
let apiCalls = 0, gradeCalls = 0;
await ctx.route("https://seatcast.net/**", (r) => {
  const u = new URL(r.request().url());
  if (u.pathname === "/api/courses/CS%202104/grades" || u.pathname === "/api/courses/CS 2104/grades") {
    gradeCalls++;
    return r.fulfill({ contentType: "application/json", body: JSON.stringify({ course: "CS 2104", instructors: [
      { name: "Doe", key: "doe", terms: 6, gpa: 3.402, graded: 1000, dist: { A: 55.1, B: 35, C: 7, D: 2, F: 0.9 }, rmp_url: "https://www.ratemyprofessors.com/search/professors/1349?q=Doe" },
      { name: "Roe", key: "roe", terms: 10, gpa: 3.1, graded: 2000, dist: { A: 41, B: 40, C: 12, D: 4, F: 3 }, rmp_url: "https://www.ratemyprofessors.com/search/professors/1349?q=Roe" }] }) });
  }
  if (u.pathname === "/api/search") {
    apiCalls++;
    return r.fulfill({ contentType: "application/json", body: JSON.stringify({ sections: SECTIONS[u.searchParams.get("q")] || [], stale: false }) });
  }
  return r.fulfill({ contentType: "text/html", body: stub("stub-seatcast.html") });
});
await ctx.route("https://classes.vt.edu/**", (r) => r.fulfill({ contentType: "text/html", body: stub("stub-classes.html") }));
await ctx.route("https://hokiespa.vt.edu/**", (r) => r.fulfill({ contentType: "text/html", body: "<h1>HokieSPA stub</h1>" }));
await ctx.route("https://selfservice.banner.vt.edu/**", (r) => r.fulfill({ contentType: "text/html",
  body: '<h1>Add or Drop Classes (stub)</h1><form><input id="crn_id1" name="CRN_IN"><input id="crn_id2" name="CRN_IN"></form>' }));
await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: "https://seatcast.net" });
await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: "https://selfservice.banner.vt.edu" });
await ctx.route("https://www.ratemyprofessors.com/**", (r) => r.fulfill({ contentType: "text/html", body: "<h1>RMP stub</h1>" }));
await ctx.route("https://udc.vt.edu/**", (r) => r.fulfill({ contentType: "text/html", body: stub("stub-udc.html") }));
const worker = ctx.serviceWorkers()[0] || await ctx.waitForEvent("serviceworker");
const storage = () => worker.evaluate(() => chrome.storage.local.get(null));
// The tab's shadow root is closed, so pages can't read it; this test-only switch opens it for Playwright.
await worker.evaluate(() => chrome.storage.local.set({ testOpenShadow: true }));
let failed = 0;
async function check(name, fn) {
  try { await fn(); console.log("ok -", name); } catch (e) { failed++; console.log("not ok -", name, "\n  ", e.message); }
}

const site = ctx.pages()[0] || await ctx.newPage();
await site.goto("https://seatcast.net/");

await check("one Grades tab button per course and ticket, even after re-renders", async () => {
  await site.waitForSelector(".sc-ext-btn");
  await site.evaluate(() => { render(); render(); tickets(1); });
  await site.waitForTimeout(200);
  assert.equal(await site.locator("li.course-head .sc-ext-btn").count(), 2);
  assert.equal(await site.locator("li.ticket .sc-ext-btn").count(), 1);
});

await check("a link that isn't VT's grade page gets no button", async () => {
  await site.evaluate(() => document.getElementById("results").insertAdjacentHTML("beforeend",
    '<li class="course-head" id="bad"><span class="course-code">X 1</span><a class="udc-link" href="javascript:alert(1)">x</a></li>'));
  await site.waitForTimeout(200);
  assert.equal(await site.locator("#bad .sc-ext-btn").count(), 0);
  await site.evaluate(() => document.getElementById("bad").remove());
});

await check("watched courses are saved from the tickets", async () => {
  const s = await storage();
  assert.deepEqual(s.watching.map((w) => w.course), ["MATH 1225"]);
  assert.match(s.watching[0].url, /^https:\/\/udc\.vt\.edu\/irdata\/data\/courses\/grades\?dtmgr=/);
});

let udc;
await check("the button opens VT's page in a docked window", async () => {
  [udc] = await Promise.all([ctx.waitForEvent("page"), site.locator("li.course-head .sc-ext-btn").first().click()]);
  await udc.waitForLoadState();
  assert.ok(udc.url().endsWith("dtmgr=cs2114"), udc.url());
  assert.equal((await storage()).recent[0].course, "CS 2114");
});

await check("a second click reuses the same window", async () => {
  const before = ctx.pages().length;
  await site.locator("li.course-head .sc-ext-btn").nth(1).click();
  await udc.waitForURL(/cmda2006$/);
  assert.equal(ctx.pages().length, before);
  assert.deepEqual((await storage()).recent.map((r) => r.course), ["CMDA 2006", "CS 2114"]);
});

await check("the tab on VT's page lists watched and recent courses", async () => {
  const tab = udc.locator("#seatcast-ext-tab");
  await tab.waitFor();
  await tab.locator("button.sc-toggle").click();
  const text = await tab.locator(".sc-panel").innerText();
  assert.match(text, /MATH 1225/);
  assert.match(text, /CS 2114/);
  assert.match(text, /never reads or saves this page/);
});

await check("the toolbar popup lists the same courses", async () => {
  const id = new URL(worker.url()).host;
  const pop = await ctx.newPage();
  await pop.goto(`chrome-extension://${id}/popup.html`);
  const text = await pop.locator("#list").innerText();
  assert.match(text, /MATH 1225/);
  assert.match(text, /CMDA 2006/);
  assert.match(await pop.locator("body").innerText(), /Not affiliated with or endorsed by Virginia Tech/);
  await pop.close();
});

await check("the tab on VT's page shows the course's Seatcast sections", async () => {
  const panel = udc.locator("#seatcast-ext-tab .sc-panel");
  await panel.locator(".sc-course .sc-sec").first().waitFor();
  const text = await panel.innerText();
  assert.match(text, /CMDA 2006/);
  assert.match(text, /13272/);
  assert.match(text, /Open/);
  assert.match(text, /Ann Lee/);
  assert.match(text, /MW 4:00–5:15 PM/);
  assert.equal(await panel.locator(".sc-sec .dot.green").count(), 1);
});

await check("an RMP link from Seatcast gets the tab, with that professor's sections marked", async () => {
  const [rmp] = await Promise.all([ctx.waitForEvent("page"), site.locator("#rmp-head").click()]);
  await rmp.waitForLoadState();
  const tab = rmp.locator("#seatcast-ext-tab");
  await tab.waitFor();
  await tab.locator("button.sc-toggle").click();
  await tab.locator(".sc-sec").first().waitFor();
  const text = await tab.locator(".sc-panel").innerText();
  assert.match(text, /CS 2114/);
  assert.match(text, /13488/);
  assert.match(text, /13489/);
  assert.equal(await tab.locator(".sc-sec.mine").count(), 1);
  assert.match(await tab.locator(".sc-sec.mine").innerText(), /13488/);
  assert.equal(await tab.locator(".sc-sec .dot.red").count(), 1);
  await rmp.close();
});

await check("an RMP link in a section row names that section's course", async () => {
  const [rmp] = await Promise.all([ctx.waitForEvent("page"), site.locator("#rmp-row").click()]);
  await rmp.waitForLoadState();
  await rmp.locator("#seatcast-ext-tab").waitFor();
  assert.equal((await storage()).context.course, "CMDA 2006");
  assert.equal((await storage()).context.professor, "Ann Lee");
  await rmp.close();
});

await check("an RMP page not reached from Seatcast gets no tab", async () => {
  await worker.evaluate(() => chrome.storage.local.set({ context: { course: "CS 2114", at: Date.now() - 31 * 60000 } }));
  const p = await ctx.newPage();
  await p.goto("https://www.ratemyprofessors.com/search/professors/1349?q=Smith");
  await p.waitForTimeout(500);
  assert.equal(await p.locator("#seatcast-ext-tab").count(), 0);
  await p.close();
});

await check("VT's page keeps its course after UDC tidies its address", async () => {
  const p = await ctx.newPage();
  await p.route("https://udc.vt.edu/**", (r) => r.fulfill({ contentType: "text/html",
    body: "<h1>UDC stub</h1><script>setTimeout(() => history.replaceState(null, '', location.pathname), 50)</script>" }));
  const { udcUrl } = createRequire(import.meta.url)("../lib.js");
  await p.goto(udcUrl("CS 2114", "Softw Des & Data Structures"));
  await p.waitForFunction(() => !location.search);
  await worker.evaluate(() => chrome.storage.local.set({ context: { course: "CMDA 2006", title: "x", at: Date.now() } }));
  const tab = p.locator("#seatcast-ext-tab");
  await tab.locator("button.sc-toggle").click();
  await tab.locator(".sc-sec").first().waitFor();
  const text = await tab.locator(".sc-course").innerText();
  assert.match(text, /CS 2114/);
  assert.doesNotMatch(text, /CMDA 2006/);
  await p.close();
});

await check("clicking a CRN on Seatcast saves the section and copies the CRN", async () => {
  await site.bringToFront();
  await site.locator("li.row .row-crn", { hasText: "13272" }).click();
  await site.waitForTimeout(200);
  const s = await storage();
  assert.equal(s.recentSections[0].crn, "13272");
  assert.equal(s.recentSections[0].course, "CMDA 2006");
  assert.equal(s.recentSections[0].professor, "Ann Lee");
  assert.equal(await site.evaluate(() => navigator.clipboard.readText()), "13272");
});

await check("clicking Register saves that section", async () => {
  await site.locator("#reg").evaluate((a) => a.addEventListener("click", (e) => e.preventDefault()));
  await site.locator("#reg").click();
  await site.waitForTimeout(200);
  const s = await storage();
  assert.equal(s.recentSections[0].crn, "13488");
  assert.equal(s.recentSections[0].professor, "Jane Smith");
  assert.deepEqual(s.watchingSections.map((w) => w.crn), ["13288"]);
});

await check("HokieSPA gets the tab with your CRNs, copyable, and the form is left alone", async () => {
  const p = await ctx.newPage();
  await p.goto("https://selfservice.banner.vt.edu/ssb/bwskfreg.P_AltPin");
  const tab = p.locator("#seatcast-ext-tab");
  await tab.waitFor();
  // It opens by itself when you have CRNs saved.
  await tab.locator(".sc-crn").first().waitFor();
  const crns = await tab.locator(".sc-crn .crn").allInnerTexts();
  assert.deepEqual(crns, ["13288", "13488", "13272"]);
  const text = await tab.locator(".sc-panel").innerText();
  assert.match(text, /Watching/);
  assert.match(text, /Ann Lee/);
  await tab.locator(".sc-crn", { hasText: "13488" }).locator("button.copy").click();
  assert.equal(await p.evaluate(() => navigator.clipboard.readText()), "CS 2114", "Copy gives the course name, for VT's search box");
  assert.match(await tab.locator(".sc-crn", { hasText: "13488" }).innerText(), /Copied/);
  await tab.locator(".sc-crn", { hasText: "13488" }).locator("button.crn").click();
  assert.equal(await p.evaluate(() => navigator.clipboard.readText()), "13488", "the CRN itself still copies");
  assert.deepEqual(await p.evaluate(() => [...document.querySelectorAll("input")].map((i) => i.value)), ["", ""]);
  await p.close();
});

await check("closing the tab on HokieSPA keeps it closed on the next page", async () => {
  const p = await ctx.newPage();
  await p.goto("https://selfservice.banner.vt.edu/ssb/bwskfreg.P_AltPin");
  const tab = p.locator("#seatcast-ext-tab");
  await tab.locator(".sc-crn").first().waitFor();
  await tab.locator("button.sc-toggle").click();
  await p.waitForTimeout(200);
  await p.goto("https://selfservice.banner.vt.edu/ssb/bwskfreg.P_AltPin?x=2");
  await tab.locator("button.sc-toggle").waitFor();
  await p.waitForTimeout(400);
  assert.equal(await tab.locator("button.sc-toggle").getAttribute("aria-expanded"), "false");
  await tab.locator("button.sc-toggle").click();
  await tab.locator(".sc-crn").first().waitFor();
  await p.close();
});

await check("pages can't read the tab (closed shadow root)", async () => {
  await worker.evaluate(() => chrome.storage.local.remove("testOpenShadow"));
  const p = await ctx.newPage();
  await p.goto("https://selfservice.banner.vt.edu/ssb/bwskfreg.P_AltPin");
  await p.waitForSelector("#seatcast-ext-tab", { state: "attached" });
  assert.equal(await p.evaluate(() => document.getElementById("seatcast-ext-tab").shadowRoot), null);
  await p.close();
  await worker.evaluate(() => chrome.storage.local.set({ testOpenShadow: true }));
});

await check("the tab on VT's grade page lists your CRNs with a HokieSPA link", async () => {
  const p = await ctx.newPage();
  await p.goto("https://udc.vt.edu/irdata/data/courses/grades?dtmgr=cs2114");
  const tab = p.locator("#seatcast-ext-tab");
  await tab.locator("button.sc-toggle").click();
  await tab.locator(".sc-crn").first().waitFor();
  assert.equal(await tab.locator('a[href="https://hokiespa.vt.edu/"]').count() > 0, true);
  await p.close();
});

await check("Class Search: each professor gets their grades in this course, RMP and Seatcast's dot", async () => {
  const p = await ctx.newPage();
  await p.goto("https://classes.vt.edu/");
  const chip = (crn) => p.locator(".section", { hasText: crn }).locator("seatcast-chip");
  await chip("13487").locator(".sc-chip").waitFor();
  assert.match(await chip("13487").locator(".sc-chip").innerText(), /A 55% · GPA 3\.40/);
  assert.match(await chip("13487").locator(".sc-chip").innerText(), /Full/);
  assert.equal(await chip("13487").locator('a[href^="https://www.ratemyprofessors.com/search/professors/1349?q=Doe"]').count(), 1);
  assert.match(await chip("21824").locator(".sc-chip").innerText(), /A 41%/);
  assert.match(await chip("13485").locator(".sc-chip").innerText(), /No Seatcast grades for this professor in CS 2104/);
  assert.match(await chip("13485").locator(".sc-chip").innerText(), /Open/);
  assert.equal(gradeCalls, 1, "one grade request per CS 2104");
  // A table layout works too: the chip goes inside the last cell.
  await p.locator("tr.section td:last-child seatcast-chip .sc-chip").waitFor();
  assert.match(await p.locator("tr.section .sc-chip").innerText(), /No Seatcast grades for this professor in CS 2114/);
  // It keeps up when the page redraws its results, and doesn't double up.
  await p.evaluate(() => window.redraw());
  await chip("13487").locator(".sc-chip").waitFor();
  assert.equal(await p.locator("seatcast-chip").count(), 4);
  // A row the page reuses for another section gets that section's chip.
  await p.evaluate(() => { const s = document.querySelectorAll(".section")[1]; s.children[0].textContent = "21824"; s.children[2].textContent = "C. Roe"; });
  await p.waitForFunction(() => document.querySelectorAll(".section")[1].querySelector("seatcast-chip")?.dataset.crn === "21824");
  assert.match(await p.locator(".section").nth(1).locator(".sc-chip").innerText(), /A 41%/);
  // Names stay in the browser: only the course went to Seatcast.
  const s = await storage();
  assert.equal(s.profByCrn["13487"], "S. Doe");
  await p.close();
});

await check("Class Search: your saved CRNs turn green, others don't, and the tab is there", async () => {
  await worker.evaluate(() => chrome.storage.local.set({ recentSections: [{ crn: "13487", course: "CS 2104", title: "Problem Solving in Computer Science", professor: null }] }));
  const p = await ctx.newPage();
  await p.grantPermissions?.(["clipboard-read", "clipboard-write"]);
  await p.goto("https://classes.vt.edu/");
  const row = (crn) => p.locator("#all-sections tr", { hasText: crn });
  await p.waitForFunction(() => document.querySelector("#all-sections tr:nth-child(4)")?.hasAttribute("data-seatcast-row"));
  assert.equal(await row("13484").getAttribute("data-seatcast-row"), null);
  assert.equal(await p.locator(".crn-only").getAttribute("data-seatcast-saved"), "recent");
  assert.notEqual(await row("13487").evaluate((e) => getComputedStyle(e).backgroundColor), "rgba(0, 0, 0, 0)");
  const tab = p.locator("#seatcast-ext-tab");
  await tab.locator(".sc-crn", { hasText: "13487" }).waitFor();
  assert.match(await tab.locator(".sc-foot").innerText(), /matches your saved CRNs on this page inside your browser/);
  // Same number, other course (VT reuses CRNs across terms): no green.
  await worker.evaluate(() => chrome.storage.local.set({ recentSections: [{ crn: "13487", course: "CS 2104", title: "", professor: null }, { crn: "13484", course: "MATH 1225", title: "", professor: null }] }));
  await p.waitForTimeout(500);
  assert.equal(await row("13484").getAttribute("data-seatcast-row"), null);
  // A row the page rewrites in place gets re-checked.
  await row("13487").locator("td").first().evaluate((td) => { td.firstChild.nodeValue = "13999"; });
  await p.waitForFunction(() => ![...document.querySelectorAll("#all-sections [data-seatcast-saved]")].length);
  // Taking it out of the tab takes the green away.
  await worker.evaluate(() => chrome.storage.local.set({ recentSections: [] }));
  await p.waitForFunction(() => !document.querySelector("[data-seatcast-row], [data-seatcast-saved]"));
  await worker.evaluate(() => chrome.storage.local.set({ recentSections: [{ crn: "13487", course: "CS 2104", title: "Problem Solving in Computer Science", professor: null }] }));
  await p.close();
});

await check("a professor seen on Class Search fills in Your CRNs", async () => {
  await worker.evaluate(() => chrome.storage.local.set({ recentSections: [{ crn: "13487", course: "CS 2104", title: "Problem Solving in Computer Science", professor: null }] }));
  const p = await ctx.newPage();
  await p.goto("https://selfservice.banner.vt.edu/ssb/bwskfreg.P_AltPin");
  const tab = p.locator("#seatcast-ext-tab");
  await tab.locator(".sc-crn", { hasText: "13487" }).waitFor();
  assert.match(await tab.locator(".sc-crn", { hasText: "13487" }).innerText(), /Prof\. S\. Doe/);
  await p.close();
});

await check("no watches clears the watched list", async () => {
  await site.evaluate(() => tickets(0));
  await site.waitForTimeout(200);
  assert.deepEqual((await storage()).watching, []);
});

await check("closing the window, then clicking, opens a new one", async () => {
  await udc.close();
  const [again] = await Promise.all([ctx.waitForEvent("page"), site.locator("li.course-head .sc-ext-btn").first().click()]);
  await again.waitForLoadState();
  assert.ok(again.url().endsWith("dtmgr=cs2114"));
});

await ctx.close();
console.log(failed ? `${failed} failed` : "all passed");
process.exit(failed ? 1 : 0);
