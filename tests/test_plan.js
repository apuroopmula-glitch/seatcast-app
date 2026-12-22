// Offline tests for the schedule's rules (web/static/plan.js). Plain Node, no packages, no network.
//
// Usage
//   node tests/test_plan.js
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const FILE = require.resolve("../web/static/plan.js");
const Plan = require(FILE);

let passed = 0, failed = 0;
function test(name, run) {
  try {
    run();
    passed++;
    console.log(`ok    ${name}`);
  } catch (e) {
    failed++;
    console.log(`FAIL  ${name}\n${e.stack}`);
  }
}

// ------------------------------------------------------------------ sections

// One slot per day. Times are minutes since midnight: 610 is 10:10 AM.
const meets = (days, start, end, place = "") => [...days].map((day) => [day, start, end, place]);
const section = (crn, course, title, type, credits, ...meetings) =>
  ({ crn, course, title, type, credits, slots: meetings.flat(), times_unclear: false });

// CRNs, days, times and places as VT lists them for Spring 2027, except PHYS 2305's CRNs, which are made
// up. So are some titles and credits: only their being equal or not matters here.
const ECON = section("15108", "ECON 2006", "Principles of Economics", "L", "3", meets("MWF", 675, 725, "NCB 260"));
const HIST = section("16799", "HIST 1115", "History of the United States", "L", "3", meets("MWF", 675, 725));
const CS = section("13492", "CS 2114", "Softw Des & Data Structures", "L", "3",
  meets("MW", 610, 660, "DDS 230"), meets("R", 1020, 1170, "MCB 224"));
const CMDA = section("13272", "CMDA 2006", "Integrated Quantitative Sci", "L", "6",
  meets("MW", 960, 1035, "SURGE 103A"), meets("TR", 840, 915, "SEITZ 300"));
const LECTURE = section("17001", "PHYS 2305", "Foundations of Physics", "L", "4",
  meets("MWF", 610, 660, "HAHN N 130"), meets("T", 570, 620, "ROB 101"));
const LAB = section("17002", "PHYS 2305", "Foundations of Physics", "B", "0", meets("R", 610, 720, "HAHN N 103"));

let nextCrn = 90000;
const made = (course, ...meetings) => section(String(nextCrn++), course, "Made up", "L", "3", ...meetings);
const ONLINE = made("GEOG 1014");
const UNREAD = { ...made("ENGL 1106"), times_unclear: true };  // none of its times could be read
const TWIN = { ...CMDA, crn: "13299" };  // another section of CMDA 2006, at the same hours
const bare = ({ slots, times_unclear, ...rest }) => rest;  // a section without the two fields

// ------------------------------------------------------------------ names and classes

test("name: a lab is called a lab", () => {
  assert.equal(Plan.name(LECTURE), "PHYS 2305");
  assert.equal(Plan.name(LAB), "PHYS 2305 lab");
});

test("classKey: the same course, title and type, whatever the CRN", () => {
  assert.equal(typeof Plan.classKey(CMDA), "string");
  assert.equal(Plan.classKey(CMDA), Plan.classKey(TWIN));
  for (const change of [{ course: "CMDA 2005" }, { title: "Special Topics" }, { type: "B" }]) {
    assert.notEqual(Plan.classKey(CMDA), Plan.classKey({ ...CMDA, ...change }));
  }
});

test("same: the class's section in the schedule, or null", () => {
  assert.equal(Plan.same([HIST, CMDA], TWIN), CMDA);
  assert.equal(Plan.same([HIST, CMDA], CMDA), CMDA);
  assert.equal(Plan.same([HIST, LECTURE], LAB), null);  // a lab isn't its lecture
  assert.equal(Plan.same([], ECON), null);
});

// ------------------------------------------------------------------ clashes

test("clashes: the class and the days they share", () => {
  assert.deepEqual(Plan.clashes(ECON, [CS, HIST, CMDA]), [{ section: HIST, days: ["M", "W", "F"] }]);
});

test("clashes: any of a class's meetings counts, only on the days that cross", () => {
  assert.deepEqual(Plan.clashes(CS, [LECTURE]), [{ section: LECTURE, days: ["M", "W"] }]);
  const evening = made("MATH 1225", meets("TR", 1080, 1140));  // inside CS 2114's Thursday meeting
  assert.deepEqual(Plan.clashes(evening, [CS]), [{ section: CS, days: ["R"] }]);
  assert.deepEqual(Plan.clashes(CS, [evening]), [{ section: evening, days: ["R"] }]);
});

test("clashes: in the schedule's order", () => {
  const math = made("MATH 1225", meets("MWR", 675, 725));
  const hist = { section: HIST, days: ["M", "W"] }, lab = { section: LAB, days: ["R"] };
  assert.deepEqual(Plan.clashes(math, [HIST, ECON, LAB]), [hist, { section: ECON, days: ["M", "W"] }, lab]);
  assert.deepEqual(Plan.clashes(math, [LAB, CS, HIST]), [lab, hist]);
});

test("clashes: days in week order, each once", () => {
  const all = made("ARCH 1016", meets("USFRWTM", 600, 700));
  const twice = made("MATH 1225", meets("FURMSTW", 600, 610), meets("MF", 650, 660));
  assert.deepEqual(Plan.clashes(all, [twice]), [{ section: twice, days: ["M", "T", "W", "R", "F", "S", "U"] }]);
  assert.deepEqual(Plan.clashes(twice, [all]), [{ section: all, days: ["M", "T", "W", "R", "F", "S", "U"] }]);
});

test("clashes: ending the minute another starts is fine", () => {
  const after = made("MATH 1225", meets("MW", 660, 710)), before = made("MATH 1226", meets("MW", 560, 610));
  assert.deepEqual(Plan.clashes(CS, [after, before]), []);
  assert.deepEqual([...Plan.clashes(after, [CS]), ...Plan.clashes(before, [CS])], []);
  const early = made("MATH 1225", meets("M", 659, 710)), late = made("MATH 1226", meets("M", 560, 611));
  assert.deepEqual(Plan.clashes(CS, [early, late]).map((c) => c.section), [early, late]);
});

test("clashes: the same hours on another day are fine", () => {
  assert.deepEqual(Plan.clashes(CS, [LAB]), []);  // Monday and Wednesday at 10:10, Thursday at 10:10
  const saturday = made("MATH 1225", meets("S", 600, 660)), sunday = made("MATH 1226", meets("U", 600, 660));
  assert.deepEqual(Plan.clashes(saturday, [sunday]), []);
  assert.deepEqual(Plan.clashes(saturday, [made("MUS 1104", meets("S", 630, 690))]).map((c) => c.days), [["S"]]);
});

test("clashes: never with its own class, itself included", () => {
  assert.deepEqual(Plan.clashes(CMDA, [CMDA, TWIN]), []);
});

test("clashes: a lecture and a lab of one course are two classes", () => {
  const lab = { ...LAB, crn: "17003", slots: meets("W", 610, 720) };
  assert.deepEqual(Plan.clashes(lab, [LECTURE]), [{ section: LECTURE, days: ["W"] }]);
});

test("clashes: a class without set times overlaps nothing", () => {
  assert.deepEqual(Plan.clashes(ONLINE, [ECON, ONLINE]), []);
  assert.deepEqual(Plan.clashes(ECON, [ONLINE, bare(HIST)]), []);
  assert.deepEqual(Plan.clashes(bare(ECON), [HIST]), []);
  assert.deepEqual(Plan.clashes(ECON, []), []);
});

// ------------------------------------------------------------------ fit

const fits = (state, clashes = []) => ({ state, clashes });

test("fit: overlaps, whatever else couldn't be read", () => {
  const hist = [{ section: HIST, days: ["M", "W", "F"] }];
  assert.deepEqual(Plan.fit(ECON, [HIST]), fits("overlaps", hist));
  assert.deepEqual(Plan.fit({ ...ECON, times_unclear: true }, [UNREAD, HIST]), fits("overlaps", hist));
});

test("fit: a section with unread times is unclear, never a fit", () => {
  assert.deepEqual(Plan.fit({ ...ECON, times_unclear: true }, []), fits("unclear"));
  assert.deepEqual(Plan.fit(UNREAD, [ECON]), fits("unclear"));  // no slots, but not because it has no set time
});

test("fit: unread times in the schedule make a timed section unclear", () => {
  assert.deepEqual(Plan.fit(ECON, [CS, UNREAD]), fits("unclear"));
  assert.deepEqual(Plan.fit(ONLINE, [CS, UNREAD]), fits("untimed"));
});

test("fit: its own class's unread times don't matter", () => {
  assert.deepEqual(Plan.fit(ECON, [{ ...ECON, crn: "15109", times_unclear: true }]), fits("fits"));
});

test("fit: no set time", () => {
  assert.deepEqual(Plan.fit(ONLINE, [ECON]), fits("untimed"));
  assert.deepEqual(Plan.fit(bare(ONLINE), []), fits("untimed"));
});

test("fit: fits", () => {
  assert.deepEqual(Plan.fit(ECON, [CS, CMDA, LECTURE, LAB, ONLINE]), fits("fits"));
  assert.deepEqual(Plan.fit(ECON, []), fits("fits"));
});

// ------------------------------------------------------------------ shared

const stretch = (day, start, end, ...sections) => ({ day, start, end, sections });

test("shared: by day, then time, sections in the order given", () => {
  assert.deepEqual(Plan.shared([HIST, CS, LECTURE, ECON]), [
    stretch("M", 610, 660, CS, LECTURE), stretch("M", 675, 725, HIST, ECON),
    stretch("W", 610, 660, CS, LECTURE), stretch("W", 675, 725, HIST, ECON),
    stretch("F", 675, 725, HIST, ECON)]);
});

test("shared: only the time that crosses", () => {
  const lab = { ...LAB, slots: meets("R", 645, 900) };
  assert.deepEqual(Plan.shared([CMDA, lab]), [stretch("R", 840, 900, CMDA, lab)]);
});

test("shared: three at once give one stretch per set of classes", () => {
  const a = made("A 1", meets("M", 600, 720)), b = made("B 1", meets("M", 630, 690)), c = made("C 1", meets("M", 660, 750));
  assert.deepEqual(Plan.shared([a, b, c]),
    [stretch("M", 630, 660, a, b), stretch("M", 660, 690, a, b, c), stretch("M", 690, 720, a, c)]);
});

test("shared: two sections of one class share nothing, until another class joins", () => {
  assert.deepEqual(Plan.shared([CMDA, TWIN]), []);
  const math = made("MATH 1225", meets("M", 1000, 1060));
  assert.deepEqual(Plan.shared([CMDA, math, TWIN]), [stretch("M", 1000, 1035, CMDA, math, TWIN)]);
});

test("shared: a lecture and a lab of one course are two classes", () => {
  const lab = { ...LAB, slots: meets("W", 610, 720) };
  assert.deepEqual(Plan.shared([LECTURE, lab]), [stretch("W", 610, 660, LECTURE, lab)]);
});

test("shared: a stretch ends when a section joins or leaves, even one of the same class", () => {
  const a = made("A 1", meets("M", 600, 660)), twin = { ...a, crn: "80000", slots: meets("M", 630, 690) };
  const b = made("B 1", meets("M", 600, 690));
  assert.deepEqual(Plan.shared([a, twin, b]),
    [stretch("M", 600, 630, a, b), stretch("M", 630, 660, a, twin, b), stretch("M", 660, 690, twin, b)]);
});

test("shared: back-to-back meetings of one class are one stretch, a gap makes two", () => {
  const long = made("A 1", meets("M", 600, 700));
  const joined = made("B 1", meets("M", 650, 700), meets("M", 600, 650));
  assert.deepEqual(Plan.shared([long, joined]), [stretch("M", 600, 700, long, joined)]);
  const split = made("B 1", meets("M", 660, 700), meets("M", 600, 650));
  assert.deepEqual(Plan.shared([long, split]), [stretch("M", 600, 650, long, split), stretch("M", 660, 700, long, split)]);
});

test("shared: one day never runs into the next, and Saturday and Sunday come last", () => {
  const a = made("A 1", meets("T", 660, 720), meets("M", 600, 660)), b = made("B 1", ...a.slots.map((slot) => [slot]));
  assert.deepEqual(Plan.shared([a, b]), [stretch("M", 600, 660, a, b), stretch("T", 660, 720, a, b)]);
  const week = [made("A 1", meets("USFRWTM", 600, 660)), made("B 1", meets("USFRWTM", 600, 660))];
  assert.equal(Plan.shared(week).map((s) => s.day).join(""), "MTWRFSU");
});

test("shared: nothing when classes only touch, or have no times", () => {
  assert.deepEqual(Plan.shared([made("A 1", meets("M", 600, 660)), made("B 1", meets("M", 660, 720))]), []);
  assert.deepEqual(Plan.shared([ECON, ONLINE, UNREAD, bare(HIST)]), []);
  assert.deepEqual(Plan.shared([]), []);
});

// The slow way to the same answer: who is in class at each minute of the week.
function minuteByMinute(sections) {
  const found = [];
  for (const day of "MTWRFSU") {
    let before = "";
    for (let minute = 0; minute < 1440; minute++) {
      const here = sections.filter((s) => s.slots.some(([d, start, end]) => d === day && start <= minute && minute < end));
      const who = new Set(here.map((s) => s.course)).size > 1 ? here.map((s) => s.crn).join() : "";
      if (who && who === before) found[found.length - 1].end = minute + 1;
      else if (who) found.push(stretch(day, minute, minute + 1, ...here));
      before = who;
    }
  }
  return found;
}

// Park and Miller's generator: the same schedules on every run, so a failure repeats.
let seed = 2027;
const below = (n) => (seed = (seed * 48271) % 2147483647) % n;

// Up to 8 sections of 4 courses, all starting within 2 hours, so they cross, touch and repeat a class often.
// The hours sit around minute 1000, where sorting times as text would go wrong.
const randomSchedule = () => Array.from({ length: below(9) }, () => made(`MATH ${below(4)}`,
  ...Array.from({ length: below(5) }, () => {
    const start = 940 + 5 * below(24);
    return meets(["MW", "TR", "M", "F", "SU"][below(5)], start, start + 5 * (1 + below(20)));
  })));

test("shared: the same as counting minute by minute, on 400 random schedules", () => {
  let stretches = 0;
  for (let n = 1; n <= 400; n++) {
    const sections = randomSchedule();
    const want = minuteByMinute(sections);
    assert.deepEqual({ n, shared: Plan.shared(sections) }, { n, shared: want });
    stretches += want.length;
  }
  assert.ok(stretches > 1000, `only ${stretches} stretches to compare`);
});

// ------------------------------------------------------------------ credits

test("credits: added up", () => {
  assert.deepEqual(Plan.credits([ECON, CS, CMDA]), { total: 12, more: false });
  assert.deepEqual(Plan.credits([ECON, { ...CS, credits: "1.5" }]), { total: 4.5, more: false });
  assert.deepEqual(Plan.credits([LECTURE, LAB]), { total: 4, more: false });  // "0" is a set number too
  assert.deepEqual(Plan.credits([]), { total: 0, more: false });
});

test("credits: variable or missing ones add nothing, and say there are more", () => {
  for (const text of ["1 TO 19", "1 OR 3", "", null, undefined]) {
    assert.deepEqual(Plan.credits([ECON, { ...CS, credits: text }]), { total: 3, more: true }, String(text));
  }
});

// ------------------------------------------------------------------ text

test("listText: commas, then and", () => {
  assert.equal(Plan.listText(["Mon", "Wed", "Fri"]), "Mon, Wed and Fri");
  assert.equal(Plan.listText(["Mon", "Wed"]), "Mon and Wed");
  assert.equal(Plan.listText(["Mon"]), "Mon");
  assert.equal(Plan.listText([]), "");
});

test("clashText: each class with its days", () => {
  assert.equal(Plan.clashText(Plan.clashes(ECON, [HIST])), "HIST 1115 on Mon, Wed and Fri");
  const math = made("MATH 1225", meets("MWR", 675, 725));
  assert.equal(Plan.clashText(Plan.clashes(math, [HIST, LAB])), "HIST 1115 on Mon and Wed; PHYS 2305 lab on Thu");
  assert.equal(Plan.clashText([{ section: CS, days: [..."MTWRFSU"] }]), "CS 2114 on Mon, Tue, Wed, Thu, Fri, Sat and Sun");
  assert.equal(Plan.clashText([]), "");
});

test("clock: 12 is the first hour of its half of the day", () => {
  for (const [minute, text] of [[0, "12:00 AM"], [65, "1:05 AM"], [545, "9:05 AM"], [719, "11:59 AM"], [720, "12:00 PM"],
    [780, "1:00 PM"], [1439, "11:59 PM"], [1440, "12:00 AM"]]) assert.equal(Plan.clock(minute), text);
});

test("span: AM or PM once when both ends share it", () => {
  for (const [start, end, text] of [[610, 660, "10:10–11:00 AM"], [675, 725, "11:15 AM–12:05 PM"],
    [660, 720, "11:00 AM–12:00 PM"], [720, 795, "12:00–1:15 PM"], [1020, 1170, "5:00–7:30 PM"],
    [0, 50, "12:00–12:50 AM"]]) assert.equal(Plan.span(start, end), text);
});

// ------------------------------------------------------------------ the saved list

test("read: the CRNs, in order, each once", () => {
  assert.deepEqual(Plan.read('["15108","13272","15108","13492"]'), ["15108", "13272", "13492"]);
  assert.deepEqual(Plan.read("[]"), []);
});

test("read: anything but a list is an empty schedule", () => {
  for (const text of [null, undefined, "", "13272", '"13272"', "null", "true", '{"crns":["13272"]}', '{"0":"13272","length":1}',
    '["13272"', "\u0000junk"]) assert.deepEqual(Plan.read(text), [], String(text));
});

test("read: only strings of exactly 5 digits", () => {
  assert.deepEqual(Plan.read(JSON.stringify([13272, "1327", "132722", "1327a", " 13272", "13272\n", "１３２７２", "", null,
    ["13272"], { crn: "13272" }, "15108"])), ["15108"]);
});

test("read: at most 12, and neither repeats nor bad ones use up a place", () => {
  const crns = Array.from({ length: 5000 }, (_, i) => String(10000 + i));
  assert.equal(Plan.MAX, 12);
  assert.deepEqual(Plan.read(JSON.stringify(crns)), crns.slice(0, 12));
  const crowded = [...Array(50).fill("x"), ...Array(50).fill("13272"), ...crns];
  assert.deepEqual(Plan.read(JSON.stringify(crowded)), ["13272", ...crns.slice(0, 11)]);
});

// ------------------------------------------------------------------ the file itself

test("no function changes what it is given", () => {
  const s = made("MATH 1225", meets("RWM", 650, 725), meets("M", 600, 650));
  const plan = [LAB, { ...HIST, slots: [...HIST.slots].reverse() }, ONLINE, CS, bare(ECON), TWIN, CMDA];
  const given = structuredClone({ s, plan, words: ["Wed", "Mon", "Fri"], clashes: Plan.clashes(s, plan) });
  const before = structuredClone(given);
  Plan.name(given.s);
  Plan.classKey(given.s);
  Plan.clashes(given.s, given.plan);
  Plan.fit(given.s, given.plan);
  Plan.same(given.plan, given.s);
  Plan.shared(given.plan);
  Plan.credits(given.plan);
  Plan.listText(given.words);
  Plan.clashText(given.clashes);
  assert.equal(given.clashes.length, 3);
  assert.deepEqual(given, before);
});

// The page's scripts share one set of globals: a name taken twice stops the second script from running.
test("the page gets one new name, Plan", () => {
  const source = fs.readFileSync(FILE, "utf8");
  const page = vm.createContext({});
  vm.runInContext(source, page);
  const words = new Set(source.match(/[A-Za-z_$][\w$]*/g));
  words.delete("undefined");  // JavaScript's own, refused after any script
  const taken = [...words].filter((word) => {
    try { vm.runInContext(`let ${word};`, page); } catch (e) { return /already been declared/.test(e.message); }
  });
  assert.deepEqual(taken, ["Plan"]);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exitCode = failed ? 1 : 0;
