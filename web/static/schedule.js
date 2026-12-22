// Your schedule: the week calendar, how each watched section fits, and the list of classes. The rules are
// in plan.js; el(), api(), state and the result rows come from app.js. A schedule is a list of CRNs kept in
// this browser. The server only looks them up, so nothing here needs an account.
"use strict";

const WIDE = window.matchMedia("(min-width: 56rem)");      // the list sits beside the calendar
const ROOMY = window.matchMedia("(min-width: 73.75rem)");  // a day's column fits "CMDA 2006" on one line
const DAYS = { M: ["Mon", "Monday"], T: ["Tue", "Tuesday"], W: ["Wed", "Wednesday"], R: ["Thu", "Thursday"],
               F: ["Fri", "Friday"], S: ["Sat", "Saturday"], U: ["Sun", "Sunday"] };
const TINTS = 5;            // shades for a student's own classes, in style.css
const REFRESH = 2 * 60000;  // look seats up again when the page comes back into view after this long

const week = {
  crns: [],            // the schedule
  kept: true,          // false when the browser won't save it
  known: new Map(),    // CRN -> the newest section data this page has seen
  others: new Map(),   // watched CRN -> the CRNs of its class's other open sections
  loadedAt: 0, loading: null, error: "",
  tints: new Map(),    // class -> its shade, so a class keeps its color when others come and go
  open: null,          // the watched CRN whose row is open
  all: false,          // on a phone: show every watched section, not only the first three
  card: null,          // the tapped block: {key, crn, day, start}
  preview: null,       // the search result being pointed at
  found: null, searching: null,  // the side search's answer, and the search still running
  onlyFits: false,
};
const resultRows = { find: [], side: [] };  // the result rows on each page, from sectionItems in app.js

const planned = () => week.crns.map((crn) => week.known.get(crn)).filter(Boolean);
const listed = (s) => s.status !== "removed";
// Every class on the schedule is known, so it can be compared. A partial one would call a bad time a fit.
const ready = () => Boolean(state.config) && week.crns.every((crn) => week.known.has(crn));
const mine = () => (ready() ? planned().filter(listed) : []);  // a class VT dropped no longer takes up any time
const watchedSections = () => state.watches.map((w) => week.known.get(w.crn)).filter(Boolean);
const isPlanned = (s) => week.crns.includes(s.crn);
const isWatched = (s) => state.watches.some((w) => w.crn === s.crn);

// ------------------------------------------------------------------ keeping it

const weekKey = () => `seatcast-schedule-${state.config.term}`;

function readWeek() { week.crns = Plan.read(stored(weekKey())); }

function keepWeek() {
  store(weekKey(), week.crns.length ? JSON.stringify(week.crns) : null);
  week.kept = !week.crns.length || stored(weekKey()) !== null;
}

function learn(sections) {
  for (const { others, ...s } of sections) {
    const old = week.known.get(s.crn);
    if (!old || !old.checked || s.checked >= old.checked) week.known.set(s.crn, s);  // an old result row doesn't undo newer seats
    if (others) week.others.set(s.crn, others);
  }
}

// Look up the seats and times of the schedule and the watched sections. Done when the newest lookup is.
function loadWeek() { return (week.pending = lookUp()); }

async function lookUp() {
  const turn = week.loading = {}, sent = week.crns;
  const r = await api("/api/schedule", { method: "POST", body: { planned: sent, watched: state.watches.map((w) => w.crn) } });
  if (week.loading !== turn) return week.pending;  // a newer lookup is on its way
  week.loading = null;
  week.error = r.ok ? "" : r.data.error;
  if (r.ok) {
    learn([...r.data.others, ...r.data.sections]);
    week.loadedAt = Date.now();
    if (r.data.missing.some((crn) => week.crns.includes(crn))) {
      week.crns = week.crns.filter((crn) => !r.data.missing.includes(crn));
      keepWeek();
    }
    if (onSchedule() && r.data.sections.length) showStale(r.data.stale, r.data.sections[0].checked);
  }
  weekChanged();
  if (r.ok && week.crns.some((crn) => !week.known.has(crn) && !sent.includes(crn))) await loadWeek();  // added meanwhile, in another tab
}

// Never on a timer: when something on the page is still unknown, or it comes back into view a while later.
function refreshWeek() {
  if (!state.config || week.loading || document.visibilityState !== "visible") return;
  const crns = [...week.crns, ...(onSchedule() ? state.watches.map((w) => w.crn) : [])];
  const old = onSchedule() && Date.now() - week.loadedAt > REFRESH;
  if (crns.length && (old || crns.some((crn) => !week.known.has(crn)) || newWatch())) loadWeek();
}

// A watched section whose class hasn't been looked up yet
const newWatch = () => onSchedule() && state.watches.some((w) => !week.others.has(w.crn));

function watchesChanged() {
  if (newWatch()) loadWeek();
  else weekChanged();
}

function weekChanged() {
  if (onSchedule()) renderWeek();
  refreshRows();
}

// ------------------------------------------------------------------ changing it

function setWeek(crns, text) {
  const before = week.crns;
  const put = (list) => { week.crns = list; week.card = null; week.preview = null; keepWeek(); weekChanged(); refreshWeek(); };
  put(crns);
  toast(text, () => {
    put(before);
    $(onSchedule() ? "week-title" : "results-title").focus({ preventScroll: true });
    announce("Undone.");
  });
}

async function addClass(s) {
  if (state.config && !ready()) await loadWeek();
  if (!ready()) { toast(week.error || "Something went wrong. Reload the page and try again."); return; }
  learn([s]);
  const old = Plan.same(planned(), s);
  if (old) setWeek(week.crns.map((crn) => (crn === old.crn ? s.crn : crn)), `Switched ${Plan.name(s)} to CRN ${s.crn}.`);
  else if (week.crns.length < Plan.MAX) setWeek([...week.crns, s.crn], `Added ${Plan.name(s)} to your schedule.`);
  else toast(`That's the limit of ${Plan.MAX} classes. Remove one first.`);
}

function dropClass(s) { setWeek(week.crns.filter((crn) => crn !== s.crn), `Removed ${Plan.name(s)}.`); }

function addText(s) {
  if (s.status === "full" || s.status === "held") return "I'm already in it";
  return Plan.same(planned(), s) ? "Switch to this one" : "Add to schedule";
}

async function endWatch(s) {
  const w = state.watches.find((x) => x.crn === s.crn);
  if (!w) return;
  week.card = null;
  await stopWatch(w);
  if (!isWatched(s)) toast(`Stopped watching ${Plan.name(s)}, CRN ${s.crn}.`, s.watchable ? () => { $("week-title").focus({ preventScroll: true }); addWatch(s); } : null);
}

// One message at the bottom, with Undo when there's something to undo. It stays while it's in use.
let toastTimer = 0;
function toast(text, undo) {
  const box = $("toast");
  const close = () => { clearTimeout(toastTimer); box.hidden = true; };
  const later = () => { toastTimer = setTimeout(() => (box.matches(":hover, :focus-within") ? later() : close()), 15000); };
  close();
  box.replaceChildren(el("span", {}, text, ...(undo && !onSchedule() ? [" ", el("a", { href: "#schedule", text: "See it" })] : [])));
  if (undo) box.append(el("button", { type: "button", text: "Undo", onclick: () => { close(); undo(); } }));
  box.hidden = false;
  later();
}

// ------------------------------------------------------------------ does it fit?

// A tick, or two overlapping squares
function fitIcon(fit) {
  const square = (at) => svg("rect", { x: at, y: at, width: 9.5, height: 9.5, rx: 1.5 });
  const parts = { fits: [svg("path", { d: "M3.5 9.5l3.6 3.6 7.4-8" })], overlaps: [square(2), square(6.5)] }[fit === "untimed" ? "fits" : fit];
  return parts ? svg("svg", { viewBox: "0 0 18 18", class: "fit-icon", "aria-hidden": "true", focusable: "false" }, ...parts) : null;
}

// Why Seatcast can't tell: this section's times, or those of a class on the schedule
const unclearText = (s) => (s.times_unclear ? "Seatcast couldn't read all of its times"
  : `Seatcast couldn't read all the times of ${Plan.listText(mine().filter((p) => p.times_unclear).map(Plan.name))}`);
const fitText = (fit, s) => ({ overlaps: `Overlaps ${Plan.clashText(fit.clashes)}`, fits: "Fits your schedule", untimed: "No set time, so it fits",
                               unclear: `Can't tell if it fits: ${unclearText(s)}` })[fit.state];
const names = (clashes) => Plan.listText([...new Set(clashes.map((c) => Plan.name(c.section)))]);
const seatText = (s) => `${LABELS[s.status]}, ${ago(s.checked)}.${s.status !== "open" && isWatched(s) ? " We'll tell you within about 10 minutes of it opening." : ""}`;

// The other open sections of a watched section's class: the ones that fit, earliest first, and a line about the rest.
function openOnes(s) {
  const plan = mine(), fit = [], clashes = [];
  let overlap = 0, unclear = 0;
  for (const o of (week.others.get(s.crn) || []).map((crn) => week.known.get(crn))) {
    if (o.status !== "open" || isPlanned(o)) continue;
    const found = Plan.fit(o, plan);
    if (found.state === "overlaps") { overlap += 1; clashes.push(...found.clashes); }
    else if (found.state === "unclear") unclear += 1;
    else fit.push(o);
  }
  const start = (o) => (o.slots.length ? o.slots[0][1] : 1440), more = fit.length ? " more" : "";
  const rest = [
    overlap ? `${overlap}${more} ${overlap === 1 ? "is open but overlaps" : "are open but overlap"} ${names(clashes)}.` : "",
    unclear ? `${unclear}${more} ${unclear === 1 ? "is" : "are"} open, but Seatcast can't tell if ${unclear === 1 ? "it fits" : "they fit"}.` : "",
  ].filter(Boolean).join(" ");
  return { fit: fit.sort((a, b) => start(a) - start(b)), rest };
}

// How a watched section sits with the schedule: a label for its row, the story behind it, and what fits instead.
function verdict(s) {
  const plan = mine(), own = Plan.same(plan, s), fit = Plan.fit(s, plan), crn = `CRN ${s.crn}`, course = Plan.name(s);
  const rivals = Plan.clashes(s, watchedSections().filter((w) => listed(w) && !isPlanned(w)));
  const also = rivals.length ? ` It overlaps ${names(rivals)}, which you're also watching.` : "";
  const v = { look: "", label: "", hint: "", story: "", fit: [], rest: "" };
  if (!listed(s)) return { ...v, look: "gone", label: "No longer listed", story: `VT took ${crn} off its Timetable.` };
  if (isPlanned(s)) return { ...v, look: "yours", label: "On your schedule", story: `${crn} is on your schedule, and you're still watching it. Stop watching once you're registered.` };
  if (!plan.length) return { ...v, story: also.trim() };
  if (fit.state === "overlaps" && own) {
    return { ...v, look: "yours", label: `You have CRN ${own.crn}`, story: `You already have ${course}, as CRN ${own.crn}. This one overlaps ${Plan.clashText(fit.clashes)}.` };
  }
  if (fit.state === "overlaps") {
    const open = openOnes(s), n = open.fit.length;
    const instead = n ? `${n === 1 ? "One open section fits" : `${n} open sections fit`} instead, in green on your week.` : `No open section of ${course} fits right now.`;
    return { ...v, ...open, look: "overlaps", label: `Overlaps ${names(fit.clashes)}`, hint: n ? `${n} open section${n === 1 ? " fits" : "s fit"}` : "",
             story: `${crn} overlaps ${Plan.clashText(fit.clashes)}. ${instead}` };
  }
  if (fit.state === "unclear") return { ...v, look: "unclear", label: "Can't tell", story: `${unclearText(s)}, so it can't tell if this one fits.${also}` };
  const why = own ? `, in place of CRN ${own.crn}.` : fit.state === "untimed" ? ": it has no set time." : ". Nothing on your schedule is in the way.";
  return { ...v, look: "fits", label: "Fits", story: `${crn} fits${why}${also}` };
}

// ------------------------------------------------------------------ the page

// Redrawing replaces the buttons: put the focus back on the same one, or on the heading when it's gone.
function keepFocus(draw) {
  const was = document.activeElement, key = was && was.dataset.key;
  draw();
  if (!key || document.contains(was)) return;
  (document.querySelector(`[data-key="${CSS.escape(key)}"]`) || $("week-title")).focus({ preventScroll: true });
}

function renderWeek() {
  keepFocus(() => { renderHead(); renderBoard(); renderCalendar(); renderList(); });
}

function creditText({ total, more }) {
  if (more) return total ? `${total}+ credits` : "credits vary";
  return `${total} credit${total === 1 ? "" : "s"}`;
}

function renderHead() {
  const n = week.crns.length, plan = planned(), empty = Boolean(state.config) && !n;
  const classes = `${n} class${n === 1 ? "" : "es"}${plan.length === n ? `, ${creditText(Plan.credits(plan))}` : ""}`;
  $("week-title").textContent = n ? classes : empty ? "Plan your week" : "Your schedule";
  $("week-term").textContent = state.config ? state.config.term_name : "";
  $("week-lead").hidden = $("week-find").hidden = !empty;
}

// "MWF 11:15 AM, R 5:00 PM", each meeting kept on one line
function startsText(s) {
  const starts = new Map();
  for (const [day, start] of s.slots) starts.set(start, (starts.get(start) || "") + day);
  const text = [...starts].map(([start, days]) => `${days} ${Plan.clock(start)}`.replace(/ /g, "\u00a0"));
  if (s.times_unclear) text.push("check the times");
  return text.join(", ") || untimedText(s).toLowerCase();
}
const untimedText = (s) => (s.times_unclear ? "Check the times" : /^online/i.test(s.modality || "") ? "Online" : "No set time");

const textButton = (text, key, onclick, label) => el("button", { type: "button", class: "text-button", text, "data-key": key, "aria-label": label, onclick });

const board = el("section", { class: "board", "aria-labelledby": "board-title" });

function renderBoard() {
  const slot = $(WIDE.matches ? "board-side" : "board-hero"), all = watchedSections();
  if (board.parentElement !== slot) slot.append(board);
  board.hidden = !all.length || (WIDE.matches && week.found !== null);
  const few = !WIDE.matches && !week.all && all.length > 3;
  board.replaceChildren(
    el("h2", { id: "board-title", text: "You're watching" }),
    el("ul", {}, ...(few ? all.slice(0, 3) : all).map(boardRow),
      few ? el("li", {}, textButton(`Show all ${all.length}`, "board-all", () => { week.all = true; renderWeek(); })) : null));
}

function boardRow(s) {
  const v = verdict(s), open = week.open === s.crn, id = `fit-${s.crn}`, lit = s.status === "open";
  const toggle = () => { week.open = open ? null : s.crn; week.card = null; renderWeek(); };
  return el("li", {},
    el("button", { type: "button", class: "board-row", "data-key": `board-${s.crn}`, "aria-expanded": String(open), "aria-controls": id, onclick: toggle },
      el("span", { class: "board-what" },
        el("span", { class: "board-course", text: Plan.name(s) }),
        el("span", { class: "board-when num", text: `${s.crn} · ${startsText(s)}` }),
        v.hint ? el("span", { class: "board-hint", text: v.hint }) : null),
      v.label ? el("span", { class: `board-fit ${v.look}` }, fitIcon(v.look), el("span", { text: v.label })) : null,
      el("span", { class: "chevron", "aria-hidden": "true" })),
    lit ? el("p", { class: "board-open" }, el("span", { class: "dot", "aria-hidden": "true" }), el("span", { text: `Now open, ${ago(s.checked)}` }),
      el("a", { href: HOKIESPA, rel: "noopener", text: "Register", "aria-label": `Register for CRN ${s.crn} in HokieSPA` })) : null,
    el("div", { class: "board-more", id, hidden: !open },
      v.story ? el("p", { text: v.story }) : null,
      v.fit.length ? optionList(v.fit, "board") : null,
      v.rest ? el("p", { text: v.rest }) : null,
      lit || !listed(s) ? null : el("p", { class: "board-note", text: seatText(s) }),
      el("div", { class: "board-actions" },
        listed(s) && !isPlanned(s) ? textButton(addText(s), `in-${s.crn}`, () => addClass(s), `${addText(s)}: CRN ${s.crn}`) : null,
        textButton("Stop watching", `stop-${s.crn}`, () => endWatch(s), `Stop watching CRN ${s.crn}`))));
}

function optionList(sections, where) {
  return el("ul", { class: "options" }, ...sections.map((o) => el("li", {},
    el("span", { class: "num" }, el("strong", { text: o.crn }), el("span", { class: "option-when", text: meetingLines(o.meetings).join(", ") })),
    el("button", { type: "button", class: "button primary", text: "Add", "data-key": `${where}-add-${o.crn}`, "aria-label": `Add ${Plan.name(o)}, CRN ${o.crn}, to your schedule`, onclick: () => addClass(o) }))));
}

// ------------------------------------------------------------------ the calendar

const short = (minute) => Plan.clock(minute).slice(0, -3);
const said = (name, day, start, end) => `${name}, ${DAYS[day][1]} ${Plan.span(start, end)}`;

// A class keeps its shade. A new one takes the least used, and no two share one until there are more than five.
function tintOf(s) {
  const key = Plan.classKey(s);
  const used = mine().filter((p) => Plan.classKey(p) !== key).map((p) => week.tints.get(Plan.classKey(p)));
  const count = (tint) => used.filter((t) => t === tint).length;
  if (!week.tints.has(key) || (count(week.tints.get(key)) && used.length < TINTS)) {
    week.tints.set(key, [...Array(TINTS).keys()].sort((a, b) => count(a) - count(b) || a - b)[0]);
  }
  return week.tints.get(key);
}

function renderCalendar() {
  const plan = mine();
  // a watched section that overlaps is left out once you have another section of its class: that's settled
  const watched = watchedSections().filter((s) => listed(s) && !isPlanned(s) && !(Plan.same(plan, s) && Plan.clashes(s, plan).length));
  const preview = WIDE.matches && week.preview && !isPlanned(week.preview) && !isWatched(week.preview) ? week.preview : null;
  const maybe = preview ? [...watched, preview] : watched;
  const looking = [WIDE.matches && week.found ? null : week.open, week.card && week.card.crn];
  const seen = new Set();  // two watched sections of one class can offer the same open ones
  const green = watched.filter((s) => looking.includes(s.crn) && !Plan.same(plan, s) && Plan.clashes(s, plan).length)
    .flatMap((asked) => openOnes(asked).fit.map((s) => ({ s, asked }))).filter(({ s }) => !seen.has(s.crn) && seen.add(s.crn));

  const slots = [...plan, ...maybe, ...green.map((g) => g.s)].flatMap((s) => s.slots), on = (d) => slots.some(([day]) => day === d);
  const days = "MTWRFSU".slice(0, on("U") ? 7 : on("S") ? 6 : 5);
  const roomy = ROOMY.matches && days.length === 5;
  const first = Math.floor(Math.min(9 * 60, ...slots.map((x) => x[1])) / 60);
  const last = Math.ceil(Math.max(17 * 60, ...slots.map((x) => x[2])) / 60);
  const hour = WIDE.matches ? 60 : 58, y = (minute) => 14 + ((minute - first * 60) / 60) * hour;
  const red = Plan.shared([...plan, ...maybe]);

  const blocks = [];
  // look: code, sub and place are its lines of text; label says it all to a screen reader; go is the tap
  const put = (kind, [day, start, end], look) => {
    let from = start;  // red over the start would hide the text: write it below the red
    if (kind !== "clash") for (const r of red) if (r.day === day && r.start <= from && r.end > from) from = r.end;
    const height = y(end) - y(start) - 2, skip = from < end ? y(from) - y(start) : 0, room = height - skip;
    const text = [
      room > 28 ? el("span", { class: "block-code", text: look.code }) : null,
      room > 40 ? el("span", { class: "block-sub num", text: look.sub }) : null,
      room > 56 && look.place ? el("span", { class: "block-place", text: look.place }) : null,
    ];
    const key = `${kind}-${look.crn}-${day}-${start}`;
    const cls = `block ${kind} ${look.cls || ""} ${week.card && week.card.key === key ? "is-on" : ""}`;
    const node = look.go ? el("button", { type: "button", class: cls, "data-key": key, "aria-label": look.label, onclick: look.go }, ...text)
      : el("div", { class: cls, "aria-hidden": "true" }, ...text);
    node.style.setProperty("--x", days.indexOf(day));
    node.style.top = `${y(start) + 1}px`;
    node.style.height = `${height}px`;
    if (skip) node.style.paddingTop = `${skip + (roomy ? 4 : 2)}px`;
    blocks.push({ node, at: days.indexOf(day) * 1440 + start });
  };
  const code = (s) => (roomy ? s.course : s.course.replace(" ", "\n"));
  const time = (start, end) => (roomy ? `${short(start)}–${short(end)}` : short(start));
  const tap = (s, day, start) => (event) => openCard(s, day, start, event.currentTarget);

  for (const s of plan) for (const [day, start, end, place] of s.slots) {
    put("mine", [day, start, end], { crn: s.crn, cls: `tint-${tintOf(s)}`, code: code(s), sub: time(start, end), label: said(Plan.name(s), day, start, end), go: tap(s, day, start),
                                     place: [s.type === "B" ? "Lab" : "", roomy ? place : ""].filter(Boolean).join(" · ") });
  }
  for (const s of maybe) for (const [day, start, end] of s.slots) {
    const own = Plan.same(plan, s);
    if (own && own.slots.some((o) => o[0] === day && o[1] === start && o[2] === end)) continue;  // your own section's block stays
    const free = s === preview && s.status === "open" && Plan.fit(s, plan).state === "fits";
    put(free ? "open" : "watched", [day, start, end], { crn: s.crn, code: code(s), sub: time(start, end), place: s.type === "B" ? "Lab" : "",
                                                        label: `Watching ${said(Plan.name(s), day, start, end)}`, go: s === preview ? null : tap(s, day, start) });
  }
  const groups = new Map();  // open sections of one class at the same hours share their blocks
  for (const g of green) {
    const key = JSON.stringify([Plan.classKey(g.s), g.s.slots.map((x) => x.slice(0, 3))]);
    groups.set(key, [...(groups.get(key) || []), g]);
  }
  for (const group of groups.values()) for (const [day, start, end] of group[0].s.slots) {
    const [{ s, asked }] = group, many = group.length > 1;
    put("open", [day, start, end], { crn: many ? asked.crn : s.crn, code: code(s), sub: many ? `${group.length} open` : roomy ? `Add ${short(start)}` : "Add",
                                     label: many ? `${group.length} open sections of ${said(Plan.name(s), day, start, end)}` : `Add ${said(`${Plan.name(s)}, CRN ${s.crn}`, day, start, end)}`,
                                     go: many ? tap(asked, day, start) : () => addClass(s) });
  }
  // red covers exactly the time classes share and names them, yours first; dashed when one is only watched
  for (const { day, start, end, sections } of red) {
    const [one, two, ...rest] = [...new Set(sections.map(Plan.name))];
    const sure = new Set(sections.filter(isPlanned).map(Plan.classKey)).size > 1;
    const at = sections.find(isWatched) || sections.find(isPlanned);
    const [subject, number] = one.split(" "), [subject2, number2] = two.split(" "), more = rest.length + 1;
    const narrow = more > 1 ? `${subject}\n+ ${more}` : subject === subject2 ? `${number}\n+ ${number2}` : `${subject}\n+ ${subject2}`;
    put("clash", [day, start, end], { crn: at.crn, cls: sure ? "" : "maybe", code: roomy ? one : narrow, sub: roomy ? `and ${more > 1 ? `${more} more` : two}` : short(start),
                                      label: `${Plan.listText([...new Set(sections.map(Plan.name))])} overlap, ${DAYS[day][1]} ${Plan.span(start, end)}`, go: tap(at, day, start) });
  }

  const hours = [];
  for (let h = first; h < last; h += 1) {
    const line = el("div", { class: "hour num", "aria-hidden": "true" }, el("span", { text: Plan.clock(h * 60).replace(":00", "") }));
    line.style.top = `${y(h * 60)}px`;
    hours.push(line);
  }
  $("cal").style.setProperty("--cols", days.length);
  $("cal").classList.toggle("weekend", days.length > 5);
  $("cal-days").replaceChildren(el("span"), ...[...days].map((d) => el("span", { text: DAYS[d][0] })));
  $("cal-grid").style.height = `${y(last * 60) + 6}px`;
  $("cal-grid").replaceChildren(...hours, ...blocks.sort((a, b) => a.at - b.at).map((b) => b.node));  // Monday morning first

  const has = (kind) => $("cal-grid").querySelector(`.${kind}`);
  const kinds = [["mine", "Yours"], ["watched", "Watching"], ["clash", "Overlap"], ["open", "Open and fits"]].filter(([kind]) => has(kind));
  $("cal-key").replaceChildren(...kinds.map(([kind, text]) => el("li", {}, el("span", { class: `key-block ${kind}`, "aria-hidden": "true" }), text)));
  const untimed = [...plan, ...watched].filter((s) => !s.slots.length);
  $("cal-untimed").hidden = !untimed.length;
  $("cal-untimed").replaceChildren(...untimed.map((s) => el("li", { class: `chip ${isPlanned(s) ? `mine tint-${tintOf(s)}` : "watched"}` },
    el("strong", { text: s.course }), el("span", { text: untimedText(s) }), isPlanned(s) ? null : el("span", { class: "sr-only", text: ", watching" }))));
  renderCard(y);
  document.documentElement.style.setProperty("--cal-h", `${$("cal").parentElement.offsetHeight}px`);
}

// ------------------------------------------------------------------ the card a tapped block opens

function openCard(s, day, start, block) {
  const { key } = block.dataset;
  if (week.card && week.card.key === key) { closeCard(); return; }
  week.card = { key, crn: s.crn, day, start };
  $("toast").hidden = true;
  renderWeek();
  if (!WIDE.matches) {  // the card sits at the bottom of a phone: keep the block in view above it
    const box = (document.querySelector(`[data-key="${CSS.escape(key)}"]`) || $("cal")).getBoundingClientRect();
    const below = box.bottom + 24 - $("cal-card").getBoundingClientRect().top;
    if (below > 0) window.scrollBy({ top: below, behavior: reduced() ? "auto" : "smooth" });
  }
  $("card-title").focus({ preventScroll: true });
}

function closeCard() {
  const { key } = week.card;
  week.card = null;
  renderWeek();
  const block = document.querySelector(`[data-key="${CSS.escape(key)}"]`);
  if (block) block.focus({ preventScroll: true });
}

function renderCard(y) {
  const box = $("cal-card"), at = week.card, s = at && week.known.get(at.crn);
  box.hidden = !s || !listed(s) || !(isPlanned(s) || isWatched(s));
  if (box.hidden) { week.card = null; box.replaceChildren(); return; }
  const own = isPlanned(s), v = own ? null : verdict(s), fit = Plan.fit(s, mine()), others = mine().some((p) => p.crn !== s.crn);
  box.replaceChildren(...[
    el("p", { class: "card-head" }, el("strong", { id: "card-title", tabindex: "-1", text: Plan.name(s) }), el("span", { class: "num" }, "CRN ", el("strong", { text: s.crn }))),
    el("p", { class: "card-title", text: s.title || "" }),
    ...meetingLines(s.meetings).map((text) => el("p", { class: "num", text })),
    others && (!own || fit.state === "overlaps") ? el("p", { class: `card-fit ${fit.state}`, text: `${fitText(fit, s)}.` }) : null,
    v && v.fit.length ? el("p", { text: "Open sections that fit:" }) : null,
    v && v.fit.length ? optionList(v.fit, "card") : null,
    v && v.rest ? el("p", { class: "card-note", text: v.rest }) : null,
    el("p", { class: "card-note", text: seatText(s) }),
    el("div", { class: "card-actions" },
      own ? textButton("Remove", "card-end", () => dropClass(s), `Remove ${Plan.name(s)} from your schedule`)
        : textButton("Stop watching", "card-end", () => endWatch(s), `Stop watching CRN ${s.crn}`),
      own && s.watchable && !isWatched(s) ? textButton("Watch", "card-watch", () => { closeCard(); watch(s); }, `Watch CRN ${s.crn}`) : null,
      textButton("Close", "card-close", closeCard)),
  ].filter(Boolean));
  box.style.top = "";
  if (!WIDE.matches) return;  // style.css puts it at the bottom of the screen
  const cols = $("cal-days").childElementCount - 1, i = "MTWRFSU".indexOf(at.day), left = i < (ROOMY.matches ? 3 : 2);
  box.classList.toggle("to-left", !left);
  box.style.setProperty("--x", left ? i + 1 : cols - i);
  const grid = $("cal-grid");
  box.style.top = `${grid.offsetTop + Math.max(4, Math.min(y(at.start), grid.offsetHeight - box.offsetHeight))}px`;
}

// ------------------------------------------------------------------ the list beside or below it

function renderList() {
  const list = $("week-list"), plan = planned(), n = plan.length;
  const lost = !ready() || state.watches.some((w) => !week.known.has(w.crn));  // the watched list needs the lookup too
  const failed = lost ? week.error : "", again = () => (state.config ? loadWeek() : location.reload());
  $("week-error").replaceChildren(...(failed ? [el("p", { class: "banner", text: failed }),
    el("button", { type: "button", class: "button outline", text: "Try again", "data-key": "again", onclick: again })] : []));
  if (WIDE.matches && week.found) { renderFound(list); return; }
  if (!ready()) { list.replaceChildren(...(failed ? [] : [el("p", { class: "hint", text: "Loading your classes…" })])); return; }
  if (!n) { list.replaceChildren(); return; }
  const oldest = plan.filter(listed).map((s) => s.checked).filter(Boolean).sort()[0];
  list.replaceChildren(
    el("div", { class: "list-head" },
      el("div", {}, el("h2", { text: "Your classes" }), oldest ? el("p", { class: "checked", text: `Seats ${ago(oldest)}` }) : null),
      copyButton(plan.map((s) => s.crn), `Copy ${n} CRN${n === 1 ? "" : "s"}`, "button primary")),
    el("ul", { class: "classes" }, ...plan.map(classRow), el("li", { class: "add-row" }, el("a", { href: "#find", text: "Add a class" }))),
    el("p", { class: "hint" }, "This is only a plan: you still register yourself in HokieSPA. ",
      week.kept ? "It's saved on this device, with no account." : "This browser won't save it, so it's gone when you close the page."),
    el("a", { class: "spa-link", href: HOKIESPA, rel: "noopener", text: "Open HokieSPA" }));
}

function classRow(s) {
  const fit = Plan.fit(s, mine()), credits = Plan.credits([s]);
  return el("li", { class: "class" },
    el("span", { class: `tint ${listed(s) ? `tint-${tintOf(s)}` : ""}`, "aria-hidden": "true" }),
    el("p", { class: "class-name" }, el("strong", { text: Plan.name(s) }),
      listed(s) ? el("span", { class: `status ${s.status}` }, el("span", { class: "dot", "aria-hidden": "true" }), LABELS[s.status])
        : el("span", { class: "status unknown", text: "No longer listed by VT" })),
    copyButton([s.crn], s.crn, "class-crn num", `Copy CRN ${s.crn}`),
    el("p", { class: "class-when num", text: `${credits.more && s.credits ? `${s.credits.toLowerCase()} credits` : creditText(credits)} · ${startsText(s)}` }),
    textButton("Remove", `drop-${s.crn}`, () => dropClass(s), `Remove ${Plan.name(s)}, CRN ${s.crn}`),
    listed(s) && fit.state === "overlaps" ? el("p", { class: "class-clash", text: `${fitText(fit, s)}.` }) : null);
}

function copyButton(crns, text, cls, label) {
  const copy = async (event) => {
    const button = event.currentTarget;
    try {
      await navigator.clipboard.writeText(crns.join(" "));
      button.textContent = "Copied";
      announce(`Copied ${crns.join(", ")}`);
      setTimeout(() => { button.textContent = text; }, 2000);
    } catch {
      toast(`Couldn't copy. ${crns.length === 1 ? "The CRN is" : "The CRNs are"} ${crns.join(", ")}.`);
    }
  };
  return el("button", { type: "button", class: cls, text, "data-key": `copy-${text}`, "aria-label": label, title: label, onclick: copy });
}

// ------------------------------------------------------------------ search results

// What a result row says about the schedule: whether the section fits, and a button to add or remove it.
// update() rewrites both in place, so an open chart and the focus survive. It returns whether the filter keeps the row.
function planParts(s, list) {
  const line = el("p", { class: "row-fit" });
  const button = el("button", { type: "button", "data-key": `${list}-add-${s.crn}`, onclick: () => (isPlanned(s) ? dropClass(s) : addClass(s)) });
  const update = () => {
    const plan = mine(), own = isPlanned(s), fit = Plan.fit(s, plan), fits = fit.state === "fits" || fit.state === "untimed";
    const text = own ? "Remove" : addText(s);
    button.textContent = text;
    button.setAttribute("aria-label", own ? `Remove CRN ${s.crn} from your schedule` : `${text}: CRN ${s.crn}`);
    button.className = `button ${plan.length && !own && fits && s.status === "open" ? "primary" : "outline"}`;
    line.className = `row-fit ${fit.state}`;
    line.hidden = !plan.length;
    line.replaceChildren(fitIcon(fit.state) || "", el("span", { text: own && fits ? "On your schedule" : fitText(fit, s) }));
    return own || (fits && s.status !== "held");
  };
  return { line, button, update };
}

// After the schedule or the filter changes: every row says again whether it fits, and the filter hides the rest.
function refreshRows() {
  const some = mine().length > 0, only = some && week.onlyFits;
  for (const [list, at] of [["find", "results"], ["side", "side"]]) {
    const rows = resultRows[list], title = $(`${at}-title`), n = rows.length, heads = new Set();
    if (!title) continue;  // no side results on the page
    let shown = 0;
    for (const { head, item, update } of rows) {
      const keep = update() || !only;
      item.hidden = !keep;
      if (keep) { heads.add(head); shown += 1; }
    }
    for (const { head } of rows) head.hidden = !heads.has(head);
    $(`${at}-list`).hidden = n > 0 && !shown;
    $(`${at}-fits`).hidden = !some || !n;
    $(`${at}-fits`).querySelector("input").checked = week.onlyFits;
    title.textContent = !n ? "No sections found" : !shown ? "No section here fits your schedule"
      : only ? `${shown} of ${n === 60 ? "the first 60" : n} section${n === 1 ? "" : "s"} fit${shown === 1 ? "s" : ""}`
      : `${n === 60 ? "First 60" : n} section${n === 1 ? "" : "s"}`;
  }
}

function filterRows(event) {
  week.onlyFits = event.target.checked;
  refreshRows();
  announce($(onSchedule() ? "side-title" : "results-title").textContent);
}

async function sideSearch(event) {
  event.preventDefault();
  const q = $("side-q").value.trim(), error = $("side-error"), button = $("side-search").querySelector("button");
  button.setAttribute("aria-busy", "true");
  const turn = week.searching = {};
  const r = await api(`/api/search?q=${encodeURIComponent(q)}`);
  if (week.searching !== turn) return;  // a newer search is on its way
  button.removeAttribute("aria-busy");
  error.textContent = r.ok ? "" : r.data.error;
  error.hidden = r.ok;
  $("side-q").setAttribute("aria-invalid", String(!r.ok));
  if (!r.ok) return;
  week.found = { q, sections: r.data.sections };
  week.card = null;
  renderWeek();
  $("side-title").focus({ preventScroll: true });
}

function closeFound() {
  week.found = week.preview = week.searching = null;
  $("side-q").value = "";
  $("side-search").querySelector("button").removeAttribute("aria-busy");
  renderWeek();
  $("side-q").focus({ preventScroll: true });
}

function renderFound(list) {
  const { sections, q } = week.found;
  list.replaceChildren(
    el("div", { class: "list-head" }, el("h2", { id: "side-title", tabindex: "-1", "data-key": "side-title" }), textButton("Back to your classes", "side-back", closeFound)),
    el("label", { class: "only-fits", id: "side-fits" }, el("input", { type: "checkbox", "data-key": "side-fits", onchange: filterRows }), " Only show ones that fit my schedule"),
    el("ul", { class: "rows short", id: "side-list" }, ...sectionItems(sections, "side"), sections.length ? null : el("li", { class: "empty", text: noMatch(q) })));
  for (const { s, item } of resultRows.side) {  // pointing at a result shows it on the week
    const show = (section) => () => { if (week.preview !== section) { week.preview = section; renderCalendar(); } };
    for (const [name, section] of [["mouseenter", s], ["focusin", s], ["mouseleave", null], ["focusout", null]]) item.addEventListener(name, show(section));
  }
  refreshRows();
}

// From a result that's already watched, back to its row in the watched list
function showWatch(crn) {
  week.found = week.preview = null;
  week.open = crn;
  week.all = true;
  renderWeek();
  const row = document.querySelector(`[data-key="board-${CSS.escape(crn)}"]`);
  if (!row) return;
  row.scrollIntoView({ block: "nearest" });
  row.focus({ preventScroll: true });
}

// ------------------------------------------------------------------ moving between the two pages

const onSchedule = () => document.body.dataset.page === "schedule";
let findAt = 0;  // where Find classes was scrolled to

function showPage(page) {
  const before = document.body.dataset.page, schedule = page === "schedule";
  if (page === before) return;
  if (before === "find") findAt = window.scrollY;
  document.body.dataset.page = page;
  for (const a of document.querySelectorAll(".pages a")) {
    if (a.dataset.page === page) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  document.title = schedule ? "Your schedule: Seatcast" : "Seatcast: get a seat when one opens";
  $("hero").setAttribute("aria-labelledby", schedule ? "week-title" : "intro-title");
  $("skip").textContent = schedule ? "Skip to your week" : "Skip to search";
  $("skip").setAttribute("href", schedule ? "#week" : "#q");
  week.card = week.preview = null;
  if (!before) return;  // the page just opened: start() draws it
  $("toast").hidden = true;
  if (schedule) { renderWeek(); refreshWeek(); }
  window.scrollTo(0, schedule ? 0 : findAt);
  $(schedule ? "week-title" : document.body.classList.contains("has-results") ? "results-title" : "intro-title").focus({ preventScroll: true });
}

// Any other address on the page, such as the skip link's, stays on the page it's on.
function followHash() {
  if (["#schedule", "#week"].includes(location.hash)) showPage("schedule");
  else if (["", "#find", "#q"].includes(location.hash) || !document.body.dataset.page) showPage("find");
}

function startWeek() {
  followHash();
  window.addEventListener("popstate", followHash);  // not hashchange: it stays silent when ?q= changed too
  window.addEventListener("storage", (event) => {  // another tab changed the schedule
    if (state.config && event.key === weekKey()) { $("toast").hidden = true; readWeek(); weekChanged(); refreshWeek(); }
  });
  document.addEventListener("visibilitychange", refreshWeek);
  for (const query of [WIDE, ROOMY]) query.addEventListener("change", () => { if (onSchedule()) renderWeek(); });
  $("results-fits").addEventListener("change", filterRows);
  $("side-search").addEventListener("submit", sideSearch);
  $("cal").addEventListener("keydown", (event) => { if (event.key === "Escape" && week.card) closeCard(); });
  $("cal-grid").addEventListener("click", (event) => { if (event.target === event.currentTarget && week.card) closeCard(); });
}
