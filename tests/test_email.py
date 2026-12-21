"""Offline tests for email seat alerts: storage, messages, sending and the website's sign-up.
No network: a fake SMTP server object and temporary databases only.

Usage
  python test_email.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import functools
import smtplib
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import test_collection_fixes as base
from test_collection_fixes import TERM, FakeTT, cmda, db, new_db, run_main, scrape
from test_alerts import CONFIRM_OPEN, FULL, FULL_ROW, NOW, device, env, loaded_db, outcomes

import alerts
import emails

T = db.to_iso(NOW)
AMY, BEN = "amy@vt.edu", "ben@vt.edu"
SMTP = dict(SEATCAST_SMTP_USER="seatcast@mail.test", SEATCAST_SMTP_PASSWORD="app-secret",
            SEATCAST_SITE_URL="https://seatcast.test")


# --------------------------------------------------------------------------- storage

def contact(conn, email=AMY, crn=FULL):
    sid = db.email_subscription(conn, email, T)
    if crn:
        alerts.add_watch(conn, TERM, crn, sid, now=NOW)
    conn.commit()
    return sid


def dump(path):
    return Path(path).read_bytes()


def test_one_contact_per_address():
    conn, _ = loaded_db()
    sid = contact(conn)
    assert db.email_subscription(conn, AMY, T) == sid
    row = db.subscription(conn, sid)
    assert db.is_email(row) and db.email_address(row) == AMY and len(row["stop_token"]) >= 20
    assert db.subscription_by_stop_token(conn, row["stop_token"])["id"] == sid
    phone = db.subscription(conn, device(conn))
    assert not db.is_email(phone) and db.email_address(phone) is None


def test_several_browsers_hold_keys_to_one_contact():
    conn, _ = loaded_db()
    sid = contact(conn)
    for k in ("h1", "h2"):
        db.add_email_key(conn, sid, k, T)
        assert db.subscription_by_email_key(conn, k)["id"] == sid
    assert db.subscription_by_email_key(conn, "h3") is None


def test_forgetting_removes_the_address_everywhere():
    conn, _ = loaded_db()
    sid = contact(conn)
    token = db.subscription(conn, sid)["stop_token"]
    db.add_email_key(conn, sid, "h1", T)
    db.forget_email(conn, sid, T)
    assert AMY not in "\n".join(conn.iterdump()) and token not in "\n".join(conn.iterdump())
    assert db.watches(conn, active_at=T) == []
    assert db.subscription_by_email_key(conn, "h1") is None
    assert db.subscription_by_stop_token(conn, token) is None
    assert db.email_subscription(conn, AMY, T) != sid  # signing up again starts afresh


def test_forgetting_leaves_push_devices_alone():
    conn, _ = loaded_db()
    phone = device(conn)
    alerts.add_watch(conn, TERM, FULL, phone, now=NOW)
    db.forget_email(conn, phone, T)  # not an email contact: nothing happens
    assert db.subscription(conn, phone)["gone_at"] is None and len(db.watches(conn, T)) == 1


def test_purge_after_the_last_day_to_add():
    conn, _ = loaded_db()
    contact(conn, AMY)
    contact(conn, BEN, crn=None)
    phone = device(conn)
    alerts.add_watch(conn, TERM, FULL, phone, now=NOW)
    conn.commit()
    assert alerts.purge_emails(conn, now=NOW) == 0
    assert alerts.purge_emails(conn, now=datetime(2027, 1, 26, 4, 0, tzinfo=timezone.utc)) == 0  # still Jan 25 Eastern
    assert alerts.purge_emails(conn, now=datetime(2027, 1, 26, 6, 0, tzinfo=timezone.utc)) == 1
    text = "\n".join(conn.iterdump())
    assert AMY not in text and BEN in text
    assert alerts.purge_emails(conn, now=NOW + timedelta(days=31)) == 1  # never watched anything
    assert BEN not in "\n".join(conn.iterdump()) and db.subscription(conn, phone)["gone_at"] is None


def test_stopping_a_watch_early_keeps_the_address_until_the_deadline():
    conn, _ = loaded_db()
    sid = contact(conn)
    db.end_watch(conn, db.watches(conn, T)[0]["id"], T)
    conn.commit()
    assert alerts.purge_emails(conn, now=NOW + timedelta(days=1)) == 0
    assert db.subscription(conn, sid)["gone_at"] is None


def test_codes_work_once_and_run_out():
    conn, _ = new_db()
    later = db.to_iso(NOW + timedelta(minutes=10))
    db.add_email_code(conn, "addr", "good", T, later)
    assert not db.try_email_code(conn, "other", "good", T)
    assert not db.try_email_code(conn, "addr", "bad", T)
    assert db.try_email_code(conn, "addr", "good", T)
    assert not db.try_email_code(conn, "addr", "good", T)  # used
    db.add_email_code(conn, "addr", "good", T, later)
    assert not db.try_email_code(conn, "addr", "good", later)  # expired
    db.add_email_code(conn, "addr", "good", T, later)
    for _ in range(5):
        assert not db.try_email_code(conn, "addr", "bad", T)
    assert not db.try_email_code(conn, "addr", "good", T)  # five wrong tries used it up


def test_only_the_newest_code_counts():
    conn, _ = new_db()
    later = db.to_iso(NOW + timedelta(minutes=10))
    db.add_email_code(conn, "addr", "first", T, later)
    db.add_email_code(conn, "addr", "second", T, later)
    assert not db.try_email_code(conn, "addr", "first", T)
    assert db.try_email_code(conn, "addr", "second", T)


def test_codes_are_counted_and_dropped():
    conn, _ = new_db()
    old = db.to_iso(NOW - timedelta(days=2))
    db.add_email_code(conn, "a", "x", old, old)
    first = db.add_email_code(conn, "a", "x", T, T)
    db.add_email_code(conn, "b", "x", T, T)
    since = db.to_iso(NOW - timedelta(hours=1))
    assert (db.count_email_codes(conn, since), db.count_email_codes(conn, since, "a")) == (2, 1)
    db.void_email_code(conn, first)  # couldn't be sent: useless, but it still counts
    assert db.count_email_codes(conn, since, "a") == 1 and not db.try_email_code(conn, "a", "x", since)
    alerts.purge_emails(conn, now=NOW)
    assert conn.execute("SELECT COUNT(*) FROM email_codes").fetchone()[0] == 2  # the two-day-old one is gone


def test_backups_leave_addresses_out():
    conn, path = loaded_db()
    sid = contact(conn)
    token = db.subscription(conn, sid)["stop_token"]
    phone = device(conn)
    db.add_email_key(conn, sid, "keyhash-1", T)
    db.add_email_code(conn, "addrhash-1", "x", T, T)
    conn.commit()
    real, db.DB_PATH = db.DB_PATH, path
    try:
        copy = db.backup(tempfile.mkdtemp())
    finally:
        db.DB_PATH = real
    raw = dump(copy)
    for secret in (AMY, token, "keyhash-1", "addrhash-1"):
        assert secret.encode() not in raw, secret
    c = db.connect(copy)
    assert db.subscription(c, phone)["gone_at"] is None and db.subscription(c, sid)["gone_at"] is not None
    assert c.execute("SELECT COUNT(*) FROM sections").fetchone()[0] == 57
    assert db.email_address(db.subscription(conn, sid)) == AMY  # the live file still has it


def test_backup_of_a_database_from_before_email():
    path = Path(tempfile.mkdtemp()) / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE push_subscriptions (id INTEGER PRIMARY KEY, endpoint TEXT, gone_at TEXT)")
    old.execute("INSERT INTO push_subscriptions VALUES (1, 'https://push.test/1', NULL)")
    old.commit()
    real, db.DB_PATH = db.DB_PATH, path
    try:
        copy = db.backup(tempfile.mkdtemp())
    finally:
        db.DB_PATH = real
    assert sqlite3.connect(copy).execute("SELECT endpoint FROM push_subscriptions").fetchone()[0] == "https://push.test/1"


# --------------------------------------------------------------------------- messages and sending

class FakeSMTP:
    """Stands in for smtplib.SMTP. `fail` maps a step (connect, login, send) to errors to raise, in turn."""
    log = []
    fail = {}

    def __init__(self, host, port, timeout):
        self.step("connect", (host, port, timeout))

    def step(self, name, detail=None):
        FakeSMTP.log.append((name, detail))
        errors = FakeSMTP.fail.get(name)
        if errors:
            e = errors.pop(0)
            if e:
                raise e

    def starttls(self, context):
        assert context.check_hostname
        self.step("starttls")

    def login(self, user, password):
        self.step("login", (user, password))

    def send_message(self, msg):
        self.step("send", msg)

    def quit(self):
        self.step("quit")

    def close(self):
        self.step("close")


def smtp(**fail):
    FakeSMTP.log, FakeSMTP.fail = [], fail
    return functools.partial(emails.Mailer, smtp=FakeSMTP)


def steps():
    return [name for name, _ in FakeSMTP.log]


def sent_to():
    return [m["To"] for name, m in FakeSMTP.log if name == "send"]


PAYLOAD = {"title": "Seat open: CMDA 2006", "body": "CRN 13273 opened between 10:42 AM and 10:52 AM ET. It may "
           "already be taken. Register yourself in HokieSPA.", "url": alerts.HOKIESPA_URL, "tag": "seat-13273"}


def test_addresses_are_checked_and_lower_cased():
    assert emails.valid("  Amy@VT.edu ") == AMY
    assert emails.valid("a.b+c@mail.example.co") == "a.b+c@mail.example.co"
    for bad in (None, 5, "", "amy", "amy@", "@vt.edu", "amy@vt", "a b@vt.edu", "amy@vt.edu\nBcc: x@y.com",
                "a@b.com,c@d.com", "amy@-vt.edu", "amy..b@vt.edu", ".amy@vt.edu", "x" * 65 + "@vt.edu",
                "a@" + "b" * 250 + ".com", "ämy@vt.edu", "<amy@vt.edu>", '"a"@vt.edu'):
        assert emails.valid(bad) is None, bad


def test_alert_message():
    with env(**SMTP):
        m = emails.alert_message(AMY, PAYLOAD, "13273", "tok123")
    assert (m["To"], m["Subject"]) == (AMY, "Seat open: CMDA 2006 (CRN 13273)")
    assert m["From"] == "Seatcast <seatcast@mail.test>"
    assert m["List-Unsubscribe"] == "<https://seatcast.test/api/email/stop?t=tok123>"
    assert m["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert m["Message-ID"] and m["Date"] and m["Auto-Submitted"] == "auto-generated"
    text = m.get_content()
    for part in (PAYLOAD["body"], alerts.HOKIESPA_URL, "https://seatcast.test/stop?t=tok123&crn=13273",
                 "Not affiliated with or endorsed by Virginia Tech"):
        assert part in text, part


def test_code_message():
    with env(**SMTP):
        m = emails.code_message(AMY, "042137")
    assert "042137" in m["Subject"] and "042137" in m.get_content() and "10 minutes" in m.get_content()
    assert "ignore" in m.get_content() and m["List-Unsubscribe"] is None


def test_email_is_off_until_both_settings_exist():
    assert not emails.configured()
    with env(SEATCAST_SMTP_USER="x"):
        assert not emails.configured()
    with env(**SMTP):
        assert emails.configured()


def test_one_encrypted_connection_for_a_batch():
    with env(**SMTP):
        mailer = smtp()()
        for to in (AMY, BEN):
            assert mailer.send(emails.code_message(to, "111111")) == "sent"
        mailer.close()
    assert steps() == ["connect", "starttls", "login", "send", "send", "quit"]
    assert FakeSMTP.log[0][1] == ("smtp.gmail.com", 587, 10)


def test_a_dropped_connection_is_reopened_once():
    with env(**SMTP):
        mailer = smtp(send=[smtplib.SMTPServerDisconnected("gone"), None])()
        assert mailer.send(emails.code_message(AMY, "111111")) == "sent"
        assert steps().count("connect") == 2 and mailer.problem is None


def test_failures_say_nothing_secret_and_do_not_hammer():
    base.CAPTURE.records.clear()
    with env(**SMTP):
        mailer = smtp(login=[smtplib.SMTPAuthenticationError(535, b"bad app-secret for seatcast@mail.test")])()
        assert mailer.send(emails.code_message(AMY, "111111")) == "failed"
        assert mailer.send(emails.code_message(BEN, "222222")) == "failed"
        assert steps().count("connect") == 1 and "535" in mailer.problem  # one login try per batch
        refused = smtp(send=[smtplib.SMTPRecipientsRefused({AMY: (550, b"no " + AMY.encode())}), None])()
        assert refused.send(emails.code_message(AMY, "111111")) == "failed"
        assert refused.send(emails.code_message(BEN, "222222")) == "sent"  # one bad address spoils nothing
    for secret in ("app-secret", "vt.edu", "111111", "mail.test"):
        assert secret not in base.CAPTURE.text() + str(mailer.problem) + str(refused.problem), secret


def open_full(conn, make_mailer, now=NOW, push=None):
    """One sweep in which FULL opens, sending through the fake SMTP server and a fake push service."""
    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = CONFIRM_OPEN
    tt = FakeTT(pages)
    real, alerts.send_push = alerts.send_push, lambda w, p: (push if push is not None else []).append(w["endpoint"]) or "sent"
    try:
        with env(**SMTP):
            a = alerts.Alerter(tt, conn, now=lambda: now, mailer=make_mailer)
            return scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False, on_opened=a.handle_opened)
    finally:
        alerts.send_push = real


def test_an_opening_reaches_email_and_push_watchers():
    conn, _ = loaded_db()
    contact(conn, AMY)
    contact(conn, BEN)
    alerts.add_watch(conn, TERM, FULL, device(conn), now=NOW)
    pushed = []
    open_full(conn, smtp(), push=pushed)
    assert sent_to() == [AMY, BEN] and pushed == ["https://push.test/sub/1"]
    assert outcomes(conn) == ["sent"] * 3 and steps().count("connect") == 1 and steps()[-1] == "quit"
    token = db.subscription(conn, 1)["stop_token"]
    assert f"/stop?t={token}&crn={FULL}" in [m for n, m in FakeSMTP.log if n == "send"][0].get_content()


def test_refused_login_pings_the_owner_once_and_retries():
    conn, _ = loaded_db()
    contact(conn)
    pings = []
    real = (alerts.notify_ops, alerts._last_email_ping)
    alerts.notify_ops, alerts._last_email_ping = lambda text, **k: pings.append(text) or True, None
    refused = lambda: smtplib.SMTPAuthenticationError(535, b"no")
    try:
        r = open_full(conn, smtp(login=[refused()]))
        assert r["ok"] == 1 and outcomes(conn) == ["send_failed"]
        open_full(conn, smtp(login=[refused()]), now=NOW + timedelta(minutes=10))
        assert len(pings) == 1 and "email" in pings[0] and "vt.edu" not in pings[0]
        open_full(conn, smtp(), now=NOW + timedelta(minutes=20))
        assert outcomes(conn) == ["sent"]
        alerts.report_email_problem("again", NOW + timedelta(hours=7))
        assert len(pings) == 2
    finally:
        alerts.notify_ops, alerts._last_email_ping = real


def test_scraper_sends_email_without_push_keys_and_purges():
    conn, path = loaded_db()
    real = (alerts.LAST_DAY_TO_ADD, emails.Mailer)
    alerts.LAST_DAY_TO_ADD = {TERM: date(2099, 1, 1)}
    try:
        contact(conn)
        old = db.email_subscription(conn, BEN, "2020-01-01T00:00:00+00:00")
        conn.commit()
        pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
        pages[("CMDA", True, FULL)] = CONFIRM_OPEN
        emails.Mailer = smtp()
        with env(**SMTP):
            assert run_main(["--once", "--term", TERM, "--subjects", "CMDA"], FakeTT(pages), path) == 0
    finally:
        alerts.LAST_DAY_TO_ADD, emails.Mailer = real
    assert sent_to() == [AMY]
    assert db.subscription(conn, old)["gone_at"] is not None


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_a_batch_gives_up_on_a_broken_account():
    """Timeouts and account-level errors stop the batch: one try, not one per student."""
    def cut_off():  # smtplib hides a read timeout inside a disconnect
        e = smtplib.SMTPServerDisconnected("Connection unexpectedly closed: timed out")
        e.__context__ = TimeoutError("timed out")
        return e
    for e in (TimeoutError("slow"), cut_off(), smtplib.SMTPSenderRefused(550, b"no", "seatcast@mail.test"),
              smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded"),
              smtplib.SMTPDataError(421, b"try later"), smtplib.SMTPAuthenticationError(535, b"no"),
              smtplib.SMTPRecipientsRefused({AMY: (550, b"5.4.5 limit")}),
              smtplib.SMTPRecipientsRefused({AMY: (421, b"closing")})):
        with env(**SMTP):
            mailer = smtp(send=[e])()
            assert [mailer.send(emails.code_message(to, "111111")) for to in (AMY, BEN)] == ["failed"] * 2, repr(e)
        assert steps().count("send") == steps().count("connect") == 1 and mailer.problem, repr(e)


def test_one_message_the_server_dislikes_does_not_stop_the_batch():
    with env(**SMTP):
        mailer = smtp(send=[smtplib.SMTPDataError(554, b"looks odd")])()
        assert [mailer.send(emails.code_message(to, "111111")) for to in (AMY, BEN)] == ["failed", "sent"]


def test_a_batch_sends_for_a_minute_at_most():
    clock = Clock()

    class Slow(FakeSMTP):
        def send_message(self, msg):
            clock.t += 25
            super().send_message(msg)

    smtp()
    with env(**SMTP):
        mailer = emails.Mailer(smtp=Slow, clock=clock)
        clock.t += 500  # time between sends (re-checks, pushes) doesn't count
        assert [mailer.send(emails.code_message(AMY, "111111")) for _ in range(5)] == ["sent"] * 3 + ["failed"] * 2
    assert steps().count("send") == 3 and mailer.problem is None


def test_push_watchers_are_told_before_email_ones():
    conn, _ = loaded_db()
    contact(conn)
    alerts.add_watch(conn, TERM, FULL, device(conn), now=NOW)
    order = []
    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = CONFIRM_OPEN
    tt = FakeTT(pages)
    a = alerts.Alerter(tt, conn, now=lambda: NOW, send=lambda w, p: order.append(db.is_email(w)) or "sent")
    with env(**SMTP):
        scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False, on_opened=a.handle_opened)
    assert order == [False, True]


def test_email_watches_wait_while_email_is_not_set_up():
    conn, _ = loaded_db()
    contact(conn)
    pages = cmda(open_=base.page(base.OPEN_ROWS + FULL_ROW))
    pages[("CMDA", True, FULL)] = CONFIRM_OPEN
    tt = FakeTT(pages)
    a = alerts.Alerter(tt, conn, now=lambda: NOW, mailer=smtp())
    scrape.sweep(tt, conn, TERM, ["CMDA"], refresh_catalog=False, on_opened=a.handle_opened)
    assert outcomes(conn) == [] and steps() == []


def test_canonical_addresses():
    for typed, same in (("a.my+x@gmail.com", "amy@gmail.com"), ("a.m.y@googlemail.com", "amy@gmail.com"),
                        ("a.my+x@vt.edu", "a.my@vt.edu"), ("+x@vt.edu", "+x@vt.edu"), (AMY, AMY)):
        assert emails.canonical(typed) == same, typed


# --------------------------------------------------------------------------- the website

import re  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

import web.app as app_mod  # noqa: E402
from test_web import CHECK, make, seed, turn_on, vapid  # noqa: E402
from web import limits  # noqa: E402

WEB_NOW = datetime(2026, 12, 18, 15, 10, tzinfo=timezone.utc)


def site(fn):
    """Run a test with SMTP and push set up, and the fake mail server in place."""
    def run():
        real, emails.Mailer = emails.Mailer, smtp()
        try:
            with env(**SMTP), vapid():
                fn()
        finally:
            emails.Mailer = real
    run.__name__ = fn.__name__
    return run


def last_code():
    return re.search(r"\b\d{6}\b", [m for n, m in FakeSMTP.log if n == "send"][-1].get_content()).group()


def confirm(client, email=AMY):
    r = client.post("/api/email", json={"email": email})
    assert r.status_code == 202, r.text
    r = client.post("/api/email/confirm", json={"email": email, "code": last_code()})
    assert r.status_code == 201, r.text
    return {"X-Email-Key": r.json()["email_key"]}


def crns(client, headers):
    r = client.get("/api/watches", headers=headers)
    return sorted(w["crn"] for w in r.json()["watches"]) if r.status_code == 200 else r.status_code


@site
def test_sign_up_by_code_then_watch():
    client, conn = make()
    seed(conn)
    assert client.get("/api/config").json()["email"] is True
    r = client.post("/api/email", json={"email": " Amy@VT.edu "})
    assert r.status_code == 202 and sent_to() == [AMY] and last_code() not in r.text
    assert AMY not in "\n".join(conn.iterdump())  # nothing stored until it's confirmed
    r = client.post("/api/email/confirm", json={"email": "AMY@vt.edu", "code": last_code()})
    assert r.status_code == 201 and r.json()["email"] == AMY
    key = r.json()["email_key"]
    assert key not in "\n".join(conn.iterdump())
    head = {"X-Email-Key": key}
    assert client.post("/api/watches", json={"crn": "13273"}, headers=head).status_code == 201
    body = client.get("/api/watches", headers=head).json()
    assert [w["crn"] for w in body["watches"]] == ["13273"]
    assert body["channels"] == {"push": False, "email": AMY}


@site
def test_bad_addresses_and_codes():
    client, conn = make()
    for bad in ("amy", "", None, 5, "a@b.com\nBcc: c@d.com", ["a@b.com"]):
        assert client.post("/api/email", json={"email": bad}).status_code == 400, bad
    assert client.post("/api/email", json=[]).status_code == 400 and sent_to() == []
    client.post("/api/email", json={"email": AMY})
    good = last_code()
    wrong = "000000" if good != "000000" else "111111"
    for code in (wrong, "", None, 5, good + "1", [good]):
        assert client.post("/api/email/confirm", json={"email": AMY, "code": code}).status_code == 400, code
    assert client.post("/api/email/confirm", json={"email": BEN, "code": good}).status_code == 400
    spaced = f" {good[:3]} {good[3:]} "
    assert client.post("/api/email/confirm", json={"email": AMY, "code": spaced}).status_code == 201
    assert client.post("/api/email/confirm", json={"email": AMY, "code": good}).status_code == 400  # used


@site
def test_malformed_codes_do_not_use_up_tries():
    client, _ = make()
    client.post("/api/email", json={"email": AMY})
    for _ in range(8):
        client.post("/api/email/confirm", json={"email": AMY, "code": "12"})
    assert client.post("/api/email/confirm", json={"email": AMY, "code": last_code()}).status_code == 201


@site
def test_code_limits():
    client, conn = make()
    for _ in range(3):
        assert client.post("/api/email", json={"email": AMY}).status_code == 202
    r = client.post("/api/email", json={"email": AMY.upper()})
    assert r.status_code == 429 and "spam" in r.json()["error"] and len(sent_to()) == 3
    t = db.to_iso(WEB_NOW)
    for i in range(app_mod.CODES_PER_DAY - 3):
        db.add_email_code(conn, f"x{i}", "x", t, t)
    conn.commit()
    r = client.post("/api/email", json={"email": BEN})
    assert r.status_code == 503 and len(sent_to()) == 3


@site
def test_six_codes_a_day_per_address():
    client, conn = make()
    earlier = db.to_iso(WEB_NOW - timedelta(hours=5))
    for _ in range(6):
        db.add_email_code(conn, app_mod._address_hash(AMY), "x", earlier, earlier)
    conn.commit()
    assert client.post("/api/email", json={"email": AMY}).status_code == 429


@site
def test_a_code_that_could_not_be_sent():
    client, conn = make()
    emails.Mailer = smtp(login=[smtplib.SMTPAuthenticationError(535, b"no")])
    pings = []
    real = (alerts.notify_ops, alerts._last_email_ping)
    alerts.notify_ops, alerts._last_email_ping = lambda text, **k: pings.append(text) or True, None
    try:
        r = client.post("/api/email", json={"email": AMY})
    finally:
        alerts.notify_ops, alerts._last_email_ping = real
    assert r.status_code == 502 and len(pings) == 1
    assert conn.execute("SELECT COUNT(*) FROM email_codes").fetchone()[0] == 1  # counts toward the limits


def test_email_off_on_this_server():
    client, _ = make()
    assert client.get("/api/config").json()["email"] is False
    assert client.post("/api/email", json={"email": AMY}).status_code == 503


@site
def test_two_browsers_share_one_address():
    client, conn = make()
    seed(conn)
    laptop = confirm(client)
    client.post("/api/watches", json={"crn": "13273"}, headers=laptop)
    phone = confirm(client)
    assert phone != laptop and crns(client, phone) == crns(client, laptop) == ["13273"]
    other = confirm(client, BEN)
    assert crns(client, other) == []
    assert client.delete("/api/email/me", headers=phone).status_code == 204
    assert crns(client, laptop) == crns(client, phone) == 401 and crns(client, other) == []
    assert AMY not in "\n".join(conn.iterdump())


@site
def test_push_and_email_stay_in_step():
    client, conn = make()
    seed(conn, extra_full=3)
    both = {"X-Device-Key": turn_on(client)}
    client.post("/api/watches", json={"crn": "13273"}, headers=both)
    client.post("/api/email", json={"email": AMY})
    r = client.post("/api/email/confirm", json={"email": AMY, "code": last_code()}, headers=both)
    email_only = {"X-Email-Key": r.json()["email_key"]}
    both.update(email_only)
    assert crns(client, email_only) == ["13273"]  # the running watch was copied over
    r = client.post("/api/watches", json={"crn": "20000"}, headers=both)
    body = client.get("/api/watches", headers=both).json()
    assert sorted(w["crn"] for w in body["watches"]) == ["13273", "20000"]
    assert body["channels"] == {"push": True, "email": AMY}
    assert len(db.watches(conn, db.to_iso(WEB_NOW))) == 4
    assert client.delete(f"/api/watches/{r.json()['watch']['id']}", headers=both).status_code == 204
    assert crns(client, both) == crns(client, email_only) == ["13273"]
    assert client.delete("/api/devices/me", headers=both).status_code == 204  # push off, email stays on
    body = client.get("/api/watches", headers=both).json()
    assert body["channels"] == {"push": False, "email": AMY} and len(body["watches"]) == 1


@site
def test_turning_push_on_copies_email_watches():
    client, conn = make()
    seed(conn)
    head = confirm(client)
    client.post("/api/watches", json={"crn": "13273"}, headers=head)
    from test_web import SUB
    key = client.post("/api/devices", json=SUB, headers=head).json()["device_key"]
    assert crns(client, {"X-Device-Key": key}) == ["13273"]


@site
def test_ten_sections_whatever_the_channels():
    client, conn = make()
    seed(conn, extra_full=11)
    head = {**confirm(client), "X-Device-Key": turn_on(client)}
    for i in range(10):
        assert client.post("/api/watches", json={"crn": str(20000 + i)}, headers=head).status_code == 201
    r = client.post("/api/watches", json={"crn": "20010"}, headers=head)
    assert r.status_code == 400 and "10 sections" in r.json()["error"]
    assert client.post("/api/watches", json={"crn": "20003"}, headers=head).status_code == 201  # already watched


@site
def test_stop_links():
    client, conn = make()
    seed(conn, extra_full=2)
    head = confirm(client)
    for crn in ("13273", "20000", "20001"):
        client.post("/api/watches", json={"crn": crn}, headers=head)
    token = conn.execute("SELECT stop_token FROM push_subscriptions").fetchone()[0]
    page = client.get(f"/stop?t={token}&crn=13273")  # a mail scanner opening the link
    assert page.status_code == 200 and "<title>" in page.text and token not in page.text
    assert client.get(f"/api/email/stop?t={token}").status_code == 405
    assert len(crns(client, head)) == 3
    r = client.post(f"/api/email/stop?t={token}&crn=13273")
    assert r.status_code == 200 and r.json() == {"stopped": "13273"} and crns(client, head) == ["20000", "20001"]
    assert client.post(f"/api/email/stop?t={token}&crn=13273").status_code == 200  # twice is fine
    assert client.post(f"/api/email/stop?t={token}&crn=x").status_code == 400
    r = client.post(f"/api/email/stop?t={token}", content=b"List-Unsubscribe=One-Click",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and r.json() == {"stopped": "all"} and crns(client, head) == 401
    assert AMY not in "\n".join(conn.iterdump())
    for bad in (token, "", "nope", "x" * 500):
        assert client.post("/api/email/stop", params={"t": bad}).status_code == 404, bad


@site
def test_email_routes_are_rate_limited():
    client, _ = make(rate_limit=True)
    codes = [client.post("/api/email", json={"email": "x"}).status_code for _ in range(21)]
    assert codes == [400] * 20 + [429]
    codes = [client.post("/api/email/confirm", json={}).status_code for _ in range(31)]
    assert codes == [400] * 30 + [429]


# --------------------------------------------------------------------------- sign-up limits and linked devices

@site
def test_aliases_of_one_address_share_its_limits():
    client, conn = make()
    typed = ["amy@gmail.com", "a.my+1@gmail.com", "am.y+2@googlemail.com"]
    for email in typed:
        assert client.post("/api/email", json={"email": email}).status_code == 202
    assert sent_to() == typed  # sent to the address as typed
    code = last_code()
    assert client.post("/api/email", json={"email": "a.m.y@gmail.com"}).status_code == 429
    assert client.post("/api/email/confirm", json={"email": "amy@gmail.com", "code": code}).status_code == 400
    r = client.post("/api/email/confirm", json={"email": typed[2], "code": code})
    assert r.status_code == 201 and r.json()["email"] == typed[2]


def test_rate_limiter_with_an_hour_window():
    clock = Clock()
    rl = limits.RateLimiter(2, window=3600, clock=clock)
    assert [rl.allow("a") for _ in range(3)] == [True, True, False]
    clock.t += 3000  # idle for longer than FORGET_AFTER
    assert rl.allow("b") and not rl.allow("a")
    clock.t += 601
    assert rl.allow("a")


@site
def test_thirty_code_requests_an_hour_per_client():
    clock = Clock()
    real = limits.RateLimiter.__init__.__defaults__
    limits.RateLimiter.__init__.__defaults__ = tuple(clock if d is time.monotonic else d for d in real)
    try:
        client, _ = make(rate_limit=True)
        codes = []
        for _ in range(31):
            clock.t += 10
            r = client.post("/api/email", json={"email": "x"})
            codes.append(r.status_code)
    finally:
        limits.RateLimiter.__init__.__defaults__ = real
    assert codes == [400] * 30 + [429]
    assert "hour" in r.json()["error"] and r.headers["retry-after"] == "3600"


@site
def test_failed_codes_count_and_a_broken_account_pauses_sign_ups():
    clock = [WEB_NOW]
    path = Path(tempfile.mkdtemp()) / "test.db"
    client = TestClient(app_mod.create_app(db_path=path, term=TERM, now=lambda: clock[0], rate_limit=False))
    pings = []
    real = (alerts.notify_ops, alerts._last_email_ping)
    alerts.notify_ops, alerts._last_email_ping = lambda text, **k: pings.append(text) or True, None
    try:
        emails.Mailer = smtp(login=[smtplib.SMTPAuthenticationError(535, b"no")])
        assert client.post("/api/email", json={"email": AMY}).status_code == 502
        r = client.post("/api/email", json={"email": BEN})
        assert r.status_code == 503 and "few minutes" in r.json()["error"]
        assert steps().count("connect") == 1  # the second one didn't try
        clock[0] += timedelta(minutes=5)
        emails.Mailer = smtp(send=[smtplib.SMTPRecipientsRefused({AMY: (550, b"no")})])
        assert client.post("/api/email", json={"email": AMY}).status_code == 502  # their address, not our account
        assert client.post("/api/email", json={"email": AMY}).status_code == 202
        assert client.post("/api/email", json={"email": AMY}).status_code == 429  # the two failures counted
    finally:
        alerts.notify_ops, alerts._last_email_ping = real


@site
def test_a_failed_resend_leaves_the_earlier_code_working():
    client, _ = make()
    client.post("/api/email", json={"email": AMY})
    code = last_code()
    emails.Mailer = smtp(send=[smtplib.SMTPRecipientsRefused({AMY: (450, b"busy")})])
    assert client.post("/api/email", json={"email": AMY}).status_code == 502
    failed = last_code()
    assert client.post("/api/email/confirm", json={"email": AMY, "code": failed}).status_code == 400 or failed == code
    assert client.post("/api/email/confirm", json={"email": AMY, "code": code}).status_code == 201


def phone_and_laptop(client):
    """Two browsers on Amy's address, each with notifications on as well."""
    both = []
    for name in ("phone", "laptop"):
        head = {"X-Device-Key": turn_on(client, f"https://fcm.googleapis.com/fcm/send/{name}")}
        client.post("/api/email", json={"email": AMY})
        r = client.post("/api/email/confirm", json={"email": AMY, "code": last_code()}, headers=head)
        both.append({**head, "X-Email-Key": r.json()["email_key"]})
    return both


def push_only(head):
    return {"X-Device-Key": head["X-Device-Key"]}


def email_only(head):
    return {"X-Email-Key": head["X-Email-Key"]}


@site
def test_devices_on_one_address_stay_in_step():
    client, conn = make()
    seed(conn, extra_full=3)
    phone, laptop = phone_and_laptop(client)
    client.post("/api/watches", json={"crn": "13273"}, headers=phone)
    assert crns(client, push_only(laptop)) == crns(client, email_only(phone)) == ["13273"]
    r = client.post("/api/watches", json={"crn": "20000"}, headers=push_only(laptop))  # its email key is lost
    assert crns(client, push_only(phone)) == crns(client, email_only(phone)) == ["13273", "20000"]
    assert client.delete(f"/api/watches/{r.json()['watch']['id']}", headers=push_only(laptop)).status_code == 204
    assert crns(client, phone) == crns(client, laptop) == ["13273"]
    assert len(db.watches(conn, db.to_iso(WEB_NOW))) == 3


@site
def test_a_new_device_brings_its_watches_to_the_others():
    client, conn = make()
    seed(conn, extra_full=1)
    phone, _ = phone_and_laptop(client)
    tablet = {"X-Device-Key": turn_on(client, "https://fcm.googleapis.com/fcm/send/tablet")}
    client.post("/api/watches", json={"crn": "20000"}, headers=tablet)
    client.post("/api/email", json={"email": AMY})
    client.post("/api/email/confirm", json={"email": AMY, "code": last_code()}, headers=tablet)
    assert crns(client, push_only(phone)) == ["20000"]


@site
def test_an_email_stop_link_leaves_push_watches_and_stays_stopped():
    client, conn = make()
    seed(conn, extra_full=1)
    phone, laptop = phone_and_laptop(client)
    client.post("/api/watches", json={"crn": "13273"}, headers=phone)
    token = conn.execute("SELECT stop_token FROM push_subscriptions WHERE stop_token IS NOT NULL").fetchone()[0]
    client.post(f"/api/email/stop?t={token}&crn=13273")
    client.get("/api/watches", headers=laptop)  # loading the page doesn't bring it back
    assert crns(client, email_only(phone)) == []
    assert crns(client, push_only(phone)) == crns(client, push_only(laptop)) == ["13273"]


@site
def test_forgetting_the_address_unlinks_its_devices():
    client, conn = make()
    seed(conn, extra_full=1)
    phone, laptop = phone_and_laptop(client)
    client.post("/api/watches", json={"crn": "13273"}, headers=phone)
    assert client.delete("/api/email/me", headers=phone).status_code == 204
    assert crns(client, phone) == crns(client, laptop) == ["13273"]  # notifications keep going
    client.post("/api/watches", json={"crn": "20000"}, headers=phone)
    assert crns(client, laptop) == ["13273"]
    assert conn.execute("SELECT COUNT(*) FROM push_subscriptions WHERE contact_id IS NOT NULL").fetchone()[0] == 0


@site
def test_loading_the_page_links_and_turning_on_afresh_unlinks():
    client, conn = make()
    seed(conn)
    link = lambda: conn.execute("SELECT contact_id FROM push_subscriptions WHERE key_hash IS NOT NULL").fetchone()[0]
    head = {**confirm(client), "X-Device-Key": turn_on(client)}
    assert link() is None
    client.get("/api/watches", headers=head)
    assert link() is not None
    turn_on(client)  # the same browser, without the address this time
    assert link() is None


@site
def test_adding_a_watch_says_which_channels_have_it():
    client, conn = make()
    seed(conn)
    r = client.post("/api/watches", json={"crn": "13273"}, headers=confirm(client))
    assert r.json()["channels"] == {"push": False, "email": AMY}


@site
def test_watches_over_the_limit_are_reported():
    client, conn = make()
    seed(conn, extra_full=14)
    email = confirm(client)
    for i in range(8):
        client.post("/api/watches", json={"crn": str(20000 + i)}, headers=email)
    from test_web import SUB
    r = client.post("/api/devices", json=SUB, headers=email)
    assert r.json()["not_copied"] == 0
    other = {"X-Device-Key": turn_on(client, "https://fcm.googleapis.com/fcm/send/other")}
    for i in range(7, 13):
        client.post("/api/watches", json={"crn": str(20000 + i)}, headers=other)
    client.post("/api/email", json={"email": AMY})
    r = client.post("/api/email/confirm", json={"email": AMY, "code": last_code()}, headers=other)
    # 13 sections in all: the address had room for 2 of the 5 new ones, and this device for 4 of the 7 old ones
    assert r.status_code == 201 and r.json()["not_copied"] == 6
    for sub in (1, 2, 3):
        assert len(db.device_watches(conn, sub, db.to_iso(WEB_NOW))) == 10
    assert confirm(client, BEN)


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
