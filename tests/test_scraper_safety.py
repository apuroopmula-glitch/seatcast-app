"""Offline tests for the scraper's safety limits: one copy, an explicit term, stopping when VT
says stop, the delay, the empty-list recheck and slower nights. No network.

Usage
  python test_scraper_safety.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import test_collection_fixes as base
from test_collection_fixes import ALL, NONE, OPEN, TERM, FakeTT, cmda, db, new_db, obs, raises, run_main, scrape

ONCE = ["--once", "--term", TERM, "--subjects", "CMDA"]


def test_parse_subjects_cleans_and_checks():
    available = ["CMDA", "CS", "MATH"]
    assert scrape.parse_subjects("CMDA, cs ,", available) == ["CMDA", "CS"]
    assert scrape.parse_subjects(None, available) == available
    assert "XYZ" in str(raises(ValueError, scrape.parse_subjects, "CMDA,XYZ", available))


def test_term_is_required():
    _, path = new_db()
    assert raises(SystemExit, run_main, ["--once", "--subjects", "CMDA"], FakeTT(cmda()), path).code == 2


def test_unknown_subject_exits_2():
    _, path = new_db()
    tt = FakeTT(cmda())
    assert run_main(["--once", "--term", TERM, "--subjects", "CMDA,XYZ"], tt, path) == 2
    assert tt.calls == []  # no search was sent


def test_second_copy_exits():
    conn, path = new_db()
    held = scrape.acquire_lock(conn)
    try:
        # SQLite reports the resolved path (/private/var/... on macOS), so match the file name only
        assert "test.db.lock" in str(raises(scrape.AlreadyRunning, scrape.acquire_lock, db.connect(path)))
        assert run_main(ONCE, FakeTT(cmda()), path) == 2
    finally:
        held.close()
    assert run_main(ONCE, FakeTT(cmda()), path) == 0  # the lock goes when main() returns


class FakeClock:
    """Stands in for time.monotonic and time.sleep."""

    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def run_with_ops(argv, tt, path, sleep=None):
    """run_main with alerts.notify_ops recorded. Returns (exit code, texts sent)."""
    sent = []
    real = scrape.alerts.notify_ops
    scrape.alerts.notify_ops = lambda text, **kw: sent.append(text) or False
    try:
        return run_main(argv, tt, path, sleep=sleep), sent
    finally:
        scrape.alerts.notify_ops = real


def test_retry_after_and_block_wait():
    now = datetime(2027, 1, 19, 12, 0, tzinfo=timezone.utc)
    assert scrape.parse_retry_after("120", now) == 120.0
    assert scrape.parse_retry_after("Tue, 19 Jan 2027 13:00:00 GMT", now) == 3600.0
    assert scrape.parse_retry_after(None, now) is None and scrape.parse_retry_after("soon", now) is None
    assert scrape.parse_retry_after("inf", now) is None and scrape.parse_retry_after("nan", now) is None
    assert scrape.block_wait(scrape.TimetableBlocked(429, 120.0)) == 3600
    assert scrape.block_wait(scrape.TimetableBlocked(429, 7200.0)) == 7200


def test_403_and_429_stop_without_retries():
    for status in (403, 429):
        tt = scrape.Timetable(delay=0)
        tt.http = base.FakeHTTP(base.Resp(status, headers={"Retry-After": "120"}))
        e = raises(scrape.TimetableBlocked, tt.search, TERM, "CMDA", open_only=True)
        assert (e.status, e.retry_after) == (status, 120.0) and len(tt.http.calls) == 1


def test_5xx_is_still_retried():
    clock = FakeClock()
    tt = scrape.Timetable(delay=0)
    tt.http = base.FakeHTTP(base.Resp(503), base.Resp(text=OPEN))
    real = scrape.time.sleep
    scrape.time.sleep = clock.sleep
    try:
        assert len(tt.search(TERM, "CMDA", open_only=True)) == 10
    finally:
        scrape.time.sleep = real
    assert len(tt.http.calls) == 2 and clock.slept == [5.0]


def test_delay_counts_from_end_of_response():
    clock = FakeClock()
    tt = scrape.Timetable(delay=3.0)
    tt.http = base.FakeHTTP(base.Resp(text=OPEN), base.Resp(text=OPEN), clock=clock, duration=2.0)
    real = (scrape.time.monotonic, scrape.time.sleep)
    scrape.time.monotonic, scrape.time.sleep = clock.monotonic, clock.sleep
    try:
        tt.search(TERM, "CMDA", open_only=True)
        tt.search(TERM, "CMDA", open_only=True)
    finally:
        scrape.time.monotonic, scrape.time.sleep = real
    assert clock.slept == [3.0]  # 3 s after the 2-second response ended, not 1 s


def test_blocked_sweep_ends_at_once():
    conn, _ = new_db()
    tt = FakeTT({("AAA", True): scrape.TimetableBlocked(429, 30.0), ("BBB", True): OPEN})
    r = scrape.sweep(tt, conn, TERM, ["AAA", "BBB"], refresh_catalog=False)
    assert r["blocked"].status == 429 and (r["ok"], r["failed"]) == (0, 1)
    assert [c[0] for c in tt.calls] == ["AAA"]
    (o,) = obs(conn)
    assert o["ok"] == 0 and "TimetableBlocked" in o["error"]
    assert conn.execute("SELECT finished FROM runs").fetchone()[0] is not None


def test_main_pauses_then_stops_on_second_block():
    _, path = new_db()
    slept = []
    pages = {("CMDA", False): ALL,
             ("CMDA", True): [scrape.TimetableBlocked(429, 7200.0), scrape.TimetableBlocked(403, None)]}
    code, ops = run_with_ops(["--term", TERM, "--subjects", "CMDA"], FakeTT(pages), path, sleep=slept.append)
    assert code == 3 and slept == [7200.0] and len(ops) == 2
    assert "paused" in ops[0] and "429" in ops[0]
    assert "stopped" in ops[1] and "403" in ops[1]


def test_blocked_exits_3():
    _, path = new_db()
    blocked = {("CMDA", False): ALL, ("CMDA", True): scrape.TimetableBlocked(403, None)}
    assert run_with_ops(ONCE, FakeTT(blocked), path)[0] == 3
    slept = []
    code, ops = run_with_ops(["--term", TERM, "--subjects", "CMDA"],
                             FakeTT(cmda(), form=scrape.TimetableBlocked(403, None)), path, sleep=slept.append)
    assert code == 3 and slept == [] and len(ops) == 1


def test_empty_open_list_is_rechecked_once():
    conn, _ = new_db()
    base.sweep(conn, cmda(), refresh=True)
    base.CAPTURE.records.clear()
    tt = FakeTT(cmda(open_=[NONE, OPEN]))
    r = scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False)
    assert r["changes"] == Counter() and tt.calls == [("CMDA", True), ("CMDA", True)]
    assert "open list came back empty" in base.CAPTURE.text()


def test_empty_twice_is_believed():
    conn, _ = new_db()
    base.sweep(conn, cmda(), refresh=True)
    r = scrape.sweep(FakeTT(cmda(open_=[NONE, NONE])), conn, TERM, ["CMDA"], refresh_catalog=False)
    assert r["changes"] == Counter(filled=10)


def test_no_recheck_when_nothing_was_open():
    conn, _ = new_db()
    base.sweep(conn, cmda(open_=NONE), refresh=True)
    tt = FakeTT(cmda(open_=NONE))
    scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False)
    assert tt.calls == [("CMDA", True)]


def test_sweep_interval_slows_at_night():
    utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
    m = lambda n: timedelta(minutes=n)
    assert scrape.sweep_interval(utc(2027, 1, 20, 5, 59), 10, 60) == m(10)   # 12:59 a.m. EST
    assert scrape.sweep_interval(utc(2027, 1, 20, 6, 0), 10, 60) == m(60)    # 1:00 a.m. EST
    assert scrape.sweep_interval(utc(2027, 1, 20, 10, 59), 10, 60) == m(60)  # 5:59 a.m. EST
    assert scrape.sweep_interval(utc(2027, 1, 20, 11, 0), 10, 60) == m(10)   # 6:00 a.m. EST
    assert scrape.sweep_interval(utc(2027, 4, 23, 5, 30), 10, 60) == m(60)   # 1:30 a.m. EDT
    assert scrape.sweep_interval(utc(2027, 4, 23, 11, 0), 10, 60) == m(10)   # 7:00 a.m. EDT, Fall add/drop opens
    assert scrape.sweep_interval(utc(2027, 1, 20, 7, 0), 10, 3) == m(10)     # night is never faster than day


def test_heartbeat_only_while_sweeps_succeed():
    _, path = new_db()
    pings, slept = [], []

    def fake_sleep(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            raise base.StopLoop

    pages = {("CMDA", False): ALL, ("CMDA", True): [OPEN, scrape.TimetableError("HTTP 500")]}
    real = scrape.alerts.ping_heartbeat
    scrape.alerts.ping_heartbeat = lambda: pings.append(1)
    try:
        run_main(["--term", TERM, "--subjects", "CMDA", "--night-interval", "10"], FakeTT(pages), path,
                 sleep=fake_sleep)
    except base.StopLoop:
        pass
    finally:
        scrape.alerts.ping_heartbeat = real
    assert len(pings) == 2 and 0 < slept[0] <= 600  # after the good sweep and its nap; none after the failed one


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
