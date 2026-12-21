"""Seatcast alerts: ops pings to the site's owner, and seat alerts to watchers by web push or email.

Environment (secrets: never commit, log or print them)
  SEATCAST_HEARTBEAT_URL      a Healthchecks.io ping URL; the scraper pings it after good sweeps,
                              and posts to <URL>/fail when VT says stop
  SEATCAST_VAPID_PRIVATE_KEY  the web push signing key, from `python alerts.py vapid-keys`
  SEATCAST_VAPID_SUBJECT      a contact for push services, like mailto:someone@example.com
  With both VAPID variables set, the scraper sends a web push to every watcher when a watched
  full section opens (re-checked first, once per opening, at most every 30 minutes per watch).
  Email alerts have their own settings: see emails.py.

Usage
  python alerts.py test-ops                                 # send a test ops ping
  python alerts.py watch add 13273 --term 202701 --device 1  # watch a CRN from a saved device
  python alerts.py watch list [--term 202701]
  python alerts.py watch stop 3
  python alerts.py test-email you@example.com                # check the email settings
  python alerts.py vapid-keys                                # once, ever: new keys break every subscription
"""

import argparse
import base64
import json
import logging
import os
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone

import requests

import db
import emails

log = logging.getLogger("seatcast")


# --------------------------------------------------------------------------- ops pings

def _heartbeat_url():
    return os.environ.get("SEATCAST_HEARTBEAT_URL") or None


def notify_ops(text: str, http=requests) -> bool:
    """Tell the owner something needs a look: Healthchecks.io marks the check down with this text."""
    url = _heartbeat_url()
    if not url:
        log.warning("ops: %s", text)
        return False
    try:
        r = http.post(url + "/fail", data=text, timeout=10)
        if 200 <= r.status_code < 300:
            return True
        log.warning("ops ping failed: HTTP %s (%s)", r.status_code, text)
    except Exception as e:  # never let a ping problem stop the scraper
        log.warning("ops ping failed: %s (%s)", type(e).__name__, text)
    return False


def ping_heartbeat(http=requests) -> None:
    """Tell Healthchecks.io a sweep went well. Also clears an earlier /fail."""
    url = _heartbeat_url()
    if not url:
        return
    try:
        http.get(url, timeout=10)
    except Exception as e:
        log.warning("heartbeat ping failed: %s", type(e).__name__)


# --------------------------------------------------------------------------- watches

# The last day to add a class, per term, from registrar.vt.edu's Enrollment Dates.
# Add each new term when it is posted.
LAST_DAY_TO_ADD = {"202701": date(2027, 1, 25)}


class WatchError(ValueError):
    pass


def _day(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def watch_expiry(term: str) -> datetime:
    """11:59:59 p.m. Eastern on the term's last day to add, as an aware UTC datetime."""
    day = LAST_DAY_TO_ADD.get(term)
    if day is None:
        raise WatchError(f"No last day to add is known for term {term}. Add it to LAST_DAY_TO_ADD in alerts.py.")
    return datetime.combine(day, time(23, 59, 59), tzinfo=db.EASTERN).astimezone(timezone.utc)


def add_watch(conn, term: str, crn: str, subscription_id: int, now=None) -> int:
    """Check that a watch can ever fire, save it and return its id. Raises WatchError if not."""
    now = now or datetime.now(timezone.utc)
    sub = db.subscription(conn, subscription_id)
    if sub is None or sub["gone_at"] is not None:
        raise WatchError('This device doesn\'t have alerts turned on. Tap "Turn on alerts" first.')
    expires = watch_expiry(term)
    if now >= expires:
        raise WatchError(f"The last day to add for term {term} was {_day(LAST_DAY_TO_ADD[term])}.")
    sec = db.section(conn, term, crn)
    if sec is None:
        raise WatchError(f"CRN {crn} isn't in the term {term} data yet. Check the CRN, or wait for the next "
                         "full-list refresh (every 6 hours).")
    if sec["removed_at"] is not None:
        raise WatchError(f"CRN {crn} is no longer listed on the Timetable.")
    if sec["capacity"] == 0:
        raise WatchError(f"CRN {crn} has capacity 0: its seats are held elsewhere (a cross-listed section, or "
                         "the department), so it never opens. Watch the section that holds the seats.")
    wid = db.insert_watch(conn, term, crn, subscription_id, db.to_iso(now), db.to_iso(expires))
    conn.commit()
    return wid


# --------------------------------------------------------------------------- email housekeeping

EMAIL_PING_EVERY = timedelta(hours=6)
_last_email_ping = None


def report_email_problem(problem: str, now) -> None:
    """Tell the owner that email itself is broken (a locked account, a spent limit), at most every 6 hours."""
    global _last_email_ping
    if _last_email_ping is not None and now - _last_email_ping < EMAIL_PING_EVERY:
        return
    _last_email_ping = now
    notify_ops(f"Seatcast can't send email: {problem}. Check the sending account; alerts retry 3 times.")


def purge_emails(conn, now=None) -> int:
    """Forget addresses past the last day to add, or idle for 30 days with no watch ever set."""
    now = now or datetime.now(timezone.utc)
    n = db.purge_emails(conn, db.to_iso(now), db.to_iso(now - timedelta(days=30)), db.to_iso(now - timedelta(days=1)))
    conn.commit()
    if n:
        log.info("forgot %d email address(es) that are no longer needed", n)
    return n


# --------------------------------------------------------------------------- web push alerts

COOLDOWN = timedelta(minutes=30)  # at most one alert per watch in this window
PUSH_TTL_SECONDS = 1800  # a push service drops an alert it couldn't deliver in 30 minutes
HOKIESPA_URL = "https://hokiespa.vt.edu/"


def _clock(ts: str) -> str:
    """An ISO timestamp as Eastern clock time, like 10:42 AM."""
    t = datetime.fromisoformat(ts).astimezone(db.EASTERN)
    return f"{t.hour % 12 or 12}:{t:%M %p}"


def format_alert(section, opened_ts: str, prev_ts) -> dict:
    """The notification for one opening. Never promises it's instant or registers anyone."""
    crn = section["crn"]
    when = (f"opened between {_clock(prev_ts)} and {_clock(opened_ts)} ET" if prev_ts
            else f"was seen open at {_clock(opened_ts)} ET")
    return {
        "title": f"Seat open: {section['course'].replace('-', ' ')}",
        "body": f"CRN {crn} {when} (Seatcast checks about every 10 minutes). It may already be taken. "
                "Register yourself in HokieSPA.",
        "url": HOKIESPA_URL,
        "tag": f"seat-{crn}",
    }


def send_push(subscription, payload: dict, webpush=None) -> str:
    """Send one web push. Returns 'sent', 'gone' (the browser is gone for good) or 'failed'. Never raises."""
    try:
        import pywebpush  # imported here, so the scraper still runs where it isn't installed
        webpush = webpush or pywebpush.webpush
        webpush(
            subscription_info={"endpoint": subscription["endpoint"],
                               "keys": {"p256dh": subscription["p256dh"], "auth": subscription["auth"]}},
            data=json.dumps(payload),
            vapid_private_key=os.environ.get("SEATCAST_VAPID_PRIVATE_KEY"),
            vapid_claims={"sub": os.environ.get("SEATCAST_VAPID_SUBJECT")},
            ttl=PUSH_TTL_SECONDS,
            headers={"Urgency": "high"},
            timeout=10,
        )
        return "sent"
    except Exception as e:  # the message can hold the endpoint, so log only the type and status
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in (404, 410) and type(e).__name__ == "WebPushException":
            return "gone"
        log.warning("push failed: %s%s", type(e).__name__, f" (HTTP {status})" if status else "")
        return "failed"


class Alerter:
    """Turns openings into push and email alerts: re-check, send once per watch, log every outcome."""

    def __init__(self, tt, conn, now=None, send=None, mailer=None):
        self.tt = tt
        self.conn = conn
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.send = send or self._send
        self.new_mailer = mailer or (lambda: emails.Mailer())
        self._mailer = None  # one mail connection, shared by the watchers of a batch

    def _send(self, watch, payload) -> str:
        if not db.is_email(watch):
            return send_push(watch, payload)
        try:
            msg = emails.alert_message(db.email_address(watch), payload, watch["crn"], watch["stop_token"])
        except Exception as e:
            log.warning("could not write an email: %s", type(e).__name__)
            return "failed"
        if self._mailer is None:
            self._mailer = self.new_mailer()
        return self._mailer.send(msg)

    def _close_mailer(self) -> None:
        if self._mailer is not None:
            self._mailer.close()
            if self._mailer.problem:
                report_email_problem(self._mailer.problem, self.now())
            self._mailer = None

    def handle_opened(self, term: str, subject: str, crns: list) -> Counter:
        try:
            return self._handle_opened(term, subject, crns)
        finally:
            self._close_mailer()

    def _handle_opened(self, term: str, subject: str, crns: list) -> Counter:
        from scrape import TimetableBlocked, TimetableError  # scrape imports this module

        conn = self.conn
        outcomes = Counter()
        for crn in crns:
            snap = db.last_status(conn, term, crn)
            if snap is None:
                continue
            now = self.now()
            due = db.due_watches(conn, term, crn, snap["ts"], db.to_iso(now), db.to_iso(now - COOLDOWN))
            if not emails.configured():
                due = [w for w in due if not db.is_email(w)]
            due.sort(key=db.is_email)  # push first: it's quick, and email can be slow
            if not due:
                continue
            try:
                still_open = self.tt.search_crn(term, subject, crn)
            except TimetableBlocked:
                raise
            except TimetableError as e:
                log.warning("CRN %s: re-check failed (%s); no alert", crn, e)
                still_open = None
            here = Counter()
            if still_open:
                payload = format_alert(db.section(conn, term, crn), snap["ts"], snap["prev_ts"])
            for w in due:
                if still_open is None:
                    outcome = "check_failed"
                elif not still_open:
                    outcome = "not_open"
                else:
                    result = self.send(w, payload)
                    outcome = {"sent": "sent", "gone": "gone"}.get(result, "send_failed")
                    if outcome == "gone":
                        db.mark_subscription_gone(conn, w["subscription_id"], db.to_iso(now))
                db.record_alert(conn, w["id"], term, crn, snap["ts"], db.to_iso(now), outcome)
                conn.commit()  # each outcome is kept, even if a later send or write fails
                here[outcome] += 1
            outcomes += here
            log.info("CRN %s opened: %s", crn, ", ".join(f"{k} {n}" for k, n in sorted(here.items())))
        return outcomes


def _vapid_keys() -> int:
    import py_vapid
    from cryptography.hazmat.primitives import serialization

    key = py_vapid.Vapid()
    key.generate_keys()
    raw = key.private_key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    print("Save this line in the scraper's environment file, and keep it secret:")
    print(f"SEATCAST_VAPID_PRIVATE_KEY={b64(raw)}")
    print(f"Public key for the website: {b64(public)}")
    print("Make keys only once: new keys stop every existing subscription from working.")
    return 0


# --------------------------------------------------------------------------- command line

def _watch(args) -> int:
    conn = db.connect()
    if args.action == "add":
        try:
            wid = add_watch(conn, args.term, args.crn, args.device)
        except WatchError as e:
            print(e)
            return 1
        sec = db.section(conn, args.term, args.crn)
        print(f"Watch {wid}: CRN {args.crn} ({sec['course']}) until the last day to add, "
              f"{_day(LAST_DAY_TO_ADD[args.term])}.")
        return 0
    if args.action == "list":
        rows = db.watches(conn, active_at=db.now_iso(), term=args.term)
        if not rows:
            print("No active watches.")
        for w in rows:
            sec = db.section(conn, w["term"], w["crn"])
            course = sec["course"] if sec else "?"
            last = LAST_DAY_TO_ADD.get(w["term"])
            print(f"{w['id']:>5}  term {w['term']}  CRN {w['crn']}  {course}  device {w['subscription_id']}  "
                  f"until {_day(last) if last else w['expires_at']}")
        return 0
    if not db.end_watch(conn, args.watch_id, db.now_iso()):
        print(f"No active watch {args.watch_id}.")
        return 1
    conn.commit()
    print(f"Stopped watch {args.watch_id}.")
    return 0


def _test_ops() -> int:
    if not _heartbeat_url():
        print("SEATCAST_HEARTBEAT_URL: not set")
        return 1
    sent = notify_ops("Seatcast test: ops pings land here.")
    ping_heartbeat()
    print(f"SEATCAST_HEARTBEAT_URL: {'sent' if sent else 'failed'}")
    return 0 if sent else 1


TEST_PUSH = {"title": "Seatcast test", "body": "Alerts work on this device.", "url": HOKIESPA_URL, "tag": "test"}


def _test_push(device_id: int, send=None) -> int:
    """Send a sample notification to one device; prints sent, gone or failed."""
    send = send or send_push
    conn = db.connect()
    sub = db.subscription(conn, device_id)
    if sub is None or sub["gone_at"] is not None or db.is_email(sub):
        print(f"No device {device_id} with alerts on.")
        return 1
    outcome = send(sub, dict(TEST_PUSH))
    if outcome == "gone":
        db.mark_subscription_gone(conn, device_id, db.now_iso())
        conn.commit()
    print(outcome)
    return 0 if outcome == "sent" else 1


def _test_email(to: str) -> int:
    """Send a sample email; prints sent or what went wrong."""
    to = emails.valid(to)
    if to is None or not emails.configured():
        print("That address doesn't look right." if to is None else
              "SEATCAST_SMTP_USER or SEATCAST_SMTP_PASSWORD: not set")
        return 1
    mailer = emails.Mailer()
    outcome = mailer.send(emails.test_message(to))
    mailer.close()
    print(outcome if outcome == "sent" else f"failed: {mailer.problem or 'the address was refused'}")
    return 0 if outcome == "sent" else 1


def main(argv=None, send=None) -> int:
    p = argparse.ArgumentParser(description="Seatcast alerts and ops pings.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("test-ops", help="send a test ops ping through SEATCAST_HEARTBEAT_URL")
    w = sub.add_parser("watch", help="add, list or stop watches (for testing on your own devices)")
    wsub = w.add_subparsers(dest="action", required=True)
    add = wsub.add_parser("add")
    add.add_argument("crn")
    add.add_argument("--term", required=True)
    add.add_argument("--device", type=int, required=True, help="push subscription id")
    lst = wsub.add_parser("list")
    lst.add_argument("--term")
    stop = wsub.add_parser("stop")
    stop.add_argument("watch_id", type=int)
    sub.add_parser("vapid-keys", help="make the web push key pair (once, ever)")
    tp = sub.add_parser("test-push", help="send a sample notification to one device")
    tp.add_argument("--device", type=int, required=True, help="push subscription id")
    te = sub.add_parser("test-email", help="send a sample email to check the email settings")
    te.add_argument("address")
    args = p.parse_args(argv)
    if args.command == "test-ops":
        return _test_ops()
    if args.command == "watch":
        return _watch(args)
    if args.command == "vapid-keys":
        return _vapid_keys()
    if args.command == "test-push":
        return _test_push(args.device, send=send)
    if args.command == "test-email":
        return _test_email(args.address)
    return 2


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.exit(main())
