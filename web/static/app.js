// Seatcast page: search, alerts on and off, watches ("tickets"). The schedule page is in schedule.js, its
// rules in plan.js. Every API string goes in with textContent, never as HTML.
"use strict";

const KEY = "seatcast-device-key";
const EMAIL_KEY = "seatcast-email-key";
const HOKIESPA = "https://hokiespa.vt.edu/";
const DENIED = "Notifications are blocked for this site. Turn them on in Settings, then try again.";

const $ = (id) => document.getElementById(id);
const state = { config: null, watches: [], email: null, codeFor: null, pending: null, lastResults: null, lastQuery: "" };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children) if (c !== null && c !== undefined) node.append(c);
  return node;
}

function stored(name) { try { return localStorage.getItem(name); } catch { return null; } }
function store(name, k) { try { k ? localStorage.setItem(name, k) : localStorage.removeItem(name); } catch { /* private mode */ } }
const deviceKey = () => stored(KEY);
const setDeviceKey = (k) => store(KEY, k);
const emailKey = () => stored(EMAIL_KEY);
const setEmailKey = (k) => store(EMAIL_KEY, k);

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  const key = deviceKey();
  if (key) headers["X-Device-Key"] = key;
  if (emailKey()) headers["X-Email-Key"] = emailKey();
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch(path, { ...options, headers, body: options.body === undefined ? undefined : JSON.stringify(options.body) });
  } catch {
    return { ok: false, status: 0, data: { error: "Can't reach Seatcast. Check your connection and try again." } };
  }
  let data = null;
  if (res.status !== 204) { try { data = await res.json(); } catch { data = null; } }
  if (!res.ok && !(data && data.error)) data = { error: "Something went wrong. Try again." };
  return { ok: res.ok, status: res.status, data };
}

function announce(text) { $("announce").textContent = ""; requestAnimationFrame(() => { $("announce").textContent = text; }); }

function ago(iso) {
  if (!iso) return "not checked yet";
  const mins = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "checked just now";
  if (mins < 60) return `checked ${mins} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 24 ? `checked ${hours} hr ago` : `checked ${Math.round(hours / 24)} days ago`;
}

// ------------------------------------------------------------------ alerts

function isIOS() {
  return /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
}
function isStandalone() {
  return navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
}
function pushSupported() { return "serviceWorker" in navigator && "PushManager" in window && "Notification" in window; }

function anyChannel() { return Boolean(deviceKey() || emailKey()); }

function showPanel(message) {
  $("alerts-message").textContent = message || "";
  renderAlerts();
  $("alerts-panel").hidden = false;
  $("alerts-toggle").setAttribute("aria-expanded", "true");
  $("alerts-panel").scrollIntoView({ block: "nearest", behavior: reduced() ? "auto" : "smooth" });
}

function openPanel(message) {
  showPanel(message);
  $("panel-title").focus({ preventScroll: true });
}

function closePanel() {
  state.pending = null;
  $("alerts-panel").hidden = true;
  $("ios-steps").hidden = true;
  $("alerts-toggle").setAttribute("aria-expanded", "false");
}

function renderAlerts() {
  const btn = $("alerts-toggle");
  const push = Boolean(state.config && state.config.vapid_public_key);
  const email = Boolean(state.config && state.config.email);
  btn.hidden = false;
  btn.classList.toggle("is-on", anyChannel());
  btn.querySelector(".alerts-label").textContent = anyChannel() ? "Alerts on" : "Turn on alerts";
  btn.disabled = !anyChannel() && !push && !email;
  if (btn.disabled) btn.title = "Alerts aren't set up on this server yet.";
  else btn.removeAttribute("title");

  $("push-channel").hidden = !push && !deviceKey();
  $("push-button").textContent = deviceKey() ? "Turn off" : "Turn on";
  $("push-button").setAttribute("aria-label", `Turn ${deviceKey() ? "off" : "on"} notifications on this device`);
  $("push-note").textContent = deviceKey() ? "On." : "Pops up on this phone or computer.";

  const on = Boolean(emailKey());
  $("email-channel").hidden = !email && !on;
  $("email-off").hidden = !on;
  $("email-form").hidden = on || Boolean(state.codeFor);
  $("code-form").hidden = on || !state.codeFor;
  $("email-note").textContent = on ? (state.email ? `On, to ${state.email}.` : "On.")
    : state.codeFor ? `We sent a code to ${state.codeFor}. It works for 10 minutes. If you don't see it, check spam.`
    : "Works on any phone or computer. We'll send a code to check it's yours.";
}

// A way to get alerts was just turned on: fetch the shared watches, then finish the Watch tap that opened the panel.
async function channelOn(message, notCopied) {
  const section = state.pending;
  const note = !notCopied ? "" : notCopied === 1 ? "1 section wasn't copied: the limit is 10."
    : `${notCopied} sections weren't copied: the limit is 10.`;
  await loadWatches();
  if (section) {
    closePanel();
    const added = await addWatch(section);
    if (note) showPanel(added ? note : `${note} ${$("alerts-message").textContent}`);
    if (added) showTicket(section.crn);
  } else {
    showPanel(note ? `${message} ${note}` : message);
    rerenderResults();
  }
}

function b64ToBytes(b64) {
  const pad = "=".repeat((4 - (b64.length % 4)) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

// Turn alerts on. Returns true when this device now has a key.
async function turnOn() {
  if (deviceKey()) return true;
  if (isIOS() && !isStandalone()) { showPanel(""); $("ios-steps").hidden = false; return false; }
  if (!pushSupported()) { showPanel("This browser can't show notifications. Try Chrome, Edge, Firefox or Safari, or use email."); return false; }
  if (!state.config || !state.config.vapid_public_key) { showPanel("Alerts aren't set up on this server yet."); return false; }
  const btn = $("push-button");
  btn.setAttribute("aria-busy", "true");
  try {
    const permission = await Notification.requestPermission();
    if (permission !== "granted") { showPanel(DENIED); return false; }
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) {
      sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(state.config.vapid_public_key) });
    }
    const r = await api("/api/devices", { method: "POST", body: sub.toJSON() });
    if (!r.ok) { showPanel(r.data.error); return false; }
    setDeviceKey(r.data.device_key);
    await channelOn("Notifications are on. Watch a full section to get a ticket.", r.data.not_copied);
    return true;
  } catch (e) {
    showPanel(Notification.permission === "denied" ? DENIED : "Couldn't turn on alerts. Try again.");
    return false;
  } finally {
    btn.removeAttribute("aria-busy");
    renderAlerts();
  }
}

async function turnOff() {
  const ok = window.confirm(emailKey() ? "Turn off notifications on this device? Email alerts stay on."
    : "Turn off notifications? This stops every watch on this device.");
  if (!ok) return;
  const r = await api("/api/devices/me", { method: "DELETE" });
  if (!r.ok && r.status !== 401) {  // 401: the server already forgot this device
    showPanel("Couldn't turn off alerts. Check your connection and try again.");
    return;
  }
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    const sub = reg && (await reg.pushManager.getSubscription());
    if (sub) await sub.unsubscribe();
  } catch { /* nothing more to undo */ }
  setDeviceKey(null);
  await loadWatches();
  rerenderResults();
  showPanel("Notifications are off.");
}

// ------------------------------------------------------------------ email

function emailError(text, input) {
  const err = $("email-error");
  err.textContent = text || "";
  err.hidden = !text;
  for (const id of ["email", "code"]) $(id).removeAttribute("aria-invalid");
  if (text && input) { input.setAttribute("aria-invalid", "true"); input.focus(); }
}

async function submitting(form, work) {
  const btn = form.querySelector("[type=submit]");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  try { await work(); } finally { btn.disabled = false; btn.removeAttribute("aria-busy"); }
}

function sendCode(event) {
  event.preventDefault();
  submitting($("email-form"), async () => {
    emailError("");
    const email = $("email").value.trim();
    const r = await api("/api/email", { method: "POST", body: { email } });
    if (!r.ok) { emailError(r.data.error, $("email")); return; }
    state.codeFor = email;
    $("code").value = "";
    renderAlerts();
    $("code").focus();
  });
}

function confirmCode(event) {
  event.preventDefault();
  submitting($("code-form"), async () => {
    emailError("");
    const r = await api("/api/email/confirm", { method: "POST", body: { email: state.codeFor, code: $("code").value } });
    if (!r.ok) { emailError(r.data.error, $("code")); return; }
    setEmailKey(r.data.email_key);
    state.email = r.data.email;
    state.codeFor = null;
    await channelOn(`Email alerts are on for ${r.data.email}. Watch a full section to get a ticket.`, r.data.not_copied);
  });
}

function anotherAddress() {
  state.codeFor = null;
  emailError("");
  renderAlerts();
  $("email").focus();
}

async function emailOff() {
  if (!window.confirm("Turn off email alerts? This deletes your address from Seatcast, on every device.")) return;
  const r = await api("/api/email/me", { method: "DELETE" });
  if (!r.ok && r.status !== 401) { showPanel(r.data.error); return; }  // 401: already forgotten
  setEmailKey(null);
  state.email = null;
  await loadWatches();
  rerenderResults();
  showPanel("Email alerts are off, and your address is deleted.");
}

// ------------------------------------------------------------------ watches

// What the server says this browser still has: a channel can end elsewhere, for example from an email's stop link.
function applyChannels(channels) {
  state.email = channels.email;
  if (!channels.push) setDeviceKey(null);
  if (!channels.email) setEmailKey(null);
}

async function loadWatches() {
  if (!anyChannel()) { state.watches = []; renderAlerts(); renderTickets(); return; }
  const r = await api("/api/watches");
  if (r.status === 401) forgetChannels();
  else if (r.ok) {
    state.watches = r.data.watches;
    applyChannels(r.data.channels);
  }
  renderAlerts();
  renderTickets();
}

function forgetChannels() {
  setDeviceKey(null);
  setEmailKey(null);
  state.email = null;
  state.watches = [];
}

function ticket(w) {
  const open = w.status === "open";
  const stop = el("button", { type: "button", class: "stop", text: "Stop", "aria-label": `Stop watching CRN ${w.crn}` });
  stop.addEventListener("click", () => stopWatch(w));
  return el("li", { class: `ticket${open ? " is-open" : ""}`, "data-watch": w.id },
    el("p", { class: "ticket-number num" }, el("span", { class: "sr-only", text: "CRN " }), w.crn),
    el("p", { class: "ticket-course", text: w.course || "Section" }),
    el("p", { class: "ticket-title", text: w.title || "" }),
    el("div", { class: "ticket-foot" },
      el("span", { class: "ticket-status" }, el("span", { class: "dot", "aria-hidden": "true" }), open ? "Now open" : "Waiting"),
      open ? el("a", { class: "register", href: HOKIESPA, rel: "noopener", text: "Register" }) : null,
      stop));
}

function renderTickets(newId) {
  const list = $("ticket-list");
  list.replaceChildren(...state.watches.map((w) => ticket(w)));
  $("tickets").hidden = state.watches.length === 0;
  if (state.watches.length) {
    const left = 10 - state.watches.length;
    const until = state.watches[0].expires.replace(/, \d{4}$/, "");
    $("tickets-hint").textContent = left > 0 ? `Watching until ${until}, the last day to add. ${left} more allowed.` : "That's the limit of 10. Stop one to watch another.";
  }
  watchesChanged();
}

function watch(section) {
  if (anyChannel()) return addWatch(section);
  state.pending = section;
  openPanel(`Pick one or both. We'll then watch CRN ${section.crn} for you.`);
}

// Returns true when the section is now watched.
async function addWatch(section) {
  const button = [...document.querySelectorAll(`.button.pull[data-crn="${CSS.escape(section.crn)}"]`)].find((b) => b.offsetParent);
  if (button) { button.setAttribute("aria-busy", "true"); button.disabled = true; }
  try {
    const r = await api("/api/watches", { method: "POST", body: { crn: section.crn } });
    if (r.status === 401) { forgetChannels(); state.pending = section; openPanel("Alerts were turned off here. Turn them on again."); return false; }
    if (!r.ok) { showPanel(r.data.error); return false; }
    applyChannels(r.data.channels);
    renderAlerts();
    const from = button && button.getBoundingClientRect();
    state.watches = [r.data.watch, ...state.watches.filter((w) => w.crn !== r.data.watch.crn)];
    renderTickets(r.data.watch.id);
    if (from) flyIn(r.data.watch.id, from);
    announce(`Watching CRN ${section.crn}. We'll tell you when it opens.`);
    return true;
  } finally {
    if (button) { button.removeAttribute("aria-busy"); button.disabled = false; }
    rerenderResults();
  }
}

const reduced = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// The one authored motion: the ticket travels from the Watch tab into "Your tickets".
function flyIn(id, from) {
  const node = document.querySelector(`.ticket[data-watch="${CSS.escape(String(id))}"]`);
  if (!node || !node.animate || reduced()) return;
  const to = node.getBoundingClientRect();
  const dx = from.left + from.width / 2 - (to.left + to.width / 2);
  const dy = from.top + from.height / 2 - (to.top + to.height / 2);
  node.animate([
    { transform: `translate(${dx}px, ${dy}px) scale(0.45) rotate(-6deg)`, opacity: 0.4 },
    { transform: "none", opacity: 1 },
  ], { duration: 560, easing: "cubic-bezier(0.16, 1, 0.3, 1)" });
}

function showTicket(crn) {
  if (onSchedule()) { showWatch(crn); return; }
  const w = state.watches.find((x) => x.crn === crn);
  const node = w && document.querySelector(`.ticket[data-watch="${CSS.escape(String(w.id))}"]`);
  if (!node) return;
  node.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "center", inline: "nearest" });
  node.querySelector(".stop").focus({ preventScroll: true });
}

async function stopWatch(w) {
  const r = await api(`/api/watches/${encodeURIComponent(w.id)}`, { method: "DELETE" });
  if (r.status === 401 || r.status === 404) {  // alerts or this watch ended elsewhere: show what's left
    await loadWatches();
    rerenderResults();
    announce(state.watches.some((x) => x.crn === w.crn) ? "Your tickets were out of date. Try again." : `Stopped watching CRN ${w.crn}.`);
    return;
  }
  if (!r.ok) { showPanel(r.data.error); return; }
  state.watches = state.watches.filter((x) => x.id !== w.id);
  renderTickets();
  rerenderResults();
  announce(`Stopped watching CRN ${w.crn}.`);
}

// ------------------------------------------------------------------ charts (history and grades)
// SVG is built with presentation attributes, never style attributes: the CSP has no 'unsafe-inline'.

const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  for (const c of children) if (c) node.append(c);
  return node;
}

const ET = "America/New_York";
function when(iso, withTime = true) {
  const opts = withTime ? { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: ET }
                        : { month: "short", day: "numeric", timeZone: ET };
  return new Date(iso).toLocaleString("en-US", opts);
}
function duration(secs) {
  const mins = Math.round(secs / 60);
  if (mins < 60) return `${mins} min`;
  const hrs = Math.floor(mins / 60), m = mins % 60;
  if (hrs < 24) return m ? `${hrs} hr ${m} min` : `${hrs} hr`;
  const days = Math.floor(hrs / 24), h = hrs % 24;
  return h ? `${days} day${days === 1 ? "" : "s"} ${h} hr` : `${days} day${days === 1 ? "" : "s"}`;
}

// A toggle button plus the panel it opens. load(panel) fills the panel and returns true once it
// worked; after anything else the next opening loads again.
function disclosure(label, id, load, extraClass = "") {
  const panel = el("div", { class: `detail ${extraClass}`, id, hidden: true, role: "region",
                            "aria-labelledby": `${id}-btn`, "aria-live": "polite" });
  const btn = el("button", { type: "button", class: "more", id: `${id}-btn`, "aria-expanded": "false", "aria-controls": id, text: label });
  let state = "idle";  // idle, loading, done
  btn.addEventListener("click", async () => {
    const open = btn.getAttribute("aria-expanded") !== "true";
    btn.setAttribute("aria-expanded", String(open));
    panel.hidden = !open;
    if (open && state === "idle") {
      state = "loading";
      panel.replaceChildren(el("p", { class: "detail-note", text: "Loading…" }));
      panel.setAttribute("aria-busy", "true");
      let ok = false;
      try { ok = await load(panel); }
      catch { panel.replaceChildren(el("p", { class: "detail-note", text: "Couldn't load this. Close and open it to try again." })); }
      finally { panel.removeAttribute("aria-busy"); state = ok ? "done" : "idle"; }
    }
  });
  return [btn, panel];
}

function historyParts(s) {
  if (s.status === "held" || s.status === "unknown") return [];
  return disclosure("Open/full history", `history-${s.crn}`, (p) => loadHistory(s, p), "row-detail");
}

// A row's disclosures: their buttons share one line, and each panel opens full width below it.
function moreParts(s) {
  const pairs = [historyParts(s), othersParts(s)].filter((pair) => pair.length);
  return pairs.length ? [el("div", { class: "row-more" }, ...pairs.map(([btn]) => btn)), ...pairs.map(([, panel]) => panel)] : [];
}

async function loadHistory(s, panel) {
  const r = await api(`/api/sections/${encodeURIComponent(s.crn)}/history`);
  if (!r.ok) { panel.replaceChildren(el("p", { class: "detail-note", text: r.data.error })); return false; }
  const h = r.data;
  if (!h.periods.length) { panel.replaceChildren(el("p", { class: "detail-note", text: "No history yet." })); return true; }
  const t0 = new Date(h.periods[0].start).getTime();
  const t1 = new Date(h.periods[h.periods.length - 1].end).getTime();
  const span = Math.max(1, t1 - t0);
  const x = (iso) => ((new Date(iso).getTime() - t0) / span) * 1000;
  const chart = svg("svg", { viewBox: "0 0 1000 28", preserveAspectRatio: "none", class: "strip", "aria-hidden": "true", focusable: "false" });
  for (const p of h.periods) {
    const x0 = x(p.start), w = Math.max(1.5, x(p.end) - x0);
    chart.append(svg("rect", { x: x0, y: 0, width: w, height: 28, class: `seg ${p.status}` }));
  }
  // a hairline at each Eastern midnight, so days can be counted (DST-safe: found hour by hour)
  if (t1 - t0 < 60 * 86400000) {
    const hourET = new Intl.DateTimeFormat("en-US", { timeZone: ET, hour: "numeric", hourCycle: "h23" });
    for (let t = Math.ceil(t0 / 3600000) * 3600000; t < t1; t += 3600000) {
      if (parseInt(hourET.format(new Date(t)), 10) % 24 === 0) {
        const dx = ((t - t0) / span) * 1000;
        chart.append(svg("line", { x1: dx, x2: dx, y1: 0, y2: 28, class: "tick" }));
      }
    }
  }
  const st = h.stats;
  const share = st.open_share === null ? "–" : `${Math.round(st.open_share * 100)}%`;
  const ended = h.status === "removed" ? "dropped from the Timetable" : "now";
  const changes = h.changes.slice(0, 6).map((c) => el("li", {},
    el("span", { class: `status ${c.status === "removed" ? "unknown" : c.status}` }, el("span", { class: "dot", "aria-hidden": "true" }),
      c.status === "open" ? "Opened" : c.status === "full" ? "Filled" : "Dropped"),
    " ", el("span", { class: "num", text: c.prev_ts ? `between ${when(c.prev_ts)} and ${when(c.ts)}` : `${when(c.ts)} (first seen)` })));
  panel.replaceChildren(
    el("div", { class: "strip-wrap" }, chart,
      el("p", { class: "strip-axis num" }, el("span", { text: when(h.periods[0].start, false) }), el("span", { text: ended }))),
    el("p", { class: "strip-key" },
      el("span", { class: "key open", text: "Open" }), el("span", { class: "key full", text: "Full" })),
    el("dl", { class: "facts" },
      el("div", {}, el("dt", { text: "Reopened" }), el("dd", { class: "num", text: `${st.reopened} time${st.reopened === 1 ? "" : "s"}` })),
      el("div", {}, el("dt", { text: "Open in total" }), el("dd", { class: "num", text: duration(st.open_seconds) })),
      el("div", {}, el("dt", { text: "Longest open" }), el("dd", { class: "num", text: st.longest_open_seconds ? duration(st.longest_open_seconds) : "–" })),
      el("div", {}, el("dt", { text: "Share of time open" }), el("dd", { class: "num", text: share }))),
    el("h3", { class: "detail-head", text: "Recent changes" }),
    el("ul", { class: "changes" }, ...changes),
    el("p", { class: "detail-note", text: `Tracked since ${when(h.tracked_since)} Eastern. Seatcast checks about every 10 minutes, so each change happened somewhere in the window shown.` }));
  return true;
}

// Other open sections of a full section's class, on a CRN search only: a course search already lists them
// below. Only a CRN search finds a section without the rest of its class. Older servers don't send other_open.
function othersParts(s) {
  const n = s.other_open;
  if (!(n > 0) || state.lastResults.sections.length > 1) return [];
  return disclosure(`${n} other open section${n === 1 ? "" : "s"}`, `others-${s.crn}`, (p) => loadOthers(s, p), "row-detail");
}

// Never returns true: which seats are open goes stale quickly, so every opening asks again.
async function loadOthers(s, panel) {
  const r = await api(`/api/sections/${encodeURIComponent(s.crn)}/alternatives`);
  if (!r.ok) { panel.replaceChildren(el("p", { class: "detail-note", text: r.data.error })); return false; }
  const { sections, overlapping, compared } = r.data;
  if (!sections.length && !overlapping.length) {
    panel.replaceChildren(el("p", { class: "others-note", text: "No other section is open right now." }));
    return false;
  }
  const plan = mine(), clashing = [], free = [];  // the server compared them with the watched sections only
  for (const o of sections) {
    const fit = Plan.fit({ ...o, course: s.course, title: s.title, type: s.type }, plan);
    clashing.push(...fit.clashes);
    if (!fit.clashes.length) free.push({ ...o, times_unclear: o.times_unclear || (plan.length > 0 && fit.state === "unclear") });
  }
  const n = sections.length - free.length, watched = `${compared} section${compared === 1 ? "" : "s"} you're watching`;
  panel.replaceChildren(
    ...(free.length ? [el("ul", { class: "others" }, ...free.map((o) => otherSection(o, compared || plan.length)))] : []),
    ...(n ? [el("p", { class: "others-note num", text: overlapText(n, free.length > 0, `${names(clashing)} on your schedule.`) })] : []),
    ...(overlapping.length ? [el("p", { class: "others-note num", text: overlapText(overlapping.length, free.length + n > 0, watchedText(overlapping)) })] : []),
    el("p", { class: "detail-note", text: !ready() ? "Your schedule couldn't be loaded, so times weren't checked against it."
      : plan.length ? `Times were checked against your schedule${compared ? ` and ${watched}` : ""}.`
      : `${compared ? `Times were checked against ${watched}. ` : ""}Add your classes to your schedule, and Seatcast leaves out the ones that overlap.` }));
  return false;
}

function otherSection(o, compared) {
  return el("li", {},
    el("div", { class: "row-main" },
      el("p", { class: "row-head" },
        el("span", { class: "row-crn num" }, el("span", { class: "sr-only", text: "CRN " }), o.crn),
        el("span", { class: "status open" }, el("span", { class: "dot", "aria-hidden": "true" }), LABELS.open),
        el("span", { class: "checked", text: ago(o.checked) })),
      ...meetingLines(o.meetings).map((line) => el("p", { class: "row-when num", text: line })),
      o.times_unclear ? el("p", { class: "row-meta" }, el("strong", { text: "Check the times." }),
        compared ? " Seatcast couldn't tell if this one overlaps your other sections." : " Seatcast couldn't read all of them.") : null,
      o.modality && o.modality !== "N/A" ? el("p", { class: "row-meta", text: o.modality }) : null,
      o.instructor ? el("p", { class: "row-prof" }, `Prof. ${o.instructor}`,
        o.rmp_url ? " · " : null, o.rmp_url ? rmpLink(o.instructor, o.rmp_url) : null) : null),
    registerLink(o.crn));
}

// "1 more is open but overlaps CMDA 3605 (CRN 20000), which you're watching."
function overlapText(n, listed, which) {
  if (listed) return `${n} more ${n === 1 ? "is open but overlaps" : "are open but overlap"} ${which}`;
  return `${n} other open section${n === 1 ? " overlaps" : "s overlap"} ${which}`;
}

function watchedText(overlapping) {
  const named = [...new Map(overlapping.flatMap((o) => o.with).map((w) => [w.crn, `${w.course} (CRN ${w.crn})`])).values()];
  return named.length === 1 ? `${named[0]}, which you're watching.` : `sections you're watching: ${named.join(", ")}.`;
}

// VT's own grade page for the course (University Data Commons), opened already filtered to it.
function udcLink(s) {
  if (!s.udc_url) return null;
  const link = el("a", { class: "udc-link", href: s.udc_url, target: "_blank", rel: "noopener noreferrer", text: "Grades on VT's UDC ↗" });
  link.setAttribute("aria-label", `See ${s.course} grades on Virginia Tech's University Data Commons (opens in a new tab)`);
  return link;
}

function gradesParts(course) {
  const id = `grades-${course.replace(/\W+/g, "-")}`;
  const [btn, panel] = disclosure("Grade history", id, (p) => loadGrades(course, p), "course-detail");
  return [btn, panel];
}

const LETTERS = ["A", "B", "C", "D", "F"];

function bar(fraction, cls) {
  return svg("svg", { viewBox: "0 0 100 10", preserveAspectRatio: "none", class: "bar", "aria-hidden": "true", focusable: "false" },
    svg("rect", { x: 0, y: 0, width: 100, height: 10, class: "bar-bg" }),
    svg("rect", { x: 0, y: 0, width: Math.max(0, Math.min(1, fraction)) * 100, height: 10, class: cls }));
}

function distBar(dist) {
  const chart = svg("svg", { viewBox: "0 0 100 10", preserveAspectRatio: "none", class: "dist", "aria-hidden": "true", focusable: "false" });
  let at = 0;
  for (const g of LETTERS) {
    const w = dist[g] || 0;
    if (w > 0) chart.append(svg("rect", { x: at, y: 0, width: w, height: 10, class: `g-${g}` }));
    at += w;
  }
  return chart;
}

// A text version of an A-F bar (the bar itself is aria-hidden).
function distText(dist) {
  return LETTERS.map((L) => `${L} ${Math.round(dist[L] || 0)}%`);
}

const gpa = (v) => (v === null || v === undefined ? "–" : v.toFixed(2));

function rmpLink(name, url) {
  const link = el("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: "Rate My Professors ↗" });
  link.setAttribute("aria-label", `See ${name} on Rate My Professors (opens in a new tab)`);
  return link;
}

async function loadGrades(course, panel) {
  const r = await api(`/api/courses/${encodeURIComponent(course)}/grades`);
  if (!r.ok) { panel.replaceChildren(el("p", { class: "detail-note", text: r.data.error })); return false; }
  const g = r.data;
  if (!g.terms.length) {
    panel.replaceChildren(el("p", { class: "detail-note", text: `No grade data for ${course} yet.` }));
    return true;
  }
  const fmt = new Intl.NumberFormat("en-US");
  const o = g.overall;
  const legend = el("ul", { class: "legend" }, ...LETTERS.map((L) =>
    el("li", {}, el("span", { class: `swatch g-${L}`, "aria-hidden": "true" }), `${L} `, el("span", { class: "num", text: `${Math.round((o.dist || {})[L] || 0)}%` }))));
  const terms = el("table", { class: "gpa-table" },
    el("caption", { class: "sr-only", text: `Average GPA by term for ${course}` }),
    el("thead", {}, el("tr", {}, el("th", { scope: "col", text: "Term" }), el("th", { scope: "col", text: "Average GPA" }), el("th", { scope: "col", class: "n", text: "Students" }))),
    el("tbody", {}));
  const newest = g.terms.slice().reverse();
  const termRow = (t) => el("tr", {},
    el("th", { scope: "row", text: t.label }),
    el("td", {}, el("span", { class: "gpa-cell" }, bar((t.gpa || 0) / 4, "bar-fill"), el("span", { class: "num", text: gpa(t.gpa) }))),
    el("td", { class: "n num", text: fmt.format(t.graded) }));
  const SHOWN = 10;
  terms.tBodies[0].append(...newest.slice(0, SHOWN).map(termRow));
  let more = null;
  if (newest.length > SHOWN) {
    more = el("button", { type: "button", class: "more", text: `Show all ${newest.length} terms` });
    more.addEventListener("click", () => { terms.tBodies[0].replaceChildren(...newest.map(termRow)); more.remove(); });
  }
  const people = g.instructors.slice(0, 8).map((i) => el("li", {},
    el("p", { class: "person-head" }, el("span", { class: "person-name", text: i.name }), " ",
      el("span", { class: "num muted", text: `GPA ${gpa(i.gpa)} · ${fmt.format(i.graded)} students · ${i.terms} term${i.terms === 1 ? "" : "s"}, last ${i.last_label}` }),
      i.rmp_url ? " · " : null, i.rmp_url ? rmpLink(i.name, i.rmp_url) : null),
    i.graded ? distBar(i.dist) : null,
    i.graded ? el("span", { class: "sr-only", text: `Grades: ${distText(i.dist).join(", ")}` }) : null));
  panel.replaceChildren(
    el("div", { class: "grade-top" },
      el("p", { class: "big-gpa" }, el("span", { class: "num", text: gpa(o.gpa) }), el("span", { class: "big-gpa-label", text: "average GPA" })),
      el("p", { class: "detail-note", text: `${fmt.format(o.graded)} graded students over ${g.terms.length} term${g.terms.length === 1 ? "" : "s"}.` })),
    el("h3", { class: "detail-head", text: "Grade distribution, all terms" }),
    distBar(o.dist || {}), legend,
    el("h3", { class: "detail-head", text: "By term, newest first" }), terms, more,
    people.length ? el("h3", { class: "detail-head", text: "Professors, A to F" }) : null,
    people.length ? el("ul", { class: "people" }, ...people) : null,
    el("p", { class: "detail-note credit", text: `Source: ${g.source}.` }));
  return true;
}

// ------------------------------------------------------------------ search

const TYPES = { L: "Lecture", B: "Lab", R: "Research", I: "Independent study" };

// "M W 4:00PM 5:15PM SURGE 103A | T R 2:00PM 3:15PM SEITZ 300" -> one line per meeting
function meetingLines(text) {
  return [...new Set((text || "(ARR)").split(" | ").map((m) => {
    if (m.startsWith("(ARR)")) return "Time arranged with the instructor";
    const hit = m.match(/^([A-Z](?: [A-Z])*) (\d{1,2}:\d{2})([AP]M) (\d{1,2}:\d{2})([AP]M)\s*(.*)$/);
    if (!hit) return m;
    const [, days, t1, p1, t2, p2, where] = hit;
    const span = p1 === p2 ? `${t1}–${t2} ${p2}` : `${t1} ${p1}–${t2} ${p2}`;
    return [days.replace(/ /g, ""), span, where].filter(Boolean).join(" · ");
  }))];
}

const LABELS = { open: "Open", full: "Full", held: "Seats held elsewhere", unknown: "Not checked yet" };

// The section's professor (once VT names one), their past grades in this course, and a Rate My Professors link out.
function profLine(s) {
  if (!s.instructor) return el("p", { class: "row-prof muted", text: "Professor not listed by VT yet" });
  const mine = s.prof_grades;
  const d = mine && mine.graded ? mine.dist : null;
  return el("div", { class: "row-prof" },
    el("p", {}, `Prof. ${s.instructor}`, s.rmp_url ? " · " : null, s.rmp_url ? rmpLink(s.instructor, s.rmp_url) : null),
    el("span", { class: "prof-grades" }, ...(d ? [
      el("span", { class: "num", text: `GPA ${gpa(mine.gpa)} in this course · ${new Intl.NumberFormat("en-US").format(mine.graded)} students, last ${mine.last_label}` }),
      distBar(d),
      el("span", { class: "sr-only", text: `Grades: ${distText(d).join(", ")}` }),
      el("span", { class: "num muted prof-split", "aria-hidden": "true", text: distText(d).join(" · ") }),
    ] : [el("span", { class: "muted", text: "No past grades for this professor in this course." })])));
}

function registerLink(crn) {
  return el("a", { class: "button outline", href: HOKIESPA, rel: "noopener", text: "Register", "aria-label": `Register for CRN ${crn} in HokieSPA` });
}

// One section. The short form, for the schedule page's narrow list, leaves out the professor and the charts.
function row(s, plan, short) {
  const watching = state.watches.some((w) => w.crn === s.crn);
  let action = null;
  if (s.status === "open") {
    action = registerLink(s.crn);
  } else if (s.watchable && watching) {
    action = el("button", { type: "button", class: "button watching", text: "Watching" });
    action.setAttribute("aria-label", `Watching CRN ${s.crn}: ${short ? "see how it fits" : "show its ticket"}`);
    action.addEventListener("click", () => showTicket(s.crn));
  } else if (s.watchable) {
    action = el("button", { type: "button", class: "button pull", "data-crn": s.crn, text: "Watch" });
    action.setAttribute("aria-label", `Watch CRN ${s.crn}`);
    action.addEventListener("click", () => watch(s));
  }
  const meta = [TYPES[s.type] || s.type, s.modality].filter((x) => x && x !== "N/A").join(" · ");
  return el("li", { class: "row" },
    el("div", { class: "row-main" },
      el("p", { class: "row-head" },
        el("span", { class: "row-crn num" }, el("span", { class: "sr-only", text: "CRN " }), s.crn),
        el("span", { class: `status ${s.status}` }, el("span", { class: "dot", "aria-hidden": "true" }), LABELS[s.status] || s.status),
        el("span", { class: "checked", text: ago(s.checked) })),
      ...meetingLines(s.meetings).map((line) => el("p", { class: "row-when num", text: line })),
      plan.line,
      meta ? el("p", { class: "row-meta", text: meta }) : null,
      short ? null : profLine(s)),
    el("div", { class: "row-side" }, action, plan.button),
    ...(short ? [] : moreParts(s)));
}

// Results as list items: a heading for each course, then its sections. `list` is "find", or "side" for
// the schedule page's short form. Each row can say again whether it fits (refreshRows in schedule.js).
function sectionItems(secs, list) {
  const items = [], short = list === "side";
  let head = null, course = null;
  resultRows[list] = secs.map((s) => {
    if (s.course !== course) {
      course = s.course;
      head = el("li", { class: "course-head" }, el("span", { class: "course-code", text: s.course }), el("span", { class: "course-title", text: s.title || "" }),
        ...(short ? [] : [udcLink(s), ...gradesParts(s.course)]));
      items.push(head);
    }
    const plan = planParts(s, list), item = row(s, plan, short);
    items.push(item);
    return { s, head, item, update: plan.update };
  });
  return items;
}

function renderResults(data, query) {
  const list = $("results-list");
  $("results").hidden = false;
  document.body.classList.add("has-results");
  showStale(data.stale, data.sections.length ? data.sections[0].checked : null);
  const secs = data.sections;
  const count = secs.length;
  const open = secs.filter((s) => s.status === "open").length;
  const hint = $("results-hint");
  hint.replaceChildren();
  if (count) hint.append(el("span", { class: "readout num" }, el("span", { class: "dot", "aria-hidden": "true" }), `${open} open`), " Watch a full one to get a ticket.");
  list.replaceChildren(...sectionItems(secs, "find"));
  if (!count) list.append(el("li", { class: "empty", text: noMatch(query) }));
  refreshRows();
}

const noMatch = (query) => `Nothing matches “${query}” for this term. Try a course like CMDA 2006, a subject like CS, or a 5-digit CRN.`;

function showStale(stale, newest) {
  const banner = $("stale");
  banner.hidden = !stale;
  if (stale && newest) banner.textContent = `Data may be out of date: the last check was ${ago(newest).replace("checked ", "")}.`;
  else if (stale) banner.textContent = "Data may be out of date: the last check was over 30 minutes ago.";
}

// The hero's counter display: real counts, never shown when there is nothing to count.
function showCounter(h) {
  if (!h.sections_tracked) return;
  const fmt = new Intl.NumberFormat("en-US");
  $("counter-open").textContent = fmt.format(h.sections_open);
  $("counter-tracked").textContent = fmt.format(h.sections_tracked);
  $("counter-head").textContent = h.stale ? "Open at the last check" : "Open right now";
  $("counter-age").textContent = h.newest_check ? `, ${ago(h.newest_check)}.` : ".";
  $("counter").hidden = false;
}

function rerenderResults() { if (state.lastResults) renderResults(state.lastResults, state.lastQuery); }

async function search(event) {
  event.preventDefault();
  const q = $("q").value.trim();
  const err = $("search-error");
  err.hidden = true;
  const btn = event.submitter || $("search").querySelector("button");
  btn.setAttribute("aria-busy", "true");
  try {
    const r = await api(`/api/search?q=${encodeURIComponent(q)}`);
    if (!r.ok) { err.textContent = r.data.error; err.hidden = false; $("q").setAttribute("aria-invalid", "true"); return; }
    $("q").removeAttribute("aria-invalid");
    state.lastResults = r.data;
    state.lastQuery = q;
    renderResults(r.data, q);
    announce($("results-title").textContent);
    history.replaceState(null, "", `?q=${encodeURIComponent(q)}${location.hash}`);
  } finally {
    btn.removeAttribute("aria-busy");
  }
}

// ------------------------------------------------------------------ start

async function start() {
  $("search").addEventListener("submit", search);
  $("panel-close").addEventListener("click", () => { closePanel(); $("alerts-toggle").focus(); });
  $("alerts-toggle").addEventListener("click", () => ($("alerts-panel").hidden ? openPanel("") : closePanel()));
  $("push-button").addEventListener("click", () => (deviceKey() ? turnOff() : turnOn()));
  $("email-form").addEventListener("submit", sendCode);
  $("code-form").addEventListener("submit", confirmCode);
  $("email-again").addEventListener("click", anotherAddress);
  $("email-off").addEventListener("click", emailOff);
  startWeek();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  const [config, health] = await Promise.all([api("/api/config"), api("/api/health")]);
  state.config = config.ok ? config.data : null;
  if (config.ok) readWeek();
  else week.error = config.data.error;
  weekChanged();
  if (health.ok) { showStale(health.data.stale, health.data.newest_check); showCounter(health.data); }
  renderAlerts();
  await loadWatches();
  refreshWeek();
  const q = new URLSearchParams(location.search).get("q");
  if (q) { $("q").value = q; $("search").requestSubmit(); }
}

document.addEventListener("DOMContentLoaded", start);  // after schedule.js, which loads last
