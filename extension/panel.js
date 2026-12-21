// The Seatcast tab: course lists and a course's sections, shown on VT's UDC page,
// on Rate My Professors and in the toolbar popup. It shows Seatcast's own data only,
// and never reads the page it sits on beyond its address.
(function () {
  const { courseFromUdcUrl, isUdcUrl, sectionView, sameProfessor, mergeCrns, addRecentSection, courseKey } = globalThis.SeatcastExt;
  const HOKIESPA = "https://hokiespa.vt.edu/";
  const FOOT = "Seatcast shows only its own data here. It never reads or saves this page.";
  const SITE = "https://seatcast.net/";

  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    for (const k of kids) if (k != null) n.append(k);
    return n;
  }

  function isCurrent(item, current) {
    if (!current) return false;
    const [subject, number] = item.course.split(" ");
    return subject === current.subject && (number === current.number || !current.number);
  }

  // onPick(item) is called instead of following the link when given (the popup uses it).
  function buildList(doc, data, currentUrl, onPick) {
    const ok = (i) => i && typeof i.course === "string" && isUdcUrl(i.url);
    const watching = (data.watching || []).filter(ok), recent = (data.recent || []).filter(ok);
    const current = currentUrl ? courseFromUdcUrl(currentUrl) : null;
    let marked = false;
    const row = (item) => {
      const here = !marked && isCurrent(item, current);
      if (here) marked = true;
      const a = h("a", { href: item.url, class: here ? "item here" : "item" },
        h("span", { class: "code" }, item.course), h("span", { class: "title" }, item.title || ""),
        here ? h("span", { class: "badge" }, "On screen") : null);
      if (onPick) a.addEventListener("click", (e) => { e.preventDefault(); onPick(item); });
      return h("li", {}, a);
    };
    const section = (label, items, empty) => [
      h("h3", {}, label),
      items.length ? h("ul", {}, ...items.map(row)) : h("p", { class: "empty" }, empty),
    ];
    const recentOnly = recent.filter((r) => !watching.some((w) => w.course === r.course));
    return h("div", { class: "sc-list" },
      ...section("Watching", watching, "No watches yet. Watch a section on Seatcast."),
      ...section("Recently opened", recentOnly, "Courses you open from Seatcast show up here."));
  }

  // One course's sections from Seatcast: CRN, open/full dot, times, professor, last check.
  // state: {course, title, sections?, error?, professor?}
  // Copy a CRN and keep its section in the "Your CRNs" list.
  // what: "crn" (the default) or "course" (the course name, for VT's search box).
  function copyCrn(item, button, save = true, what = "crn") {
    const text = what === "course" ? item.course : item.crn;
    const label = button?.dataset.label || "Copy";
    const done = (ok) => {
      if (!button) return;
      if (!ok) { // no clipboard access: select the text so the student can copy it
        const crn = what === "course" ? button.parentNode.parentNode.querySelector(".sc-crn-course b") : button.parentNode.querySelector(".crn");
        const range = document.createRange();
        range.selectNodeContents(crn);
        const sel = button.getRootNode().getSelection?.() || window.getSelection();
        sel.removeAllRanges(); sel.addRange(range);
      }
      clearTimeout(button._t);
      if (what === "crn" && button.classList.contains("crn")) { // keep the number on screen (it may be selected)
        button.classList.toggle("copied", ok);
        button.title = ok ? "Copied" : "Press Ctrl+C / ⌘C to copy";
        button._t = setTimeout(() => { button.classList.remove("copied"); button.title = "Copy CRN"; }, 1500);
        return;
      }
      button.textContent = ok ? "Copied" : "Press Ctrl+C / ⌘C";
      button._t = setTimeout(() => { button.textContent = label; }, 1500);
    };
    (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(() => done(true), () => done(false));
    if (save && item.course) chrome.storage.local.get("recentSections", ({ recentSections }) =>
      chrome.storage.local.set({ recentSections: addRecentSection(recentSections, { crn: item.crn, course: item.course,
        title: item.title || "", professor: item.professor || null, at: Date.now() }) }));
  }

  // Your watched and recently clicked sections, ready to copy into HokieSPA's add/drop boxes.
  // live: {crn: sectionView} from Seatcast, when loaded.
  function buildCrns(data, live = {}, { big = false } = {}) {
    const items = mergeCrns(data.watchingSections, data.recentSections);
    const head = h("div", { class: "sc-crnhead" }, h("h3", {}, "Your CRNs"),
      h("a", { class: "sc-spa", href: HOKIESPA, target: "_blank", rel: "noopener" }, "Open HokieSPA ↗"));
    if (!items.length) return h("div", { class: "sc-crns" }, head,
      h("p", { class: "empty" }, "Click a CRN on Seatcast, or watch a section, and it shows up here to copy into HokieSPA."));
    return h("div", { class: `sc-crns${big ? " big" : ""}` }, head, h("ul", {}, ...items.map((it) => {
      const v = live[it.crn];
      // Copy gives the course name, for VT's search box; the CRN number copies the CRN.
      const copy = it.course ? h("button", { type: "button", class: "copy", "data-label": "Copy course", "aria-label": `Copy course name ${it.course}` }, "Copy course") : null;
      copy?.addEventListener("click", () => copyCrn(it, copy, false, "course")); // already in the list
      const crnBtn = h("button", { type: "button", class: "crn crn-btn", "data-label": it.crn, title: "Copy CRN", "aria-label": `Copy CRN ${it.crn}` }, it.crn);
      crnBtn.addEventListener("click", () => copyCrn(it, crnBtn, false));
      const prof = v?.professor || it.professor || data.profByCrn?.[it.crn] || null;
      return h("li", { class: "sc-crn" },
        h("div", { class: "sc-crn-top" }, crnBtn,
          v ? h("span", { class: `pill ${v.dot}` }, h("span", { class: `dot ${v.dot}`, "aria-hidden": "true" }), v.label) : null,
          it.watching ? h("span", { class: "badge" }, "Watching") : null, copy),
        h("p", { class: "sc-crn-course" }, h("b", {}, it.course), it.title ? ` ${it.title}` : ""),
        h("p", { class: `sc-crn-prof${prof ? "" : " muted"}` }, prof ? `Prof. ${prof}` : "Professor not listed by VT yet",
          v?.meetings ? ` · ${v.meetings}` : ""));
    })));
  }

  function buildCourse(state) {
    const views = (state.sections || []).map((s) => sectionView(s));
    const open = views.filter((v) => v.status === "open").length;
    const head = h("div", { class: "sc-chead" },
      h("p", { class: "sc-ccode" }, state.course, state.title ? h("span", { class: "sc-ctitle" }, ` ${state.title}`) : null),
      state.sections ? h("p", { class: "sc-csum" }, `${views.length} section${views.length === 1 ? "" : "s"} · ${open} open`) : null);
    let body;
    if (state.error) body = h("p", { class: "empty" }, "Couldn't reach Seatcast just now.");
    else if (!state.sections) body = h("p", { class: "empty" }, "Loading sections…");
    else if (!views.length) body = h("p", { class: "empty" }, "No sections this term.");
    else body = h("ul", { class: "sc-secs" }, ...views.map((v) => {
      const mine = state.professor && sameProfessor(v.professor, state.professor);
      return h("li", { class: `sc-sec${mine ? " mine" : ""}` },
        h("p", { class: "sc-l1" }, (() => {
          const b = h("button", { type: "button", class: "crn crn-btn", title: "Copy CRN and keep it in Your CRNs" }, v.crn);
          b.addEventListener("click", () => copyCrn({ crn: v.crn, course: state.course, title: state.title, professor: v.professor }, null));
          return b;
        })(),
          h("span", { class: `pill ${v.dot}` }, h("span", { class: `dot ${v.dot}`, "aria-hidden": "true" }), v.label),
          v.checked ? h("span", { class: "ago" }, v.checked) : null),
        v.meetings ? h("p", { class: "sc-l2" }, v.meetings) : null,
        h("p", { class: `sc-l3${v.professor ? "" : " muted"}` }, v.professor ? `Prof. ${v.professor}` : "Professor not listed by VT yet",
          mine ? h("span", { class: "badge" }, " · This professor") : null));
    }));
    const link = h("a", { class: "sc-more", href: `${SITE}?q=${encodeURIComponent(state.course)}`, target: "_blank", rel: "noopener" }, "See on Seatcast ↗");
    return h("div", { class: "sc-course" }, head, body, link);
  }

  const CSS = `
    .sc-list h3, .sc-course .sc-csum { margin: 14px 0 6px; font: 600 11px/1.2 system-ui, sans-serif; letter-spacing: .08em; text-transform: uppercase; color: #5a4249; }
    .sc-list ul, .sc-secs { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
    .sc-list .item { display: grid; grid-template-columns: auto 1fr auto; gap: 2px 8px; align-items: baseline; padding: 8px 10px;
      border: 1px solid #e6d9dd; border-radius: 10px; color: #24121a; text-decoration: none; background: #fff; }
    .sc-list .item:hover, .sc-list .item:focus-visible { border-color: #7a1f3d; outline: none; }
    .sc-list .item.here { background: #fdf0f3; border-color: #7a1f3d; }
    .sc-list .code { font: 700 14px/1.2 system-ui, sans-serif; white-space: nowrap; }
    .sc-list .title { font: 13px/1.3 system-ui, sans-serif; color: #5a4249; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .badge { font: 600 11px/1 system-ui, sans-serif; color: #7a1f3d; }
    .empty { margin: 0; font: 13px/1.4 system-ui, sans-serif; color: #5a4249; }
    .sc-foot { margin: 14px 0 0; padding-top: 10px; border-top: 1px solid #e6d9dd; font: 12px/1.4 system-ui, sans-serif; color: #5a4249; }
    .sc-chead { padding: 2px 0 0; }
    .sc-ccode { margin: 0; font: 800 17px/1.25 system-ui, sans-serif; color: #24121a; }
    .sc-ctitle { font: 400 14px system-ui, sans-serif; color: #5a4249; }
    .sc-course .sc-csum { margin: 4px 0 8px; }
    .sc-sec { padding: 8px 10px; border: 1px solid #e6d9dd; border-radius: 10px; background: #fff; font: 13px/1.35 system-ui, sans-serif; color: #24121a; }
    .sc-sec.mine { border-color: #7a1f3d; background: #fdf0f3; box-shadow: inset 3px 0 0 #7a1f3d; }
    .sc-sec p { margin: 0; }
    .sc-l1 { display: flex; align-items: center; gap: 8px; }
    .crn { font: 700 14px/1 ui-monospace, Menlo, monospace; letter-spacing: .02em; }
    .pill { display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px 2px 6px; border-radius: 999px; font: 600 12px/1.4 system-ui, sans-serif; }
    .pill.green { background: #dcfce7; color: #14532d; } .pill.red { background: #fee2e2; color: #7f1d1d; } .pill.grey { background: #eee7e9; color: #5a4249; }
    .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
    .dot.green { background: #16a34a; box-shadow: 0 0 0 3px rgba(22,163,74,.18); } .dot.red { background: #dc2626; } .dot.grey { background: #9b8a90; }
    .ago { margin-left: auto; font-size: 11px; color: #5a4249; }
    .sc-l2 { margin-top: 3px !important; color: #24121a; }
    .sc-l3 { color: #5a4249; } .muted { color: #8a767c; }
    .crn-btn.copied { color: #1e9e57; text-decoration-color: #1e9e57; }
    .crn-btn { border: 0; background: none; padding: 0; cursor: copy; color: inherit; text-decoration: underline dotted #cbb5bc; text-underline-offset: 3px; }
    .sc-crns { margin-bottom: 6px; }
    .sc-crnhead { display: flex; justify-content: space-between; align-items: baseline; }
    .sc-crnhead h3 { margin: 14px 0 6px; font: 600 11px/1.2 system-ui, sans-serif; letter-spacing: .08em; text-transform: uppercase; color: #5a4249; }
    .sc-spa { font: 600 13px system-ui, sans-serif; color: #7a1f3d; }
    .sc-crns ul { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
    .sc-crn { padding: 8px 10px; border: 1px solid #e6d9dd; border-radius: 10px; background: #fff; font: 13px/1.35 system-ui, sans-serif; color: #24121a; }
    .sc-crn p { margin: 2px 0 0; }
    .sc-crn-top { display: flex; align-items: center; gap: 8px; }
    .sc-crn .crn { font-size: 15px; }
    .sc-crns.big .sc-crn .crn { font-size: 22px; letter-spacing: .04em; }
    .sc-crn .copy { margin-left: auto; padding: 4px 12px; border: 1px solid #7a1f3d; border-radius: 999px; background: #7a1f3d; color: #fff;
      font: 600 12px/1.2 system-ui, sans-serif; cursor: pointer; }
    .sc-crn .copy:hover, .sc-crn .copy:focus-visible { background: #4a1124; outline: none; }
    .sc-crn-course b { font-weight: 700; }
    .sc-crn-prof { color: #5a4249; }
    .sc-more { display: inline-block; margin-top: 8px; font: 600 13px system-ui, sans-serif; color: #7a1f3d; }`;

  const SHELL_CSS = `
    :host { all: initial; position: fixed; right: 0; top: 96px; z-index: 2147483000; }
    .sc-toggle { display: block; writing-mode: vertical-rl; transform: rotate(180deg);
      padding: 12px 7px; border: 0; border-radius: 0 10px 10px 0; background: #4a1124; color: #fdf0f3;
      font: 700 13px/1 system-ui, sans-serif; letter-spacing: .06em; cursor: pointer; box-shadow: 0 4px 14px rgba(36,18,26,.25); }
    .sc-toggle .live { display: inline-block; width: 8px; height: 8px; margin-bottom: 6px; border-radius: 50%; background: #86efac; }
    .sc-panel { position: absolute; right: 34px; top: 0; width: 320px; max-height: min(78vh, 720px); overflow: auto; padding: 12px 14px 14px;
      background: #f8f4f5; border: 1px solid #cbb5bc; border-radius: 14px; box-shadow: 0 10px 30px rgba(36,18,26,.25); }
    .sc-panel[hidden] { display: none; }
    .sc-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;
      font: 800 16px/1.2 system-ui, sans-serif; color: #4a1124; }
    .sc-head a { font: 12px system-ui, sans-serif; color: #7a1f3d; }`;

  // Puts the Seatcast tab on the page. opts.course(data) -> {course, title, professor} or null.
  // opts.crnsOnly: just "Your CRNs" (HokieSPA), opened by default when there are some.
  function mountTab(opts) {
    if (window.top !== window || document.getElementById("seatcast-ext-tab")) return;
    const host = document.createElement("div");
    host.id = "seatcast-ext-tab";
    document.documentElement.appendChild(host);
    // Closed, so the page's own scripts (ads on RMP, say) can't read your CRNs; tests can open it.
    chrome.storage.local.get(["testOpenShadow"], ({ testOpenShadow }) =>
      build(host.attachShadow({ mode: testOpenShadow ? "open" : "closed" }), opts));
  }

  function build(root, opts) {
    root.innerHTML = `<style>${SHELL_CSS}${CSS}</style>
      <button class="sc-toggle" type="button" aria-expanded="false" aria-controls="p"><span class="live" aria-hidden="true"></span>Seatcast</button>
      <div class="sc-panel" id="p" role="region" aria-label="Seatcast" hidden>
        <div class="sc-head">Seatcast <a href="${SITE}" target="_blank" rel="noopener">Open site ↗</a></div>
        <div class="course"></div><div class="crns"></div><div class="lists"></div><p class="sc-foot"></p>
      </div>`;
    root.querySelector(".sc-foot").textContent = opts.foot || FOOT;
    const toggle = root.querySelector(".sc-toggle"), panel = root.querySelector(".sc-panel");
    let course = null, data = {};
    const sections = {}; // course -> {at, sections} | {at, error} | {at} while loading
    const live = () => {
      const out = {};
      for (const v of Object.values(sections)) for (const s of v.sections || []) out[String(s.crn)] = sectionView(s);
      return out;
    };
    const draw = () => {
      root.querySelector(".course").replaceChildren(...(course ? [buildCourse({ ...course, ...sections[course.course] })] : []));
      root.querySelector(".crns").replaceChildren(buildCrns(data, live(), { big: !!opts.crnsOnly }));
      root.querySelector(".lists").replaceChildren(...(opts.crnsOnly ? [] : [buildList(document, data, opts.currentUrl || location.href)]));
    };
    const ensure = (key) => {
      const have = sections[key];
      // Fresh for 2 minutes; after a failure, wait a minute before asking again.
      if (!key || (have && Date.now() - have.at < (have.error ? 60000 : 120000))) return;
      sections[key] = { ...(have?.sections ? { sections: have.sections } : {}), at: Date.now() };
      chrome.runtime.sendMessage({ type: "course-sections", course: key }, (r) => {
        sections[key] = !chrome.runtime.lastError && r?.ok ? { sections: r.sections, at: Date.now() } : { error: true, at: Date.now() };
        draw();
      });
    };
    const load = () => {
      if (panel.hidden) return;
      if (course) ensure(course.course);
      for (const it of mergeCrns(data.watchingSections, data.recentSections)) ensure(courseKey(it.course));
      draw();
    };
    const setOpen = (open, remember) => {
      panel.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
      if (remember && opts.crnsOnly) chrome.storage.local.set({ spaTabOpen: open });
      load();
    };
    toggle.addEventListener("click", () => setOpen(panel.hidden, true));
    let first = true;
    const render = () => chrome.storage.local.get(["watching", "recent", "context", "watchingSections", "recentSections", "spaTabOpen", "profByCrn"], (d) => {
      data = d;
      course = opts.course ? opts.course(d) : null;
      // On HokieSPA it opens by itself when you have CRNs, unless you closed it last time.
      if (first && opts.crnsOnly && d.spaTabOpen !== false && mergeCrns(d.watchingSections, d.recentSections).length) { first = false; return setOpen(true, false); }
      first = false;
      draw();
      load();
    });
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && Object.keys(changes).some((k) => k !== "spaTabOpen" && k !== "testOpenShadow")) render();
    });
    render();
  }

  globalThis.SeatcastPanel = { buildList, buildCourse, buildCrns, mountTab, CSS, FOOT };
})();
