import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { udcUrl, courseFromUdcUrl, addRecent } = createRequire(import.meta.url)("../lib.js");

// Expected strings come from grades.udc_url in Python, so both sides build the same link.
const CS2114 = "https://udc.vt.edu/irdata/data/courses/grades?dtmgr=%7B%22selections%22%3A%5B%7B%22field%22%3A%22subject_code%22%2C%22values%22%3A%5B%22CS%22%5D%7D%2C%7B%22field%22%3A%22course_number%22%2C%22values%22%3A%5B%222114%20-%20Softw%20Des%20%26%20Data%20Structures%20%28CS%29%22%5D%2C%22byName%22%3Atrue%7D%5D%7D";
const CS_ONLY = "https://udc.vt.edu/irdata/data/courses/grades?dtmgr=%7B%22selections%22%3A%5B%7B%22field%22%3A%22subject_code%22%2C%22values%22%3A%5B%22CS%22%5D%7D%5D%7D";

test("udcUrl matches grades.udc_url", () => {
  assert.equal(udcUrl("CS 2114", "Softw Des & Data Structures"), CS2114);
  assert.equal(udcUrl("CS-2114", " Softw Des & Data Structures "), CS2114);
});
test("udcUrl without a title sets only the subject", () => {
  assert.equal(udcUrl("CS 2114"), CS_ONLY);
  assert.equal(udcUrl("CS 2114", ""), CS_ONLY);
});
test("udcUrl with no course is null", () => {
  assert.equal(udcUrl(""), null);
  assert.equal(udcUrl(undefined), null);
});
test("courseFromUdcUrl round-trips", () => {
  assert.deepEqual(courseFromUdcUrl(CS2114), { subject: "CS", number: "2114", title: "Softw Des & Data Structures" });
  assert.deepEqual(courseFromUdcUrl(CS_ONLY), { subject: "CS", number: null, title: null });
  assert.equal(courseFromUdcUrl(udcUrl("MATH 1225", "Calc (Honors)")).title, "Calc (Honors)");
});
test("courseFromUdcUrl on a bare or broken link is null", () => {
  assert.equal(courseFromUdcUrl("https://udc.vt.edu/irdata/data/courses/grades"), null);
  assert.equal(courseFromUdcUrl("https://udc.vt.edu/irdata/data/courses/grades?dtmgr=%7Bbad"), null);
  assert.equal(courseFromUdcUrl("not a url"), null);
});
test("addRecent: newest first, no duplicate course, at most 5", () => {
  let list = [];
  for (const c of ["A 1", "B 2", "C 3", "D 4", "E 5", "F 6"]) list = addRecent(list, { course: c, title: "", url: "u" });
  assert.deepEqual(list.map((i) => i.course), ["F 6", "E 5", "D 4", "C 3", "B 2"]);
  list = addRecent(list, { course: "C 3", title: "new", url: "u2" });
  assert.deepEqual(list.map((i) => i.course), ["C 3", "F 6", "E 5", "D 4", "B 2"]);
  assert.equal(list[0].title, "new");
});

test("isUdcUrl accepts only VT's grade page", async () => {
  const { isUdcUrl } = createRequire(import.meta.url)("../lib.js");
  assert.equal(isUdcUrl(CS2114), true);
  assert.equal(isUdcUrl("https://udc.vt.edu/irdata/data/courses/grades"), true);
  for (const bad of ["javascript:alert(1)", "https://udc.vt.edu/irdata/data/courses/gradesX", "https://udc.vt.edu/irdata/data/courses/grades/../../x",
    "http://udc.vt.edu/irdata/data/courses/grades", "https://evil.example/irdata/data/courses/grades", "", null])
    assert.equal(isUdcUrl(bad), false, String(bad));
});

const L = createRequire(import.meta.url)("../lib.js");
test("shortMeetings turns VT's meeting string into a short line", () => {
  assert.equal(L.shortMeetings("M W 4:00PM 5:15PM SURGE 103A | T R 2:00PM 3:15PM SEITZ 300"), "MW 4:00–5:15 PM · TR 2:00–3:15 PM");
  assert.equal(L.shortMeetings("T R 9:30AM 10:20AM SURGE 104B | M 4:00PM 6:30PM MCB 224"), "TR 9:30–10:20 AM · M 4:00–6:30 PM");
  assert.equal(L.shortMeetings("M W 11:15AM 12:30PM X 1"), "MW 11:15 AM–12:30 PM");
  assert.equal(L.shortMeetings("ONLINE"), "ONLINE");
  assert.equal(L.shortMeetings(""), "");
  assert.equal(L.shortMeetings(null), "");
});
test("agoText", () => {
  const now = Date.parse("2026-12-21T03:00:00Z");
  assert.equal(L.agoText("2026-12-21T02:59:40Z", now), "just now");
  assert.equal(L.agoText("2026-12-21T02:48:00Z", now), "12 min ago");
  assert.equal(L.agoText("2026-12-21T00:00:00Z", now), "3 h ago");
  assert.equal(L.agoText(null, now), "");
});
test("sectionView: green when open, red when full, grey otherwise", () => {
  const now = Date.parse("2026-12-21T03:00:00Z");
  const base = { crn: "13272", meetings: "M W 4:00PM 5:15PM SURGE 103A", checked: "2026-12-21T02:48:00Z", instructor: null };
  assert.deepEqual(L.sectionView({ ...base, status: "open" }, now),
    { crn: "13272", status: "open", dot: "green", label: "Open", meetings: "MW 4:00–5:15 PM", professor: null, checked: "12 min ago" });
  assert.equal(L.sectionView({ ...base, status: "full" }, now).dot, "red");
  assert.equal(L.sectionView({ ...base, status: "full" }, now).label, "Full");
  const held = L.sectionView({ ...base, status: "held", instructor: "Jane Smith" }, now);
  assert.equal(held.dot, "grey");
  assert.equal(held.label, "Seats held elsewhere");
  assert.equal(held.professor, "Jane Smith");
});
test("courseKey normalizes course codes", () => {
  assert.equal(L.courseKey("CS-2114"), "CS 2114");
  assert.equal(L.courseKey(" cs 2114 "), "CS 2114");
  assert.equal(L.courseKey(""), "");
});
test("sameProfessor matches by last name, ignoring titles", () => {
  assert.equal(L.sameProfessor("Jane Q. Smith", "Smith"), true);
  assert.equal(L.sameProfessor("Dr. Jane Smith Jr.", "Jane Smith"), true);
  assert.equal(L.sameProfessor("Jane Smith", "John Smithers"), false);
  assert.equal(L.sameProfessor(null, "Smith"), false);
});

test("addRecentSection: newest first, one per CRN, at most 8", () => {
  let list = [];
  for (let i = 0; i < 10; i++) list = L.addRecentSection(list, { crn: String(10000 + i), course: "CS 2114" });
  assert.equal(list.length, 8);
  assert.equal(list[0].crn, "10009");
  list = L.addRecentSection(list, { crn: "10005", course: "CS 2114", professor: "Jane Smith" });
  assert.equal(list[0].crn, "10005");
  assert.equal(list[0].professor, "Jane Smith");
  assert.equal(list.filter((i) => i.crn === "10005").length, 1);
});
test("mergeCrns: watched first, recent duplicates dropped", () => {
  const out = L.mergeCrns([{ crn: "1", course: "A 1" }], [{ crn: "2", course: "B 2", professor: "P" }, { crn: "1", course: "A 1", professor: "Q" }]);
  assert.deepEqual(out.map((i) => [i.crn, i.watching]), [["1", true], ["2", false]]);
  assert.equal(out[0].professor, "Q"); // the recent entry fills in what the ticket lacks
  assert.deepEqual(L.mergeCrns(undefined, undefined), []);
});

test("profKey: Class Search's 'S. Doe' matches the grade table's 'doe'", () => {
  assert.equal(L.profKey("S. Doe"), "doe");
  assert.equal(L.profKey("C. Roe"), "roe");
  assert.equal(L.profKey("J. A. Van Dyke"), "van dyke");
  assert.equal(L.profKey("Staff"), null);
  assert.equal(L.profKey(""), null);
});
test("profGrades: the matching professor's line, or null", () => {
  const g = { instructors: [{ key: "doe", terms: 6, gpa: 3.402, graded: 1000, dist: { A: 55.1, B: 35, C: 7, D: 2, F: 0.9 }, rmp_url: "https://www.ratemyprofessors.com/search/professors/1349?q=Doe" }] };
  assert.deepEqual(L.profGrades(g, "S. Doe"), { text: "A 55% · GPA 3.40 · 6 terms", rmp: "https://www.ratemyprofessors.com/search/professors/1349?q=Doe" });
  assert.equal(L.profGrades(g, "C. Roe"), null);
  assert.equal(L.profGrades(null, "S. Doe"), null);
  // An RMP link that isn't RMP's own search is dropped.
  g.instructors[0].rmp_url = "javascript:alert(1)";
  assert.equal(L.profGrades(g, "S. Doe").rmp, null);
});
