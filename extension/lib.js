// Pure helpers shared by the content scripts and the popup, and tested in Node.
// Nothing here touches the network.
(function () {
  const UDC_GRADES = "https://udc.vt.edu/irdata/data/courses/grades";

  // Python's quote(safe="") also encodes ! ' ( ) *, which encodeURIComponent leaves alone.
  const quote = (s) => encodeURIComponent(s).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());

  // VT's UDC grade page, filtered to one course. Same link as grades.udc_url on the server.
  function udcUrl(course, title) {
    const [subject, number] = String(course || "").trim().split(/[ -]+/);
    if (!subject) return null;
    const selections = [{ field: "subject_code", values: [subject] }];
    const t = (title || "").trim();
    if (number && t) selections.push({ field: "course_number", values: [`${number} - ${t} (${subject})`], byName: true });
    return UDC_GRADES + "?dtmgr=" + quote(JSON.stringify({ selections }));
  }

  // Which course a UDC link is filtered to, or null.
  function courseFromUdcUrl(url) {
    try {
      const raw = new URL(url).searchParams.get("dtmgr");
      if (!raw) return null;
      const sel = JSON.parse(raw).selections || [];
      const subject = (sel.find((s) => s.field === "subject_code") || {}).values?.[0];
      if (!subject) return null;
      const name = (sel.find((s) => s.field === "course_number") || {}).values?.[0] || "";
      const m = name.match(/^(\w+) - (.*) \(\w+\)$/s);
      return { subject, number: m ? m[1] : null, title: m ? m[2] : null };
    } catch {
      return null;
    }
  }

  // True only for VT's UDC grade page itself (https, that exact path), whatever the query.
  function isUdcUrl(url) {
    try {
      const u = new URL(url);
      return u.origin === "https://udc.vt.edu" && u.pathname === "/irdata/data/courses/grades";
    } catch {
      return false;
    }
  }

  const courseKey = (c) => String(c || "").trim().toUpperCase().replace(/[\s-]+/g, " ");

  // "M W 4:00PM 5:15PM SURGE 103A | T R 2:00PM 3:15PM SEITZ 300" -> "MW 4:00–5:15 PM · TR 2:00–3:15 PM"
  function shortMeetings(str) {
    if (!str) return "";
    return String(str).split(" | ").map((g) => {
      const m = g.trim().match(/^([MTWRFSU](?: [MTWRFSU])*) (\d{1,2}:\d{2})(AM|PM) (\d{1,2}:\d{2})(AM|PM)/);
      if (!m) return g.trim();
      const [, days, a, ap, b, bp] = m;
      return `${days.replace(/ /g, "")} ${ap === bp ? `${a}–${b} ${bp}` : `${a} ${ap}–${b} ${bp}`}`;
    }).join(" · ");
  }

  function agoText(iso, now = Date.now()) {
    const t = Date.parse(iso);
    if (!iso || Number.isNaN(t)) return "";
    const min = Math.round((now - t) / 60000);
    if (min < 1) return "just now";
    if (min < 60) return `${min} min ago`;
    return `${Math.round(min / 60)} h ago`;
  }

  const LABELS = { open: "Open", full: "Full", held: "Seats held elsewhere", removed: "No longer listed", unknown: "Not checked yet" };
  function sectionView(s, now = Date.now()) {
    return {
      crn: String(s.crn), status: s.status,
      dot: s.status === "open" ? "green" : s.status === "full" ? "red" : "grey",
      label: LABELS[s.status] || "Not checked yet",
      meetings: shortMeetings(s.meetings), professor: s.instructor || null, checked: agoText(s.checked, now),
    };
  }

  const TITLES = new Set(["dr", "prof", "professor", "mr", "mrs", "ms", "jr", "sr", "ii", "iii", "iv", "phd"]);
  const lastName = (name) => String(name || "").toLowerCase().replace(/[^a-z\s'-]/g, " ").split(/\s+/).filter((w) => w && !TITLES.has(w)).pop() || "";
  const sameProfessor = (a, b) => !!a && !!b && lastName(a) === lastName(b);

  // Class Search writes "S. Doe" or "J. A. Van Dyke"; Seatcast's grade table keys professors by last name ("doe").
  function profKey(name) {
    const words = String(name || "").trim().split(/\s+/).filter(Boolean);
    while (words.length > 1 && /^[A-Z]{1,3}\.?$/.test(words[0])) words.shift();
    const key = words.join(" ").toLowerCase();
    return /^[a-z][a-z' -]*$/.test(key) && !["staff", "tba", "n/a"].includes(key) && words.length < 4 ? key : null;
  }

  const RMP_SEARCH = /^https:\/\/www\.ratemyprofessors\.com\/search\/professors\/\d+\?q=[^<>"\s]*$/;

  // That professor's grades in the course, from Seatcast's /api/courses/{course}/grades.
  function profGrades(grades, name) {
    const key = profKey(name);
    const p = key && (grades?.instructors || []).find((i) => i.key === key);
    if (!p || !p.dist) return null;
    const terms = `${p.terms} term${p.terms === 1 ? "" : "s"}`;
    return { text: `A ${Math.round(p.dist.A)}% · GPA ${Number(p.gpa).toFixed(2)} · ${terms}`,
      rmp: RMP_SEARCH.test(String(p.rmp_url || "")) ? p.rmp_url : null };
  }

  function addRecentSection(list, item, max = 8) {
    return [item, ...(list || []).filter((i) => i.crn !== item.crn)].slice(0, max);
  }

  // Watched sections first, then recently clicked ones; a recent entry fills in what a ticket lacks.
  function mergeCrns(watching, recent) {
    const rec = recent || [];
    const out = (watching || []).map((w) => ({ ...(rec.find((r) => r.crn === w.crn) || {}), ...w,
      professor: w.professor || rec.find((r) => r.crn === w.crn)?.professor || null, watching: true }));
    for (const r of rec) if (!out.some((o) => o.crn === r.crn)) out.push({ ...r, watching: false });
    return out;
  }

  function addRecent(list, item, max = 5) {
    return [item, ...(list || []).filter((i) => i.course !== item.course)].slice(0, max);
  }

  const api = { UDC_GRADES, udcUrl, courseFromUdcUrl, isUdcUrl, addRecent, addRecentSection, mergeCrns, courseKey, shortMeetings, agoText, sectionView, sameProfessor, profKey, profGrades };
  globalThis.SeatcastExt = api;
  if (typeof module !== "undefined") module.exports = api;
})();
