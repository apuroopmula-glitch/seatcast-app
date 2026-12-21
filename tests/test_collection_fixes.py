"""Offline tests for the Seatcast collection fixes. No network: pages come from saved files.

Usage
  python test_collection_fixes.py CODE_DIR FIXTURES_DIR

  CODE_DIR      folder with scrape.py and db.py
  FIXTURES_DIR  saved Timetable pages (form.html, cmda_all_202701.html, cmda_open_202701.html,
                no_sections_found.html)
"""

import functools
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

CODE = Path(sys.argv[1]).resolve()
FIX = Path(sys.argv[2]).resolve()
sys.path.insert(0, str(CODE))

import db  # noqa: E402
import scrape  # noqa: E402

TERM = "202701"
FORM = (FIX / "form.html").read_text()
ALL = (FIX / "cmda_all_202701.html").read_text()
OPEN = (FIX / "cmda_open_202701.html").read_text()
NONE = (FIX / "no_sections_found.html").read_text()
CATALOG = scrape.parse_sections(ALL)
OPEN_ROWS = scrape.parse_sections(OPEN)
OPEN_CRNS = sorted(s["crn"] for s in OPEN_ROWS)
FULL_CRNS = sorted(s["crn"] for s in CATALOG if s["crn"] not in OPEN_CRNS)

HEADER = ["CRN", "Course", "Title", "Schedule Type", "Modality", "Cr Hrs", "Capacity",
          "Instructor", "Days", "Begin", "End", "Location", "Exam"]


class StopLoop(Exception):
    pass


class Clock:
    """Stands in for db.now_iso: one minute later on every call, so order is never a tie."""

    def __init__(self):
        self.t = datetime(2027, 1, 4, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        self.t += timedelta(minutes=1)
        return self.t.isoformat(timespec="seconds")


def page(sections) -> str:
    """A results page in the Timetable's layout, built from section dicts."""
    if not sections:
        return NONE
    rows = ["<tr>" + "".join(f"<td>{h}</td>" for h in HEADER) + "</tr>"]
    for s in sections:
        cells = [s["crn"], s["course"], s["title"], s["schedule_type"], s["modality"], s["credits"],
                 s["capacity"], s["instructor"], "M W", "9:05AM", "9:55AM", "TBA", "13T"]
        rows.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    return "<html><body><table><tr><td>menu</td></tr></table><table>" + "".join(rows) + "</table></body></html>"


def without(sections, crns):
    return [s for s in sections if s["crn"] not in set(crns)]


def made_up(subject, n, start=90000):
    return [dict(crn=str(start + i), course=f"{subject}-{1000 + i}", title="Made up", schedule_type="L",
                 modality="Face-to-Face Instruction", credits="3", capacity=30, instructor="N/A", meetings="")
            for i in range(n)]


class Resp:
    """A stand-in for requests.Response."""

    def __init__(self, status=200, text="", headers=None, body=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class FakeHTTP:
    """A stand-in for requests or a requests.Session: answers with queued responses or exceptions."""

    def __init__(self, *responses, clock=None, duration=0.0):
        self.responses = list(responses)
        self.clock = clock
        self.duration = duration
        self.headers = {}
        self.calls = []

    def request(self, method, url, data=None, timeout=None, json=None):
        self.calls.append((method, url, data if data is not None else json, timeout))
        if self.clock is not None:
            self.clock.t += self.duration
        v = self.responses.pop(0)
        if isinstance(v, BaseException):
            raise v
        return v

    def post(self, url, data=None, json=None, timeout=None):
        return self.request("POST", url, data=data, json=json, timeout=timeout)

    def get(self, url, timeout=None):
        return self.request("GET", url, timeout=timeout)


class FakeTT(scrape.Timetable):
    """Serves saved or made-up pages instead of calling VT."""

    def __init__(self, pages, form=FORM):
        super().__init__(delay=0)
        self.pages = pages  # (subject, open_only) -> page, exception, or list of those (one per call)
        self.form = form
        self.calls = []

    def _request(self, method, url, data=None, tries=3):
        if method == "GET":
            v = self.form
        else:
            key = (data["subj_code"], data["open_only"] == "on")
            if data.get("crn"):
                key += (data["crn"],)
            self.calls.append(key)
            v = self.pages[key]
        if isinstance(v, list):
            v = v.pop(0)
        if isinstance(v, BaseException):
            raise v
        return v


def cmda(catalog=ALL, open_=OPEN):
    return {("CMDA", False): catalog, ("CMDA", True): open_}


def new_db():
    tmp = tempfile.mkdtemp(prefix="hs-test-")
    path = Path(tmp) / "test.db"
    return db.connect(path), path


def snaps(conn, crn=None):
    if crn:
        return conn.execute("SELECT * FROM snapshots WHERE crn=? ORDER BY id", (crn,)).fetchall()
    return conn.execute("SELECT * FROM snapshots ORDER BY id").fetchall()


def obs(conn):
    return conn.execute("SELECT * FROM observations ORDER BY id").fetchall()


def sweep(conn, pages, refresh, subjects=("CMDA",)):
    return scrape.sweep(FakeTT(pages), conn, TERM, list(subjects), refresh_catalog=refresh)


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def text(self):
        return "\n".join(r.getMessage() for r in self.records)


CAPTURE = LogCapture()
logging.getLogger("seatcast").addHandler(CAPTURE)
logging.getLogger("seatcast").setLevel(logging.INFO)
logging.getLogger("seatcast").propagate = False


# --------------------------------------------------------------------------- tests

def test_fixtures_parse():
    assert len(CATALOG) == 57, len(CATALOG)
    assert len(OPEN_ROWS) == 10, len(OPEN_ROWS)
    assert set(OPEN_CRNS) <= {s["crn"] for s in CATALOG}
    assert any(s["instructor"] == "N/A" for s in CATALOG), "N/A instructors should survive parsing"


def test_bad_pages_raise_timetable_error():
    small_table = "<html><body><table><tr><td>a</td></tr></table></body></html>"
    for html in ["", "   ", "<html></html>", "<html><body><p>Service Unavailable</p></body></html>",
                 "not html at all", small_table, "<table>"]:
        try:
            scrape.parse_sections(html)
        except scrape.TimetableError:
            continue
        raise AssertionError(f"no TimetableError for {html!r}")


def test_first_sweep_on_real_pages():
    conn, _ = new_db()
    r = sweep(conn, cmda(), refresh=True)
    assert r["ok"] == 1 and r["failed"] == 0 and r["changes"] == Counter(new=57), r
    assert Counter(x["status"] for x in snaps(conn)) == Counter(full=47, open=10)
    assert all(x["prev_ts"] is None for x in snaps(conn))
    run = conn.execute("SELECT * FROM runs").fetchone()
    assert all(x["run_id"] == run["id"] for x in snaps(conn))
    assert run["subjects_ok"] == 1 and run["changes"] == 57 and run["finished"]
    (o,) = obs(conn)
    assert o["ok"] == 1 and o["n_listed"] == 57 and o["n_open"] == 10 and o["error"] is None
    assert o["open_crns"].split() == OPEN_CRNS
    assert conn.execute("SELECT COUNT(*) FROM sections WHERE last_catalog_seen IS NULL").fetchone()[0] == 0


def test_quiet_fill_reopen_with_prev_ts():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    r = sweep(conn, cmda(), refresh=False)
    assert r["changes"] == Counter(), r
    o = obs(conn)
    assert o[1]["open_crns"] is None and o[1]["n_open"] == 10 and o[1]["n_listed"] is None
    x = OPEN_CRNS[0]
    r = sweep(conn, cmda(open_=page(without(OPEN_ROWS, [x]))), refresh=False)
    assert r["changes"] == Counter(filled=1), r
    o = obs(conn)
    last = snaps(conn, x)[-1]
    run3 = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
    assert last["status"] == "full" and last["prev_ts"] == o[1]["ts"] and last["ts"] == o[2]["ts"]
    assert last["run_id"] == run3
    assert o[2]["open_crns"].split() == OPEN_CRNS[1:]
    r = sweep(conn, cmda(), refresh=False)
    assert r["changes"] == Counter(opened=1), r
    last = snaps(conn, x)[-1]
    o = obs(conn)
    assert last["status"] == "open" and last["prev_ts"] == o[2]["ts"]
    assert o[3]["open_crns"].split() == OPEN_CRNS


def test_capacity_change():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    rows = [dict(s) for s in OPEN_ROWS]
    rows[0]["capacity"] = (rows[0]["capacity"] or 0) + 5
    r = sweep(conn, cmda(open_=page(rows)), refresh=False)
    assert r["changes"] == Counter(capacity=1), r


def test_removed_full_section_stops_being_logged():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    y = FULL_CRNS[0]
    r = sweep(conn, cmda(catalog=page(without(CATALOG, [y]))), refresh=True)
    assert r["changes"] == Counter(removed=1), r
    assert [x["status"] for x in snaps(conn, y)] == ["full", "removed"]
    sec = conn.execute("SELECT * FROM sections WHERE crn=?", (y,)).fetchone()
    assert sec["removed_at"] is not None
    assert y not in db.crns_for_subject(conn, TERM, "CMDA")
    for _ in range(3):
        assert sweep(conn, cmda(), refresh=False)["changes"] == Counter()
    assert len(snaps(conn, y)) == 2


def test_removed_open_section_is_not_a_fill():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    z = OPEN_CRNS[0]
    r = sweep(conn, cmda(page(without(CATALOG, [z])), page(without(OPEN_ROWS, [z]))), refresh=True)
    assert r["changes"] == Counter(removed=1), r
    assert [x["status"] for x in snaps(conn, z)] == ["open", "removed"]


def test_open_section_dropped_between_refreshes():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    z = OPEN_CRNS[1]
    sweep(conn, cmda(open_=page(without(OPEN_ROWS, [z]))), refresh=False)
    r = sweep(conn, cmda(page(without(CATALOG, [z])), page(without(OPEN_ROWS, [z]))), refresh=True)
    assert r["changes"] == Counter(removed=1), r
    assert [x["status"] for x in snaps(conn, z)] == ["open", "full", "removed"]


def test_relisted():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    y, z = FULL_CRNS[0], OPEN_CRNS[0]
    sweep(conn, cmda(page(without(CATALOG, [y, z])), page(without(OPEN_ROWS, [z]))), refresh=True)
    r = sweep(conn, cmda(), refresh=True)
    assert r["changes"] == Counter(relisted=2), r
    assert [x["status"] for x in snaps(conn, y)] == ["full", "removed", "full"]
    assert [x["status"] for x in snaps(conn, z)] == ["open", "removed", "open"]
    assert conn.execute("SELECT COUNT(*) FROM sections WHERE removed_at IS NOT NULL").fetchone()[0] == 0


def test_new_open_section_between_refreshes():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    extra = made_up("CMDA", 1, start=99990)
    r = sweep(conn, cmda(open_=page(OPEN_ROWS + extra)), refresh=False)
    assert r["changes"] == Counter(new=1), r
    sec = conn.execute("SELECT * FROM sections WHERE crn='99990'").fetchone()
    assert sec["last_catalog_seen"] is None
    # Next refresh: still open but missing from the full list (race between the two requests):
    # it was in the open list, so it must not be removed.
    r = sweep(conn, cmda(open_=page(OPEN_ROWS + extra)), refresh=True)
    assert r["changes"] == Counter(), r
    # Listed in the full list later: last_catalog_seen gets set, last_seen moves on.
    sweep(conn, cmda(catalog=page(CATALOG + extra), open_=page(OPEN_ROWS + extra)), refresh=True)
    sec = conn.execute("SELECT * FROM sections WHERE crn='99990'").fetchone()
    assert sec["last_catalog_seen"] is not None


def test_open_list_does_not_overwrite_catalog_time():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    x = OPEN_CRNS[0]
    before = conn.execute("SELECT * FROM sections WHERE crn=?", (x,)).fetchone()
    sweep(conn, cmda(), refresh=False)
    after = conn.execute("SELECT * FROM sections WHERE crn=?", (x,)).fetchone()
    assert after["last_catalog_seen"] == before["last_catalog_seen"]
    assert after["last_seen"] > before["last_seen"]


def test_small_removals_are_immediate():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    gone = FULL_CRNS[:5]
    r = sweep(conn, cmda(catalog=page(without(CATALOG, gone))), refresh=True)
    assert r["changes"] == Counter(removed=5), r


def test_mass_drop_needs_a_second_look():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    truncated = page(CATALOG[:10])
    CAPTURE.records.clear()
    r = sweep(conn, cmda(catalog=truncated), refresh=True)
    assert r["changes"] == Counter(), r
    assert "only if the next refresh agrees" in CAPTURE.text()
    assert obs(conn)[-1]["n_listed"] == 10
    # The page comes back whole: nothing was lost.
    r = sweep(conn, cmda(), refresh=True)
    assert r["changes"] == Counter(), r
    # Two short lists in a row: now the missing sections are removed.
    sweep(conn, cmda(catalog=truncated), refresh=True)
    r = sweep(conn, cmda(catalog=truncated), refresh=True)
    listed = {s["crn"] for s in CATALOG[:10]} | set(OPEN_CRNS)
    assert r["changes"] == Counter(removed=57 - len(listed)), r


def test_empty_full_list_needs_a_second_look():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    r = sweep(conn, cmda(catalog=NONE), refresh=True)
    assert r["changes"] == Counter(), r
    assert obs(conn)[-1]["n_listed"] == 0
    r = sweep(conn, cmda(catalog=NONE), refresh=True)
    assert r["changes"] == Counter(removed=47), r


def test_no_open_sections_page():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    r = sweep(conn, cmda(open_=NONE), refresh=False)
    assert r["ok"] == 1 and r["changes"] == Counter(filled=10), r
    o = obs(conn)[-1]
    assert o["ok"] == 1 and o["n_open"] == 0 and o["open_crns"] == ""


def test_no_table_page_skips_subject_only():
    conn, _ = new_db()
    cs = made_up("CS", 3)
    pages = {("CMDA", False): ALL, ("CMDA", True): "<html><body><p>Service Unavailable</p></body></html>",
             ("CS", False): page(cs), ("CS", True): page(cs[:1])}
    r = sweep(conn, pages, refresh=True, subjects=("CMDA", "CS"))
    assert r["ok"] == 1 and r["failed"] == 1, r
    o = {x["subject"]: x for x in obs(conn)}
    assert o["CMDA"]["ok"] == 0 and "no results table" in o["CMDA"]["error"], dict(o["CMDA"])
    assert o["CS"]["ok"] == 1 and o["CS"]["n_open"] == 1
    assert conn.execute("SELECT COUNT(*) FROM sections WHERE course LIKE 'CMDA-%'").fetchone()[0] == 0
    run = conn.execute("SELECT * FROM runs").fetchone()
    assert run["subjects_ok"] == 1 and run["subjects_failed"] == 1


def test_empty_body_and_unexpected_errors_are_contained():
    conn, _ = new_db()
    cs = made_up("CS", 2)
    pages = {("CMDA", False): ALL, ("CMDA", True): "",
             ("MATH", False): RuntimeError("boom"),
             ("CS", False): page(cs), ("CS", True): page(cs)}
    r = sweep(conn, pages, refresh=True, subjects=("CMDA", "MATH", "CS"))
    assert r["ok"] == 1 and r["failed"] == 2, r
    o = {x["subject"]: x for x in obs(conn)}
    assert o["CMDA"]["ok"] == 0 and o["MATH"]["error"] == "RuntimeError: boom"
    assert o["CS"]["ok"] == 1


def test_failed_check_after_partial_writes_is_rolled_back():
    conn, _ = new_db()
    real = db.record_if_changed
    db.record_if_changed = lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error"))
    try:
        r = sweep(conn, cmda(), refresh=True)
    finally:
        db.record_if_changed = real
    assert r["ok"] == 0 and r["failed"] == 1, r
    assert conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 0, "partial writes kept"
    (o,) = obs(conn)
    assert o["ok"] == 0 and "disk I/O error" in o["error"]
    r = sweep(conn, cmda(), refresh=True)
    assert r["ok"] == 1 and r["changes"] == Counter(new=57), r
    assert snaps(conn)[0]["prev_ts"] is None, "a failed check must not count as the previous check"


def test_five_failures_in_a_row_end_the_sweep():
    conn, _ = new_db()
    subjects = ["AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"]
    pages = {(s, True): scrape.TimetableError("HTTP 503") for s in subjects}
    tt = FakeTT(pages)
    r = scrape.sweep(tt, conn, TERM, subjects, refresh_catalog=False)
    assert r["ok"] == 0 and r["failed"] == 5, r
    assert [c[0] for c in tt.calls] == subjects[:5]
    assert len(obs(conn)) == 5 and all(o["ok"] == 0 for o in obs(conn))


def test_catalog_request_failure_writes_nothing():
    conn, _ = new_db()
    r = sweep(conn, cmda(catalog=scrape.TimetableError("HTTP 502")), refresh=True)
    assert r["failed"] == 1 and conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 0


# ---- main()

def run_main(argv, tt, path, sleep=None):
    real = (scrape.Timetable, db.connect, scrape.time.sleep, sys.argv)
    scrape.Timetable = lambda delay=3.0, campus="0": tt
    db.connect = functools.partial(real[1], path)
    if sleep:
        scrape.time.sleep = sleep
    sys.argv = ["scrape.py"] + argv
    try:
        return scrape.main()
    finally:
        scrape.Timetable, db.connect, scrape.time.sleep, sys.argv = real


def test_main_once():
    _, path = new_db()
    assert run_main(["--once", "--subjects", "CMDA", "--term", TERM], FakeTT(cmda()), path) == 0
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 57
    # VT down at startup, unknown term, every subject failing: exit 1, never a traceback.
    assert run_main(["--once", "--subjects", "CMDA", "--term", TERM],
                    FakeTT(cmda(), form=scrape.TimetableError("HTTP 503")),
                    path) == 1
    assert run_main(["--once", "--term", "209901"], FakeTT(cmda()), path) == 1
    bad = FakeTT({("CMDA", True): scrape.TimetableError("HTTP 500")})
    assert run_main(["--once", "--subjects", "CMDA", "--term", TERM], bad, path) == 1


def test_main_keeps_going():
    _, path = new_db()
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 4:
            raise StopLoop

    form = [scrape.TimetableError("HTTP 503"), scrape.TimetableError("timeout"), FORM]
    tt = FakeTT({("CMDA", False): ALL, ("CMDA", True): [OPEN, OPEN, OPEN]}, form=form)
    real_sweep = scrape.sweep
    calls = []

    def flaky_sweep(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_sweep(*a, **k)

    scrape.sweep = flaky_sweep
    try:
        run_main(["--subjects", "CMDA", "--term", TERM, "--night-interval", "10"], tt, path, sleep=fake_sleep)
    except StopLoop:
        pass
    finally:
        scrape.sweep = real_sweep
    assert sleeps[:2] == [600, 600], sleeps          # retried the form twice
    assert len(calls) == 2 and sleeps[2] >= 60, (calls, sleeps)  # first sweep failed, loop went on
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 57


# ---- database

OLD_SCHEMA = """
CREATE TABLE sections (term TEXT NOT NULL, crn TEXT NOT NULL, course TEXT, title TEXT,
    schedule_type TEXT, modality TEXT, credits TEXT, capacity INTEGER, instructor TEXT,
    meetings TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY (term, crn));
CREATE TABLE snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT NOT NULL, crn TEXT NOT NULL,
    ts TEXT NOT NULL, is_open INTEGER NOT NULL, capacity INTEGER);
CREATE INDEX idx_snapshots_crn ON snapshots (term, crn, ts);
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT NOT NULL, started TEXT NOT NULL,
    finished TEXT, subjects_ok INTEGER DEFAULT 0, subjects_failed INTEGER DEFAULT 0,
    changes INTEGER DEFAULT 0);
"""


def test_upgrade_from_first_version_database():
    path = Path(tempfile.mkdtemp(prefix="hs-test-")) / "old.db"
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    t0 = "2026-12-17T20:00:00+00:00"
    for s in CATALOG:
        old.execute("INSERT INTO sections VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (TERM, s["crn"], s["course"], s["title"], s["schedule_type"], s["modality"],
                     s["credits"], s["capacity"], s["instructor"], s["meetings"], t0, t0))
        old.execute("INSERT INTO snapshots (term, crn, ts, is_open, capacity) VALUES (?,?,?,?,?)",
                    (TERM, s["crn"], t0, int(s["crn"] in OPEN_CRNS), s["capacity"]))
    old.commit()
    old.close()
    conn = db.connect(path)
    assert Counter(x["status"] for x in snaps(conn)) == Counter(full=47, open=10)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sections)")}
    assert {"last_catalog_seen", "removed_at"} <= cols
    r = sweep(conn, cmda(), refresh=True)
    assert r["changes"] == Counter(), r
    y = FULL_CRNS[0]
    r = sweep(conn, cmda(catalog=page(without(CATALOG, [y]))), refresh=True)
    assert r["changes"] == Counter(removed=1), r
    db.connect(path)  # connecting again is harmless


def test_backup_while_writing():
    conn, path = new_db()
    sweep(conn, cmda(), refresh=True)
    conn.execute("INSERT INTO runs (term, started) VALUES ('x', 'y')")  # left uncommitted
    real = db.DB_PATH
    db.DB_PATH = path
    try:
        target = db.backup(Path(tempfile.mkdtemp(prefix="hs-bak-")) / "nested")
    finally:
        db.DB_PATH = real
    copy = sqlite3.connect(target)
    assert copy.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 57
    assert copy.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert target.name.startswith("seatcast-") and target.suffix == ".db", target.name
    conn.rollback()


def test_query_plans_use_indexes():
    conn, _ = new_db()
    sweep(conn, cmda(), refresh=True)
    plan = lambda sql, args: " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args))
    p1 = plan("SELECT open_crns FROM observations WHERE term=? AND subject=? AND open_crns IS NOT NULL "
              "ORDER BY id DESC LIMIT 1", (TERM, "CMDA"))
    assert "idx_observations_lists" in p1, p1
    p2 = plan("SELECT ts FROM observations WHERE term=? AND subject=? AND ok=1 ORDER BY id DESC LIMIT 1",
              (TERM, "CMDA"))
    assert "idx_observations" in p2, p2


def test_command_line():
    conn, path = new_db()
    sweep(conn, cmda(), refresh=True)
    conn.close()
    env = dict(os.environ, SEATCAST_DB=str(path))  # the new name always wins
    run = lambda *a: subprocess.run([sys.executable, str(CODE / "db.py"), *a], env=env,
                                    capture_output=True, text=True, check=True).stdout
    out = run("stats")
    assert "57 listed" in out and "1 subject checks" in out, out
    out = run("history", OPEN_CRNS[0])
    assert "OPEN" in out, out
    out = run("backup", str(Path(tempfile.mkdtemp(prefix="hs-bak-"))))
    assert out.startswith("saved "), out


def _names(**set_vars):
    """DB_PATH and USER_AGENT as a fresh process sees them with only these variables set."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SEATCAST_", "HOKIESEATS_"))}
    code = f"import sys; sys.path.insert(0, {str(CODE)!r}); import scrape; print(scrape.db.DB_PATH); print(scrape.USER_AGENT)"
    return subprocess.run([sys.executable, "-c", code], env={**env, **set_vars},
                          capture_output=True, text=True, check=True).stdout.splitlines()


def test_seatcast_names_first_old_names_still_work():
    assert _names(SEATCAST_DB="/tmp/new.db", HOKIESEATS_DB="/tmp/old.db",
                  SEATCAST_USER_AGENT="new", HOKIESEATS_USER_AGENT="old") == ["/tmp/new.db", "new"]
    assert _names(HOKIESEATS_DB="/tmp/old.db", HOKIESEATS_USER_AGENT="old") == ["/tmp/old.db", "old"]
    path, agent = _names()
    assert Path(path).name == "seatcast.db" and agent.startswith("Seatcast/"), (path, agent)


def raises(expected, fn, *args, **kwargs):
    """Call fn and return the exception it raises, which must be an `expected`."""
    try:
        fn(*args, **kwargs)
    except expected as e:
        return e
    except BaseException as e:
        raise AssertionError(f"expected {expected.__name__}, got {type(e).__name__}: {e}") from e
    raise AssertionError(f"expected {expected.__name__}, nothing was raised")


def run_tests(namespace, argv):
    """Run the test_* callables in namespace, or only those named in argv[3:]."""
    db.now_iso = Clock()
    for name in ("SEATCAST_HEARTBEAT_URL", "SEATCAST_VAPID_PRIVATE_KEY", "SEATCAST_VAPID_SUBJECT",
                 "SEATCAST_SMTP_USER", "SEATCAST_SMTP_PASSWORD"):
        os.environ.pop(name, None)  # no test may reach Healthchecks.io, a push service or a mail server
    tests = [(n, f) for n, f in namespace.items() if n.startswith("test_") and callable(f)]
    wanted = argv[3:]
    unknown = [n for n in wanted if n not in dict(tests)]
    if unknown:
        print("unknown test(s):", ", ".join(unknown))
        return 1
    if wanted:
        tests = [(n, f) for n, f in tests if n in wanted]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except (Exception, SystemExit):  # argparse exits with SystemExit
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


def main():
    return run_tests(globals(), sys.argv)


if __name__ == "__main__":
    sys.exit(main())
