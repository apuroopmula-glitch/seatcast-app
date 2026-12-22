// Opens VT's UDC grade page in one window docked at the right of the screen,
// and reuses it for the next course. It only opens the page the student clicked:
// it never loads, reads or sends grade data.
// Its only network requests are to Seatcast's own API, for a course's sections and grade history.
const SEATCAST = "https://seatcast.net/api/";
const cache = new Map(); // "sections|course" or "grades|course" -> {at, value}, kept 2 minutes (grades 30)

const inFlight = new Map(); // same keys: the request on its way, shared by tabs asking at once

// The extension's only network request: Seatcast's own API, with a course code and nothing else.
async function seatcastJson(path) {
  const r = await fetch(SEATCAST + path, { credentials: "omit" });
  if (!r.ok) throw new Error(`Seatcast answered ${r.status}`);
  return r.json();
}

function cached(key, maxAge, load) {
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < maxAge) return Promise.resolve(hit.value);
  if (!inFlight.has(key)) inFlight.set(key, load().then((value) => {
    cache.set(key, { at: Date.now(), value });
    return value;
  }).finally(() => inFlight.delete(key)));
  return inFlight.get(key);
}

const courseSections = (course) => cached(`sections|${course}`, 120000, async () => {
  const data = await seatcastJson("search?q=" + encodeURIComponent(course));
  const keep = ["crn", "course", "title", "status", "meetings", "checked", "instructor"];
  return (data.sections || []).filter((s) => s.course === course)
    .map((s) => Object.fromEntries(keep.map((k) => [k, s[k] ?? null])));
});

const courseGrades = (course) => cached(`grades|${course}`, 1800000, async () => {
  const data = await seatcastJson("courses/" + encodeURIComponent(course) + "/grades");
  return { course, instructors: (data.instructors || []).map((i) => ({ key: i.key, terms: i.terms, gpa: i.gpa, dist: i.dist, rmp_url: i.rmp_url })) };
});
const WIDTH = 1044; // under 1024, VT's page opens with its filters over a blurred table

let pending = Promise.resolve(); // one open at a time, so a double click can't make two windows

function isUdcUrl(url) {
  try {
    const u = new URL(url);
    return u.origin === "https://udc.vt.edu" && u.pathname === "/irdata/data/courses/grades";
  } catch {
    return false;
  }
}

async function openGrades(url, screenSize) {
  const { gradesWindow } = await chrome.storage.session.get("gradesWindow");
  if (gradesWindow) {
    try {
      const [tab] = await chrome.tabs.query({ windowId: gradesWindow });
      if (tab) {
        await chrome.tabs.update(tab.id, { url });
        await chrome.windows.update(gradesWindow, { focused: true });
        return;
      }
    } catch { /* the student closed it */ }
  }
  const w = screenSize || { left: 0, width: 1440, top: 0, height: 900 };
  const width = Math.min(WIDTH, w.width);
  let win;
  try {
    win = await chrome.windows.create({
      url, type: "popup", width, height: w.height,
      left: Math.max(0, w.left + w.width - width), top: w.top,
    });
  } catch {
    win = await chrome.windows.create({ url, type: "popup", width }); // odd screen sizes: let Chrome place it
  }
  await chrome.storage.session.set({ gradesWindow: win.id });
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id) return;
  const isCourse = /^[A-Z]{2,5} \d{4}[A-Z]?$/.test(String(msg?.course));
  if (msg?.type === "course-grades" && isCourse) {
    courseGrades(msg.course).then((grades) => reply({ ok: true, grades }), (e) => reply({ ok: false, error: String(e.message || e) }));
    return true;
  }
  if (msg?.type === "course-sections" && isCourse) {
    courseSections(msg.course).then((sections) => reply({ ok: true, sections }), (e) => reply({ ok: false, error: String(e.message || e) }));
    return true;
  }
  if (msg?.type !== "open-grades" || !isUdcUrl(msg.url)) return;
  pending = pending.catch(() => {}).then(() => openGrades(msg.url, msg.screen));
  pending.then(() => reply({ ok: true }), (e) => reply({ ok: false, error: String(e) }));
  return true;
});

chrome.windows.onRemoved.addListener(async (id) => {
  const { gradesWindow } = await chrome.storage.session.get("gradesWindow");
  if (gradesWindow === id) await chrome.storage.session.remove("gradesWindow");
});
