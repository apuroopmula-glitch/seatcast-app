// On the Seatcast site: a "Grades tab" button on each course heading and watch ticket,
// and a local list of the courses you're watching. Reads only the page's own text and links.
(function () {
  const { udcUrl, isUdcUrl, addRecent, addRecentSection } = globalThis.SeatcastExt;
  // Starts as "none": the page draws watches a moment after loading, and a page with no device
  // shows none, so an empty list only replaces a saved one after this page showed some.
  let lastWatching = "[]", lastSections = "[]";

  function open(item) {
    chrome.storage.local.get("recent", ({ recent }) => {
      chrome.storage.local.set({ recent: addRecent(recent, item) });
    });
    const screen = { left: window.screen.availLeft || 0, top: window.screen.availTop || 0, width: window.screen.availWidth, height: window.screen.availHeight };
    chrome.runtime.sendMessage({ type: "open-grades", url: item.url, screen }).catch(() => {});
  }

  function button(item) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "sc-ext-btn";
    b.textContent = "Grades tab";
    b.dataset.course = item.course;
    b.dataset.title = item.title || "";
    b.setAttribute("aria-label", `Open ${item.course} grades on VT's page in a side window`);
    b.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); open(item); });
    return b;
  }

  const text = (root, sel) => (root.querySelector(sel)?.textContent || "").trim();

  function scan() {
    for (const li of document.querySelectorAll("li.course-head")) {
      const link = li.querySelector("a.udc-link");
      if (!link || !isUdcUrl(link.href) || li.querySelector(".sc-ext-btn")) continue;
      li.appendChild(button({ course: text(li, ".course-code"), title: text(li, ".course-title"), url: link.href }));
    }
    const watching = [], sections = [];
    for (const li of document.querySelectorAll("li.ticket")) {
      const course = text(li, ".ticket-course"), title = text(li, ".ticket-title");
      const url = udcUrl(course, title);
      if (!url) continue;
      if (!watching.some((w) => w.course === course)) watching.push({ course, title, url });
      const crn = text(li, ".ticket-number").match(/\d{5}/)?.[0];
      if (crn && !sections.some((s) => s.crn === crn)) sections.push({ crn, course, title, professor: null });
      if (!li.querySelector(".sc-ext-btn")) (li.querySelector(".ticket-foot") || li).appendChild(button({ course, title, url }));
    }
    const key = JSON.stringify(watching);
    if (key !== lastWatching && document.getElementById("ticket-list")) {
      lastWatching = key;
      chrome.storage.local.set({ watching });
    }
    const skey = JSON.stringify(sections);
    if (skey !== lastSections && document.getElementById("ticket-list")) {
      lastSections = skey;
      chrome.storage.local.set({ watchingSections: sections });
    }
  }

  // Remember which course (and professor) you left Seatcast from, so the tab on the next page knows.
  function courseHeadFor(node) {
    const inHead = node.closest("li.course-head"); // links inside a course heading (the grade panel)
    if (inHead) return inHead;
    let li = node.closest("li");
    while (li && !li.classList.contains("course-head")) li = li.previousElementSibling;
    return li;
  }
  // A section's CRN or Register link: keep the section for the "Your CRNs" list. Clicking the CRN also copies it.
  function sectionFrom(row) {
    const crn = text(row, ".row-crn").match(/\d{5}/)?.[0];
    const head = courseHeadFor(row);
    if (!crn || !head) return null;
    const prof = (row.querySelector(".row-prof p")?.textContent || "").match(/^Prof\. (.+?)(?: · |$)/)?.[1] || null;
    return { crn, course: text(head, ".course-code"), title: text(head, ".course-title"), professor: prof, at: Date.now() };
  }
  function toast(msg) {
    let t = document.getElementById("sc-ext-toast");
    if (!t) { t = document.createElement("div"); t.id = "sc-ext-toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(t._h);
    t._h = setTimeout(() => t.classList.remove("show"), 1800);
  }
  document.addEventListener("click", (e) => {
    const row = e.target.closest?.("li.row");
    if (!row) return;
    const onCrn = e.target.closest(".row-crn");
    const onRegister = e.target.closest("a")?.href?.startsWith("https://hokiespa.vt.edu");
    if (!onCrn && !onRegister) return;
    const s = sectionFrom(row);
    if (!s) return;
    chrome.storage.local.get("recentSections", ({ recentSections }) =>
      chrome.storage.local.set({ recentSections: addRecentSection(recentSections, s) }));
    if (onCrn) (navigator.clipboard ? navigator.clipboard.writeText(s.crn) : Promise.reject())
      .then(() => toast(`Copied CRN ${s.crn} · saved to your Seatcast tab`), () => toast(`Saved CRN ${s.crn} to your Seatcast tab`));
  }, true);

  const remember = (e) => {
    if (e.type === "auxclick" && e.button !== 1) return;
    const el = e.target.closest?.("a, .sc-ext-btn");
    if (!el) return;
    let host = "";
    try { host = el.href ? new URL(el.href).host : ""; } catch { /* not a link */ }
    if (!el.classList.contains("sc-ext-btn") && host !== "udc.vt.edu" && host !== "www.ratemyprofessors.com") return;
    const head = el.dataset.course ? null : courseHeadFor(el);
    const course = el.dataset.course || (head && text(head, ".course-code"));
    if (!course) return;
    const title = el.dataset.course ? el.dataset.title : text(head, ".course-title");
    const professor = (el.getAttribute("aria-label") || "").match(/^See (.+) on Rate My Professors/)?.[1] || null;
    chrome.storage.local.set({ context: { course, title, professor, at: Date.now() } });
  };
  document.addEventListener("click", remember, true);
  document.addEventListener("auxclick", remember, true); // middle-click opens a new tab without a click event

  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; scan(); });
  }).observe(document.body, { childList: true, subtree: true });
  scan();
})();
