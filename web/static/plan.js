// The schedule's rules: which classes overlap, what fits, credits and how times are written. Pure
// functions, so Node can test them (tests/test_plan.js). web/schedule.py has the same overlap rule:
// change both or neither (tests/test_plan.py compares them).
"use strict";

const Plan = (() => {
  const MAX = 12;
  const DAYS = { M: "Mon", T: "Tue", W: "Wed", R: "Thu", F: "Fri", S: "Sat", U: "Sun" };  // in week order
  const WEEK = Object.keys(DAYS);

  const name = (s) => (s.type === "B" ? `${s.course} lab` : s.course);
  const classKey = (s) => JSON.stringify([s.course, s.title, s.type]);
  const same = (plan, s) => plan.find((p) => classKey(p) === classKey(s)) || null;
  // A student takes one section of a class, so s is never compared with its own.
  const others = (s, plan) => plan.filter((p) => classKey(p) !== classKey(s));
  const slotsOn = (s, day) => (s.slots || []).filter(([d]) => d === day);

  // Ending the minute another class starts is fine.
  function clashes(s, plan) {
    const cross = (p, day) => slotsOn(s, day).some(([, s1, e1]) => slotsOn(p, day).some(([, s2, e2]) => s1 < e2 && s2 < e1));
    return others(s, plan)
      .map((section) => ({ section, days: WEEK.filter((day) => cross(section, day)) }))
      .filter((c) => c.days.length);
  }

  // Times that couldn't be read may hide an overlap, so they are never called a fit.
  function fit(s, plan) {
    const found = clashes(s, plan);
    const timed = (s.slots || []).length > 0;
    const unread = s.times_unclear || (timed && others(s, plan).some((p) => p.times_unclear));
    return { state: found.length ? "overlaps" : unread ? "unclear" : timed ? "fits" : "untimed", clashes: found };
  }

  // Who is in class changes only when a meeting starts or ends, so those are the only minutes to look at.
  function shared(sections) {
    const found = [];
    for (const day of WEEK) {
      const edges = sections.flatMap((s) => slotsOn(s, day)).flatMap(([, start, end]) => [start, end]).sort((a, b) => a - b);
      let now = null;  // the stretch still running
      for (const at of edges) {
        const here = sections.filter((s) => slotsOn(s, day).some(([, start, end]) => start <= at && at < end));
        if (now && here.length === now.sections.length && here.every((s, i) => s === now.sections[i])) continue;
        if (now) now.end = at;
        now = new Set(here.map(classKey)).size > 1 ? { day, start: at, end: at, sections: here } : null;
        if (now) found.push(now);
      }
    }
    return found;
  }

  function credits(plan) {
    const fixed = plan.map((s) => s.credits).filter((text) => /^\d+(\.\d+)?$/.test(text));  // not "1 TO 19"
    return { total: fixed.reduce((sum, text) => sum + Number(text), 0), more: fixed.length < plan.length };
  }

  const listText = (words) =>
    (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`);
  const clashText = (found) =>
    found.map((c) => `${name(c.section)} on ${listText(c.days.map((day) => DAYS[day]))}`).join("; ");

  function clock(minute) {
    const hour = Math.floor(minute / 60) % 24;  // a day can also end at midnight, minute 1440
    return `${hour % 12 || 12}:${String(minute % 60).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
  }

  function span(start, end) {
    const from = clock(start), to = clock(end);
    return `${from.slice(-2) === to.slice(-2) ? from.slice(0, -3) : from}–${to}`;
  }

  // text is whatever this browser had saved: nothing, junk or another version's list.
  function read(text) {
    let saved = null;
    try { saved = JSON.parse(text); } catch { /* not a list */ }
    if (!Array.isArray(saved)) return [];
    return [...new Set(saved.filter((crn) => typeof crn === "string" && /^\d{5}$/.test(crn)))].slice(0, MAX);
  }

  return { MAX, name, classKey, clashes, fit, same, shared, credits, listText, clashText, span, clock, read };
})();

if (typeof module !== "undefined") module.exports = Plan;
