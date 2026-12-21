"""Offline tests for alerts.py: ops pings, the heartbeat, watches and web push alerts.
No network: no VT, no push service, no Healthchecks.io.

Usage
  python test_alerts.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import base64
import contextlib
import functools
import io
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

import py_vapid
import pywebpush
import requests
from cryptography.hazmat.primitives import serialization

import test_collection_fixes as base
from collections import Counter

from test_collection_fixes import TERM, FakeHTTP, FakeTT, Resp, cmda, db, new_db, obs, raises, run_main, scrape

import alerts  # noqa: E402  (the harness put CODE_DIR on sys.path)

HC = "https://hc.test/ping/secret-uuid"


@contextlib.contextmanager
def env(**values):
    """Set environment variables for the block, then put the old values back."""
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def output(argv):
    """Run alerts.main(argv) and return (exit code, printed text)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = alerts.main(argv)
    return code, buf.getvalue()


# --------------------------------------------------------------------------- ops pings

def test_notify_ops_posts_to_fail_url():
    http = FakeHTTP(Resp(200))
    with env(SEATCAST_HEARTBEAT_URL=HC):
        assert alerts.notify_ops("VT answered HTTP 429", http=http) is True
    assert http.calls == [("POST", HC + "/fail", "VT answered HTTP 429", 10)]


def test_notify_ops_without_url_logs_only():
    base.CAPTURE.records.clear()
    assert alerts.notify_ops("VT answered HTTP 429") is False
    assert "VT answered HTTP 429" in base.CAPTURE.text()


def test_ops_failures_return_false_and_hide_url():
    base.CAPTURE.records.clear()
    with env(SEATCAST_HEARTBEAT_URL=HC):
        for answer in (Resp(500), requests.ConnectionError("down")):
            assert alerts.notify_ops("x", http=FakeHTTP(answer)) is False
    assert "secret-uuid" not in base.CAPTURE.text()


def test_heartbeat_only_when_configured():
    http = FakeHTTP(Resp(200))
    alerts.ping_heartbeat(http=http)
    assert http.calls == []
    with env(SEATCAST_HEARTBEAT_URL=HC):
        alerts.ping_heartbeat(http=http)
    assert http.calls == [("GET", HC, None, 10)]


def test_test_ops_reports_missing_setting():
    code, text = output(["test-ops"])
    assert code == 1 and "SEATCAST_HEARTBEAT_URL: not set" in text


# --------------------------------------------------------------------------- watches

FULL = "13273"  # CMDA-2006, capacity 40, full in the saved pages
NOW = datetime(2027, 1, 19, 15, 0, tzinfo=timezone.utc)  # 10:00 a.m. Eastern, first day of classes


def loaded_db():
    """A temporary database after one sweep of the saved CMDA pages."""
    conn, path = new_db()
    base.sweep(conn, cmda(), refresh=True)
    return conn, path


def device(conn, n=1):
    """Save a made-up push subscription and return its id."""
    sid = db.upsert_subscription(conn, f"https://push.test/sub/{n}", f"key{n}", f"auth{n}", db.to_iso(NOW))
    conn.commit()
    return sid


def test_add_watch_and_list():
    conn, _ = loaded_db()
    phone = device(conn)
    wid = alerts.add_watch(conn, TERM, FULL, phone, now=NOW)
    assert alerts.add_watch(conn, TERM, FULL, phone, now=NOW) == wid
    (w,) = db.watches(conn, active_at=db.to_iso(NOW))
    assert (w["crn"], w["subscription_id"]) == (FULL, phone)
    assert w["expires_at"] == "2027-01-26T04:59:59+00:00"  # 11:59:59 p.m. EST on Jan 25


def test_subscriptions_update_and_go():
    conn, _ = loaded_db()
    phone = device(conn)
    assert db.upsert_subscription(conn, "https://push.test/sub/1", "newkey", "newauth", db.to_iso(NOW)) == phone
    assert db.subscription(conn, phone)["p256dh"] == "newkey"
    alerts.add_watch(conn, TERM, FULL, phone, now=NOW)
    assert db.mark_subscription_gone(conn, phone, db.to_iso(NOW)) == 1
    assert db.watches(conn, active_at=db.to_iso(NOW)) == []
    db.upsert_subscription(conn, "https://push.test/sub/1", "k", "a", db.to_iso(NOW))
    assert db.subscription(conn, phone)["gone_at"] is None


def test_watch_refusals():
    conn, _ = loaded_db()
    phone, gone = device(conn, 1), device(conn, 2)
    db.mark_subscription_gone(conn, gone, db.to_iso(NOW))
    base.sweep(conn, cmda(catalog=base.page(base.without(base.CATALOG, ["13280"]))), refresh=True)  # 13280 removed
    late = datetime(2027, 1, 26, 5, 0, tzinfo=timezone.utc)
    cases = [(TERM, FULL, 999, NOW, "doesn't have alerts turned on"),
             (TERM, FULL, gone, NOW, "doesn't have alerts turned on"),
             ("202709", FULL, phone, NOW, "No last day to add"),
             (TERM, FULL, phone, late, "was Jan 25, 2027"),
             (TERM, "99999", phone, NOW, "isn't in the term 202701 data"),
             (TERM, "13280", phone, NOW, "no longer listed"),
             (TERM, "13288", phone, NOW, "capacity 0")]  # CMDA 4314, cross-listed with ECON 4314
    for term, crn, sub, now, words in cases:
        assert words in str(raises(alerts.WatchError, alerts.add_watch, conn, term, crn, sub, now=now)), words
    assert db.watches(conn, active_at=db.to_iso(NOW)) == []


def test_stop_and_expiry():
    conn, _ = loaded_db()
    phone = device(conn)
    wid = alerts.add_watch(conn, TERM, FULL, phone, now=NOW)
    assert db.end_watch(conn, wid, db.to_iso(NOW)) is True
    assert db.end_watch(conn, wid, db.to_iso(NOW)) is False
    assert db.watches(conn, active_at=db.to_iso(NOW)) == []
    assert alerts.add_watch(conn, TERM, FULL, phone, now=NOW) != wid
    assert db.watches(conn, active_at="2027-01-26T05:00:00+00:00") == []


def test_watch_command_line():
    conn, path = loaded_db()
    phone = device(conn)
    conn.close()
    real = (alerts.LAST_DAY_TO_ADD, db.connect)
    alerts.LAST_DAY_TO_ADD = {TERM: date(2099, 1, 1)}  # valid whenever the test runs
    db.connect = functools.partial(real[1], path)
    try:
        code, text = output(["watch", "add", FULL, "--term", TERM, "--device", str(phone)])
        assert code == 0 and "CRN 13273" in text and "CMDA-2006" in text
        code, text = output(["watch", "list"])
        assert code == 0 and "13273" in text and "push.test" not in text
        code, text = output(["watch", "add", "13288", "--term", TERM, "--device", str(phone)])
        assert code == 1 and "capacity 0" in text
        assert output(["watch", "stop", "1"])[0] == 0
        assert "No active watches." in output(["watch", "list"])[1]
        assert output(["watch", "stop", "1"])[0] == 1
    finally:
        alerts.LAST_DAY_TO_ADD, db.connect = real


def test_stats_shows_devices_watches_and_alerts():
    conn, path = loaded_db()
    db.insert_watch(conn, TERM, FULL, device(conn), db.to_iso(NOW), "2099-01-01T04:59:59+00:00")
    conn.commit()
    env_vars = dict(os.environ, SEATCAST_DB=str(path))
    out = subprocess.run([sys.executable, str(base.CODE / "db.py"), "stats"], env=env_vars,
                         capture_output=True, text=True, check=True).stdout
    assert "devices  : 1 with alerts on" in out and "watches  : 1 active" in out and "alerts   : 0 sent" in out


# --------------------------------------------------------------------------- web push alerts

SAVED_OPEN = (base.FIX / "crn_13270_open_only_202701.html").read_text()  # CRN 13270: open, one row
SAVED_FULL = (base.FIX / "crn_13273_open_only_202701.html").read_text()  # CRN 13273: NO SECTIONS FOUND
FULL_ROW = [s for s in base.CATALOG if s["crn"] == FULL]
CONFIRM_OPEN = base.page(FULL_ROW)
SUB = {"endpoint": "https://push.test/sub/secret", "p256dh": "key", "auth": "auth"}


def PushError(status):
    return pywebpush.WebPushException(f"HTTP {status}", response=base.Resp(status))


def watched_db(devices=1):
    conn, _ = loaded_db()
    for n in range(1, devices + 1):
        alerts.add_watch(conn, TERM, FULL, device(conn, n), now=NOW)
    return conn


def opening(conn, confirm, result="sent", now=NOW, on_opened=None):
    """One sweep in which FULL opens, with `confirm` as its one-CRN re-check page."""
    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = confirm
    tt = FakeTT(pages)
    sent = []

    def send(watch, payload):
        sent.append((watch["endpoint"], payload))
        return result

    alerter = alerts.Alerter(tt, conn, now=lambda: now, send=send)
    r = scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False,
                     on_opened=on_opened or alerter.handle_opened)
    return r, tt, sent, alerter


def outcomes(conn):
    return [x[0] for x in conn.execute("SELECT outcome FROM alerts_sent ORDER BY id")]


def test_search_crn_reads_saved_pages():
    tt = FakeTT({("CMDA", True, "13270"): SAVED_OPEN, ("CMDA", True, FULL): SAVED_FULL})
    assert tt.search_crn(TERM, "CMDA", "13270") is True
    assert tt.search_crn(TERM, "CMDA", FULL) is False
    assert tt.calls == [("CMDA", True, "13270"), ("CMDA", True, FULL)]


def test_alert_copy():
    section = {"crn": FULL, "course": "CMDA-2006", "title": "Integrated Quantitative Sci"}
    p = alerts.format_alert(section, "2027-01-19T15:42:00+00:00", "2027-01-19T15:32:00+00:00")
    assert p["title"] == "Seat open: CMDA 2006"
    assert p["body"].startswith("CRN 13273 opened between 10:32 AM and 10:42 AM ET")
    assert "about every 10 minutes" in p["body"] and "may already be taken" in p["body"]
    assert "Register yourself in HokieSPA" in p["body"]
    assert (p["url"], p["tag"]) == ("https://hokiespa.vt.edu/", "seat-13273")
    assert "seen open at 10:42 AM ET" in alerts.format_alert(section, "2027-01-19T15:42:00+00:00", None)["body"]


def test_send_push_outcomes():
    calls = []

    def fake_webpush(**kwargs):
        calls.append(kwargs)
        if answers:
            raise answers.pop(0)

    base.CAPTURE.records.clear()
    answers = []
    with env(SEATCAST_VAPID_PRIVATE_KEY="priv", SEATCAST_VAPID_SUBJECT="mailto:ops@seatcast.test"):
        assert alerts.send_push(SUB, {"title": "Seat open: CMDA 2006"}, webpush=fake_webpush) == "sent"
        for status, outcome in ((410, "gone"), (404, "gone"), (429, "failed"), (500, "failed")):
            answers = [PushError(status)]
            assert alerts.send_push(SUB, {}, webpush=fake_webpush) == outcome
        answers = [requests.ConnectionError("down")]
        assert alerts.send_push(SUB, {}, webpush=fake_webpush) == "failed"
    k = calls[0]
    assert k["subscription_info"] == {"endpoint": SUB["endpoint"], "keys": {"p256dh": "key", "auth": "auth"}}
    assert json.loads(k["data"]) == {"title": "Seat open: CMDA 2006"}
    assert (k["vapid_private_key"], k["vapid_claims"]) == ("priv", {"sub": "mailto:ops@seatcast.test"})
    assert (k["ttl"], k["headers"]["Urgency"]) == (1800, "high")
    assert "secret" not in base.CAPTURE.text()


def test_opening_alerts_watchers_once():
    conn = watched_db(devices=2)
    r, tt, sent, _ = opening(conn, CONFIRM_OPEN)
    assert r["changes"] == Counter(opened=1) and ("CMDA", True, FULL) in tt.calls
    assert [e for e, _ in sent] == ["https://push.test/sub/1", "https://push.test/sub/2"]
    assert sent[0][1]["title"] == "Seat open: CMDA 2006"
    assert outcomes(conn) == ["sent", "sent"]
    opened_ts = db.last_status(conn, TERM, FULL)["ts"]
    assert {x[0] for x in conn.execute("SELECT opened_ts FROM alerts_sent")} == {opened_ts}


def test_alert_not_sent_when_recheck_says_full():
    conn = watched_db()
    _, _, sent, _ = opening(conn, SAVED_FULL)
    assert sent == [] and outcomes(conn) == ["not_open"]
    conn = watched_db()
    _, _, sent, _ = opening(conn, scrape.TimetableError("HTTP 500"))
    assert sent == [] and outcomes(conn) == ["check_failed"]


def test_unwatched_opening_makes_no_extra_request():
    conn, _ = loaded_db()
    r, tt, sent, _ = opening(conn, CONFIRM_OPEN)
    assert r["changes"] == Counter(opened=1) and sent == []
    assert all(len(call) == 2 for call in tt.calls)


def test_same_opening_never_alerts_twice():
    conn = watched_db()
    _, _, sent, alerter = opening(conn, CONFIRM_OPEN)
    alerter.handle_opened(TERM, "CMDA", [FULL])  # the same opening handed over again
    assert len(sent) == 1 and outcomes(conn) == ["sent"]


def test_cooldown_suppresses_repeat_alerts():
    conn = watched_db()
    opening(conn, CONFIRM_OPEN, now=NOW)
    base.sweep(conn, cmda(), refresh=False)  # it fills again
    _, _, sent, _ = opening(conn, CONFIRM_OPEN, now=NOW + timedelta(minutes=20))
    assert sent == []
    base.sweep(conn, cmda(), refresh=False)
    _, _, sent, _ = opening(conn, CONFIRM_OPEN, now=NOW + timedelta(minutes=31))
    assert len(sent) == 1 and outcomes(conn) == ["sent", "sent"]


def test_gone_subscription_ends_its_watches():
    conn = watched_db()
    _, _, sent, _ = opening(conn, CONFIRM_OPEN, result="gone")
    assert len(sent) == 1 and outcomes(conn) == ["gone"]
    assert db.subscription(conn, 1)["gone_at"] is not None
    assert db.watches(conn, active_at=db.to_iso(NOW)) == []


def test_send_failure_is_logged_not_raised():
    conn = watched_db()
    r, _, sent, _ = opening(conn, CONFIRM_OPEN, result="failed")
    assert r["ok"] == 1 and len(sent) == 1 and outcomes(conn) == ["send_failed"]


def test_block_during_recheck_ends_sweep():
    conn = watched_db()
    r, _, sent, _ = opening(conn, scrape.TimetableBlocked(403, None))
    assert r["blocked"].status == 403 and sent == [] and outcomes(conn) == []
    assert r["failed"] == 0 and obs(conn)[-1]["ok"] == 1  # the subject's own check was saved


def test_alerting_error_does_not_fail_subject():
    conn = watched_db()
    base.CAPTURE.records.clear()

    def broken(term, subject, crns):
        raise RuntimeError("boom")

    r, _, _, _ = opening(conn, CONFIRM_OPEN, on_opened=broken)
    assert (r["ok"], r["failed"]) == (1, 0) and "alerting failed" in base.CAPTURE.text()


def test_only_openings_trigger_alerts():
    conn, _ = new_db()
    seen = []
    y, z = base.FULL_CRNS[0], base.OPEN_CRNS[0]
    for pages in (cmda(),  # 57 new
                  cmda(base.page(base.without(base.CATALOG, [y, z])),
                       base.page(base.without(base.OPEN_ROWS, [z]))),  # 2 removed
                  cmda()):  # 2 relisted
        scrape.sweep(FakeTT(pages), conn, TERM, ["CMDA"], refresh_catalog=True,
                     on_opened=lambda term, subject, crns: seen.append(crns))
    assert seen == []


def test_main_sends_alerts_when_keys_set():
    conn, path = loaded_db()
    real = (alerts.LAST_DAY_TO_ADD, alerts.send_push)
    sent = []
    alerts.LAST_DAY_TO_ADD = {TERM: date(2099, 1, 1)}  # valid whenever the test runs
    alerts.send_push = lambda watch, payload: sent.append(watch["endpoint"]) or "sent"
    try:
        alerts.add_watch(conn, TERM, FULL, device(conn), now=NOW)
        conn.close()
        pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
        pages[("CMDA", True, FULL)] = CONFIRM_OPEN
        with env(SEATCAST_VAPID_PRIVATE_KEY="priv", SEATCAST_VAPID_SUBJECT="mailto:ops@seatcast.test"):
            assert run_main(["--once", "--term", TERM, "--subjects", "CMDA"], FakeTT(pages), path) == 0
    finally:
        alerts.LAST_DAY_TO_ADD, alerts.send_push = real
    assert sent == ["https://push.test/sub/1"]


def test_vapid_keys_round_trip():
    code, text = output(["vapid-keys"])
    assert code == 0
    private = text.split("SEATCAST_VAPID_PRIVATE_KEY=")[1].split()[0]
    public = text.split("Public key for the website: ")[1].split()[0]
    key = py_vapid.Vapid.from_string(private)
    raw = key.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    assert base64.urlsafe_b64encode(raw).rstrip(b"=").decode() == public and len(raw) == 65


def second_sweep(conn, confirm, result="sent", now=NOW + timedelta(minutes=10)):
    """The next sweep: FULL is still open (no change), with `confirm` as its re-check page."""
    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = confirm
    tt = FakeTT(pages)
    sent = []
    alerter = alerts.Alerter(tt, conn, now=lambda: now,
                             send=lambda watch, payload: sent.append(watch["endpoint"]) or result)
    r = scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False, on_opened=alerter.handle_opened)
    return r, tt, sent


def test_failed_recheck_or_send_is_retried_while_open():
    for first in ({"confirm": scrape.TimetableError("HTTP 500")}, {"confirm": CONFIRM_OPEN, "result": "failed"}):
        conn = watched_db()
        opening(conn, **first)
        r, _, sent = second_sweep(conn, CONFIRM_OPEN)
        assert r["changes"] == Counter() and sent == ["https://push.test/sub/1"], first
        assert outcomes(conn) == ["sent"]


def test_not_open_is_not_retried():
    conn = watched_db()
    opening(conn, SAVED_FULL)
    _, tt, sent = second_sweep(conn, CONFIRM_OPEN)
    assert sent == [] and all(len(call) == 2 for call in tt.calls) and outcomes(conn) == ["not_open"]


def test_retries_stop_after_three_attempts():
    conn = watched_db()
    opening(conn, scrape.TimetableError("HTTP 500"))  # attempt 1
    for _ in range(2):  # attempts 2 and 3
        second_sweep(conn, scrape.TimetableError("HTTP 500"))
    _, tt, sent = second_sweep(conn, CONFIRM_OPEN)
    assert sent == [] and all(len(call) == 2 for call in tt.calls)  # no fourth re-check
    assert outcomes(conn) == ["check_failed"]


def test_sent_alerts_survive_a_later_error():
    conn = watched_db(devices=2)
    calls = []

    def send(watch, payload):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("database is locked")
        return "sent"

    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = CONFIRM_OPEN
    tt = FakeTT(pages)
    alerter = alerts.Alerter(tt, conn, now=lambda: NOW, send=send)
    scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False, on_opened=alerter.handle_opened)
    assert outcomes(conn) == ["sent"]  # the first device's alert is still on record


def test_alerts_stay_off_without_pywebpush():
    _, path = new_db()
    base.CAPTURE.records.clear()
    real = sys.modules.get("pywebpush")
    sys.modules["pywebpush"] = None  # makes "import pywebpush" fail
    ops = []
    real_ops = alerts.notify_ops
    alerts.notify_ops = lambda text, **kw: ops.append(text) or False
    try:
        with env(SEATCAST_VAPID_PRIVATE_KEY="priv", SEATCAST_VAPID_SUBJECT="mailto:ops@seatcast.test"):
            assert run_main(["--once", "--term", TERM, "--subjects", "CMDA"], FakeTT(cmda()), path) == 0
    finally:
        sys.modules["pywebpush"] = real
        alerts.notify_ops = real_ops
    assert "alerts are off" in base.CAPTURE.text() and "pywebpush" in base.CAPTURE.text()
    assert len(ops) == 1 and "pywebpush" in ops[0]


def test_test_push_sends_sample_payload():
    conn, path = loaded_db()
    phone = device(conn)
    conn.close()
    real = db.connect
    db.connect = functools.partial(real, path)
    sent = []
    try:
        code, text = output_with(["test-push", "--device", str(phone)],
                                 send=lambda sub, p: sent.append((sub["id"], p)) or "sent")
        assert code == 0 and text.strip() == "sent"
        assert sent[0][0] == phone and set(sent[0][1]) == {"title", "body", "url", "tag"}
        assert sent[0][1]["tag"] == "test" and sent[0][1]["url"] == alerts.HOKIESPA_URL
        code, text = output_with(["test-push", "--device", str(phone)], send=lambda sub, p: "gone")
        assert code == 1 and text.strip() == "gone"
        code, text = output_with(["test-push", "--device", "999"], send=lambda sub, p: "sent")
        assert code == 1 and "No device 999" in text
    finally:
        db.connect = real


def output_with(argv, send):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = alerts.main(argv, send=send)
    return code, buf.getvalue()


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
