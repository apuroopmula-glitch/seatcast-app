// On VT's Class Search (classes.vt.edu): beside each section's professor, that professor's past grades
// in the course from Seatcast, a Rate My Professors search and Seatcast's open/full dot.
// It reads only the course code, CRN and professor name shown in each result row. Only the course
// code goes to Seatcast; the names stay in this browser (profByCrn, for your CRN list).
(function () {
  const { profKey, profGrades, sectionView } = globalThis.SeatcastExt;
  const ROW = /^(\d{5})\s.*\s((?:[A-Z]{1,3}\.?\s){1,3}[A-Za-z][A-Za-z'’ -]{1,40})$/;
  const COURSE = /^[A-Z]{2,5} \d{4}[A-Z]?$/;
  // The element's text with a space between pieces, since cells and spans sit side by side without one.
  function norm(el) {
    const parts = [], walk = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) if (!n.parentElement.closest("seatcast-chip, script, style")) parts.push(n.nodeValue);
    return parts.join(" ").replace(/\s+/g, " ").trim();
  }
  let openShadow = false;

  // course -> {at, promise}. Kept 2 minutes, so open/full stays fresh in a long session; failures aren't kept.
  const grades = {}, sections = {};
  function ask(store, type, course) {
    const hit = store[course];
    if (hit && Date.now() - hit.at < 120000) return hit.promise;
    const promise = new Promise((done) => {
      try {
        chrome.runtime.sendMessage({ type, course }, (r) => {
          const ok = !chrome.runtime.lastError && r?.ok;
          if (!ok) delete store[course];
          done(ok ? r : null);
        });
      } catch { delete store[course]; done(null); } // the extension was reloaded under this page
    });
    store[course] = { at: Date.now(), promise };
    return promise;
  }

  // Section rows: start from each bare five-digit CRN on the page and climb (4 levels at most)
  // to the element whose text reads "13487 MWF 9:05-9:55a S. Doe".
  function rows() {
    const out = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      if (!/^\s*\d{5}\s*$/.test(n.nodeValue)) continue;
      let el = n.parentElement;
      for (let i = 0; el && i < 4; i++, el = el.parentElement) {
        const m = norm(el).match(ROW);
        if (m && m[1] === n.nodeValue.trim()) { out.push({ el, crn: m[1], prof: m[2].trim() }); break; }
      }
    }
    return out;
  }

  // Course headings ("CS 2104", or "CS 2104 Problem Solving..." in one short element), found once per scan.
  function headings() {
    const out = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const m = n.nodeValue.trim().match(/^([A-Z]{2,5} \d{4}[A-Z]?)(?:\b|$)/);
      if (m && n.nodeValue.trim().length < 120) out.push({ node: n, course: m[1] });
    }
    return out;
  }

  // The course of a row: the last heading before it on the page.
  function courseFor(row, heads) {
    let best = null;
    for (const h of heads) if (h.node.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING) best = h.course;
    return best;
  }

  const CSS = `:host{display:block;margin:4px 0 2px}
    .sc-chip{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font:12px/1.35 system-ui,sans-serif;color:#24121a;
      background:#fbf6f7;border:1px solid #e6d9dd;border-radius:8px;padding:4px 8px}
    .brand{font-weight:700;color:#7a1f3d}.dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:4px}
    .green{background:#1e9e57}.red{background:#c8323c}.grey{background:#9a8a90}.muted{color:#6b5a60}
    a{color:#7a1f3d;font-weight:600}`;

  function chip(row, course, g, v) {
    const host = document.createElement("seatcast-chip");
    host.dataset.crn = row.crn;
    const root = host.attachShadow({ mode: openShadow ? "open" : "closed" });
    const style = document.createElement("style");
    style.textContent = CSS;
    const box = document.createElement("div");
    box.className = "sc-chip";
    const span = (cls, text) => { const s = document.createElement("span"); if (cls) s.className = cls; s.textContent = text; return s; };
    box.append(span("brand", "Seatcast"));
    if (v) { const st = span("", v.label); const d = span(`dot ${v.dot}`, ""); st.prepend(d); box.append(st); }
    const line = profGrades(g, row.prof);
    box.append(line ? span("", line.text) : span("muted", `No Seatcast grades for this professor in ${course}`));
    const key = profKey(row.prof);
    const rmp = line?.rmp || (key ? `https://www.ratemyprofessors.com/search/professors/1349?q=${encodeURIComponent(key)}` : null);
    if (rmp) {
      const a = document.createElement("a");
      a.href = rmp; a.target = "_blank"; a.rel = "noopener"; a.textContent = "Rate My Professors ↗";
      box.append(a);
    }
    root.append(style, box);
    return host;
  }

  async function scan() {
    // A row whose chip belongs to another CRN (the page reused it) gets a new chip.
    const chipOf = (el) => el.querySelector(":scope > seatcast-chip, :scope > td:last-child > seatcast-chip");
    const found = rows().filter((r) => {
      const c = chipOf(r.el);
      if (c && c.dataset.crn === r.crn) return false;
      c?.remove();
      return true;
    });
    if (!found.length) return;
    const heads = headings();
    const seen = {};
    for (const r of found) seen[r.crn] = r.prof;
    chrome.storage.local.get("profByCrn", ({ profByCrn = {} }) => {
      const next = { ...profByCrn };
      for (const [crn, prof] of Object.entries(seen)) { delete next[crn]; next[crn] = prof; } // newest last
      const keys = Object.keys(next);
      for (const k of keys.slice(0, Math.max(0, keys.length - 300))) delete next[k];
      if (JSON.stringify(next) !== JSON.stringify(profByCrn)) chrome.storage.local.set({ profByCrn: next });
    });
    for (const r of found) {
      const course = courseFor(r.el, heads);
      if (!course) continue;
      const [g, s] = await Promise.all([ask(grades, "course-grades", course), ask(sections, "course-sections", course)]);
      if (chipOf(r.el) || !r.el.isConnected) continue;
      const sec = (s?.sections || []).find((x) => String(x.crn) === r.crn);
      const host = chip(r, course, g?.grades, sec ? sectionView(sec) : null);
      (r.el.tagName === "TR" ? r.el.lastElementChild : r.el).appendChild(host);
    }
  }

  // Your saved sections, green wherever their CRN shows on the page. Matching happens here;
  // nothing about the page leaves the browser.
  let saved = new Map(); // crn -> {kind: "watching" | "recent", course}
  function highlight() {
    if (!saved.size && !document.querySelector("[data-seatcast-saved], [data-seatcast-row]")) return;
    const keep = new Set();
    let heads = null; // course headings, looked up once and only if needed
    let found = null; // the page's section rows, looked up once and only if needed
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
      const crn = n.nodeValue.trim();
      if (!/^\d{5}$/.test(crn) || !saved.has(crn) || n.parentElement.closest("seatcast-chip, #seatcast-ext-tab, textarea, option, script, style, input")) continue;
      const cell = n.parentElement;
      // VT reuses CRN numbers across terms: when the page names the course, it must be the saved one.
      const course = courseFor(cell, heads ||= headings());
      if (course && saved.get(crn).course && course !== saved.get(crn).course) continue;
      const row = cell.closest("tr") || (found ||= rows()).find((r) => r.el.contains(cell))?.el || null;
      if (cell.getAttribute("data-seatcast-saved") !== saved.get(crn).kind) cell.setAttribute("data-seatcast-saved", saved.get(crn).kind);
      keep.add(cell);
      if (row && row !== cell) { if (!row.hasAttribute("data-seatcast-row")) row.setAttribute("data-seatcast-row", ""); keep.add(row); }
    }
    for (const el of document.querySelectorAll("[data-seatcast-saved], [data-seatcast-row]")) {
      if (!keep.has(el)) { el.removeAttribute("data-seatcast-saved"); el.removeAttribute("data-seatcast-row"); }
    }
  }
  function loadSaved() {
    chrome.storage.local.get(["watchingSections", "recentSections"], ({ watchingSections = [], recentSections = [] }) => {
      saved = new Map();
      for (const r of recentSections) saved.set(String(r.crn), { kind: "recent", course: r.course });
      for (const w of watchingSections) saved.set(String(w.crn), { kind: "watching", course: w.course });
      highlight();
    });
  }
  chrome.storage.onChanged.addListener((c, area) => {
    if (area === "local" && (c.watchingSections || c.recentSections)) loadSaved();
  });

  let timer = null;
  const later = () => { clearTimeout(timer); timer = setTimeout(() => { scan(); highlight(); }, 250); };
  chrome.storage.local.get("testOpenShadow", ({ testOpenShadow }) => {
    openShadow = !!testOpenShadow;
    new MutationObserver((list) => {
      // characterData too: a page that reuses a row and only changes its text gets re-checked.
      if (list.some((m) => m.type === "characterData" || [...m.addedNodes].some((n) => n.nodeName !== "SEATCAST-CHIP"))) later();
    }).observe(document.body, { childList: true, characterData: true, subtree: true });
    scan();
    loadSaved();
    globalThis.SeatcastPanel.mountTab({ crnsOnly: true,
      foot: "Seatcast matches your saved CRNs on this page inside your browser. It saves only CRNs with their professor names, in your browser, and sends Seatcast only course codes." });
  });
})();
