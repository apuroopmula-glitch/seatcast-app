"""Seatcast scraper: records when VT class sections open and fill.

VT's public Timetable of Classes shows each section's capacity but not how many
seats are taken. It can filter to "open sections only", so each sweep asks, per
subject, which sections are open right now. A section that's known but not in
the open list is full. A snapshot row is written only when that status (or the
capacity) changes, so the database stays small. Every few hours the full section
list is downloaded too: that finds new full sections, and marks sections the
Timetable no longer lists as removed so they stop being logged as full. Every
check of every subject is logged in the observations table, so gaps show.

Polite by design:
  * one request at a time, with a pause (default 3 s) between requests
  * sweeps start at most every 10 minutes (default)
  * backs off on errors and stops a sweep if VT keeps failing
  * public pages only: no login or credentials, never registers anyone

Hard to knock over: a bad page or a failed check skips that subject for one sweep
and is logged as a failed check. It never stops the scraper.

Examples
  python scrape.py --once --term 202701 --subjects CMDA,CS   # quick test on two subjects
  python scrape.py --once --term 202701                      # one full sweep, all subjects
  python scrape.py --term 202701                             # run forever, every 10 minutes
"""

import argparse
import email.utils
import fcntl
import io
import logging
import math
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

import alerts
import db
import emails

BASE = "https://selfservice.banner.vt.edu/ssb"
FORM_URL = f"{BASE}/HZSKVTSC.P_DispRequest"
SEARCH_URL = f"{BASE}/HZSKVTSC.P_ProcRequest"
USER_AGENT = (os.environ.get("SEATCAST_USER_AGENT") or os.environ.get("HOKIESEATS_USER_AGENT")  # old name
              or "Seatcast/0.1 (student project; polls every 10 min; no login)")

log = logging.getLogger("seatcast")


class TimetableError(Exception):
    pass


class TimetableBlocked(TimetableError):
    """VT answered 403 or 429: stop asking, don't retry."""

    def __init__(self, status: int, retry_after=None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.retry_after = retry_after


BLOCK_WAIT_SECONDS = 3600


def parse_retry_after(value, now=None):
    """Seconds to wait from a Retry-After header (a number or an HTTP date), or None."""
    if not value:
        return None
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) else None  # "inf" would crash time.sleep
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (when - (now or datetime.now(timezone.utc))).total_seconds()


def block_wait(e: TimetableBlocked) -> float:
    return max(BLOCK_WAIT_SECONDS, e.retry_after or 0)


NAP_SECONDS = 600  # longest single sleep between sweeps, so the heartbeat keeps coming


def sweep_interval(now: datetime, day_minutes: float, night_minutes: float) -> timedelta:
    """Minutes between sweep starts: slower from 1:00 to 5:59 a.m. Eastern, never faster than day."""
    if 1 <= now.astimezone(db.EASTERN).hour <= 5:
        return timedelta(minutes=max(day_minutes, night_minutes))
    return timedelta(minutes=day_minutes)


class AlreadyRunning(Exception):
    pass


def parse_subjects(text, available: list) -> list:
    """The subjects to poll: all of them, or the comma-separated codes in text, checked."""
    if text is None:
        return list(available)
    codes = [c.strip().upper() for c in text.split(",") if c.strip()]
    unknown = [c for c in codes if c not in available]
    if unknown:
        raise ValueError(f"unknown subject code(s): {', '.join(unknown)}")
    return codes


def acquire_lock(conn):
    """Hold <database file>.lock so a second scraper on the same database exits at once."""
    path = next(r["file"] for r in conn.execute("PRAGMA database_list") if r["name"] == "main") + ".lock"
    f = open(path, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise AlreadyRunning(f"another scraper holds {path}") from None
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()}\n")
    f.flush()
    return f


# --------------------------------------------------------------------------- HTTP

class Timetable:
    def __init__(self, delay: float = 3.0, campus: str = "0"):
        self.delay = delay
        self.campus = campus
        self.http = requests.Session()
        self.http.headers["User-Agent"] = USER_AGENT
        self._last_response = None  # when the last response ended (time.monotonic)

    def _wait_turn(self) -> None:
        """Wait until `delay` seconds have passed since the last response ended."""
        if self._last_response is not None:
            gap = time.monotonic() - self._last_response
            if gap < self.delay:
                time.sleep(self.delay - gap)

    def _request(self, method: str, url: str, data=None, tries: int = 3) -> str:
        backoff = max(self.delay, 5.0)
        for attempt in range(1, tries + 1):
            self._wait_turn()
            try:
                try:
                    r = self.http.request(method, url, data=data, timeout=60)
                finally:
                    self._last_response = time.monotonic()
                if r.status_code in (403, 429):  # VT says stop: no retries
                    raise TimetableBlocked(r.status_code, parse_retry_after(r.headers.get("Retry-After")))
                if r.status_code >= 500:
                    raise TimetableError(f"HTTP {r.status_code}")
                r.raise_for_status()
                return r.text
            except TimetableBlocked:
                raise
            except (requests.RequestException, TimetableError) as e:
                if attempt == tries:
                    raise TimetableError(str(e)) from e
                log.warning("request failed (%s), retrying in %.0fs", e, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)
        raise AssertionError("unreachable")

    # ---- form metadata

    def terms_and_subjects(self):
        """Return ({term: label}, {term: [subject codes]}) from the search form."""
        html = self._request("GET", FORM_URL)
        terms = {}
        sel = re.search(r'name="TERMYEAR".*?</select>', html, re.S | re.I)
        if sel:
            for value, label in re.findall(r'<option value="(\d+)"[^>]*>([^<]+)', sel.group(0), re.I):
                if "select" not in label.lower():
                    terms[value] = label.strip()
        subjects = {}
        for term, body in re.findall(r'case "(\d+)"\s*:(.*?)break;', html, re.S):
            codes = re.findall(r'new Option\("[^"]*","([^"%]+)"', body)
            subjects[term] = codes
        return terms, subjects

    # ---- search

    def search(self, term: str, subject: str, open_only: bool, crn: str = "") -> list:
        data = {
            "CAMPUS": self.campus,
            "TERMYEAR": term,
            "CORE_CODE": "AR%",
            "subj_code": subject,
            "SCHDTYPE": "%",
            "CRSE_NUMBER": "",
            "crn": crn,
            "open_only": "on" if open_only else "",
            "sess_code": "%",
            "disp_comments_in": "N",
            "BTN_PRESSED": "FIND class sections",
            "inst_name": "",
        }
        html = self._request("POST", SEARCH_URL, data=data)
        if "NO SECTIONS FOUND" in html:
            return []
        if "problem with your request" in html or "ERROR WITH YOUR REQUEST" in html:
            msg = re.search(r"<li>([^<]+)", html)
            raise TimetableError(msg.group(1) if msg else "Timetable rejected the search")
        return parse_sections(html)

    def search_crn(self, term: str, subject: str, crn: str) -> bool:
        """Is this one section open right now? One narrow request, with the usual delay and limits."""
        return any(s["crn"] == crn for s in self.search(term, subject, open_only=True, crn=crn))


# --------------------------------------------------------------------------- parsing

def _cell(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return str(v).strip()


def _int(v):
    try:
        return int(float(_cell(v)))
    except ValueError:
        return None


def parse_sections(html: str) -> list:
    """Turn a Timetable results page into a list of section dicts."""
    # keep_default_na=False: VT writes "N/A" for unassigned instructors, which pandas
    # would otherwise turn into NaN.
    try:
        tables = pd.read_html(io.StringIO(html), header=None, keep_default_na=False, flavor="lxml")
    except Exception as e:  # no <table> at all, an empty body, or HTML lxml can't read
        raise TimetableError(f"no results table in the response ({type(e).__name__}: {e})") from e
    table = next((t for t in tables if t.shape[1] >= 12 and "CRN" in _cell(t.iloc[0, 0])), None)
    if table is None:
        raise TimetableError("results table not found (page layout may have changed)")

    sections = []
    for _, row in table.iloc[1:].iterrows():
        cells = [_cell(v) for v in row.tolist()]
        meeting = " ".join(x for x in (cells[8], cells[9], cells[10], cells[11]) if x)
        if cells[0].isdigit():
            sections.append({
                "crn": cells[0],
                "course": cells[1],
                "title": cells[2],
                "schedule_type": cells[3],
                "modality": cells[4],
                "credits": cells[5],
                "capacity": _int(cells[6]),
                "instructor": cells[7],
                "meetings": meeting,
            })
        elif "Additional Times" in cells[4] and sections:
            sections[-1]["meetings"] += " | " + meeting
    return sections


# --------------------------------------------------------------------------- sweep

def check_subject(tt: Timetable, conn, term: str, subject: str, run_id: int,
                  refresh_catalog: bool):
    """Check one subject, record what changed, and log the check.

    Returns the change counts and the CRNs that went from full to open.
    """
    # Both requests come first, so a failed request writes nothing for this subject.
    catalog = tt.search(term, subject, open_only=False) if refresh_catalog else None
    open_rows = tt.search(term, subject, open_only=True)
    if not open_rows and (db.last_open_count(conn, term, subject) or 0) > 0:
        # A sudden empty list during a rush would flip every section full, then open again
        # next sweep, alerting every watcher. Ask once more before believing it.
        log.warning("%s: open list came back empty; asking once more", subject)
        open_rows = tt.search(term, subject, open_only=True)

    ts = db.now_iso()
    prev_ts = db.last_ok_check(conn, term, subject)  # the real change happened after this
    for s in catalog or []:
        db.upsert_section(conn, term, s, ts, from_catalog=True)
    open_caps = {}
    for s in open_rows:
        db.upsert_section(conn, term, s, ts)
        open_caps[s["crn"]] = s["capacity"]

    known = db.crns_for_subject(conn, term, subject)
    changes = Counter()
    opened = []
    if catalog is not None:
        listed = {s["crn"] for s in catalog} | set(open_caps)
        gone = {crn: cap for crn, cap in known.items() if crn not in listed}
        gone = _confirm_removals(conn, term, subject, gone, known, catalog)
        for crn in db.mark_removed(conn, term, gone, ts, prev_ts, run_id):
            del known[crn]
            changes["removed"] += 1

    for crn, cap in known.items():
        change = db.record_if_changed(conn, term, crn, crn in open_caps, open_caps.get(crn, cap),
                                      ts, prev_ts, run_id)
        if change:
            changes[change] += 1
        if change == "opened":
            opened.append(crn)

    db.record_observation(conn, run_id, term, subject, ts, ok=True, open_crns=set(open_caps),
                          n_listed=None if catalog is None else len(catalog))
    conn.commit()
    log.info("%-5s %3d sections, %3d open%s", subject, len(known), len(open_caps), _summary(changes))
    return changes, opened


def _confirm_removals(conn, term: str, subject: str, gone: dict, known: dict, catalog: list) -> dict:
    """Sections the full list left out, minus any that need a second look.

    A normal refresh drops a few cancelled sections, and those are removed right away. If
    the list came back empty, or is missing at least 5 sections and over half the subject,
    it may be a bad page, so a section is removed only if the refresh before also left it out.
    """
    suspicious = gone and (not catalog or (len(gone) >= 5 and 2 * len(gone) > len(known)))
    if not suspicious:
        return gone
    before = db.last_catalog_check(conn, term, subject)
    seen = db.catalog_last_seen(conn, term, gone)
    confirmed = {crn: cap for crn, cap in gone.items() if before and seen.get(crn, before) < before}
    if len(confirmed) < len(gone):
        log.warning("%s: full list is missing %d of %d known sections; removing %d now and the "
                    "rest only if the next refresh agrees", subject, len(gone), len(known), len(confirmed))
    return confirmed


def _summary(changes: Counter) -> str:
    return "  (" + ", ".join(f"{k} {n}" for k, n in sorted(changes.items())) + ")" if changes else ""


def _rollback(conn) -> None:
    try:
        conn.rollback()
    except Exception:  # nothing more to undo; the next write reports the real problem
        pass


def _log_failed_check(conn, run_id: int, term: str, subject: str, error: Exception) -> None:
    """Undo a failed check's partial writes and log it as failed, without raising."""
    _rollback(conn)
    try:
        db.record_observation(conn, run_id, term, subject, db.now_iso(), ok=False,
                              error=f"{type(error).__name__}: {error}"[:300])
        conn.commit()
    except Exception:
        log.exception("%s: could not log the failed check", subject)
        _rollback(conn)


def sweep(tt: Timetable, conn, term: str, subjects: list, refresh_catalog: bool, on_opened=None) -> dict:
    """Check every subject once. A subject that fails is logged and skipped.

    on_opened(term, subject, crns) is called right after a subject's check is saved, with the CRNs
    that went from full to open, so an alert never waits for the rest of the sweep.
    """
    run_id = conn.execute("INSERT INTO runs (term, started) VALUES (?, ?)", (term, db.now_iso())).lastrowid
    conn.commit()
    ok = failed = consecutive_fail = 0
    changes = Counter()
    blocked = None

    for subject in subjects:
        try:
            subject_changes, opened = check_subject(tt, conn, term, subject, run_id, refresh_catalog)
            changes += subject_changes
        except TimetableBlocked as e:  # VT says stop: end the sweep now
            failed += 1
            log.error("%s: VT answered %s; ending this sweep", subject, e)
            _log_failed_check(conn, run_id, term, subject, e)
            blocked = e
            break
        except Exception as e:  # one bad subject or page must never stop the scraper
            failed += 1
            consecutive_fail += 1
            if isinstance(e, TimetableError):
                log.warning("%s: skipped (%s)", subject, e)
            else:
                log.exception("%s: skipped after an unexpected error", subject)
            _log_failed_check(conn, run_id, term, subject, e)
            if consecutive_fail >= 5:
                log.error("5 subjects failed in a row; ending this sweep early")
                break
            continue
        consecutive_fail = 0
        ok += 1
        if on_opened:  # new openings, plus earlier ones whose re-check or send failed and that are still open
            opened += [crn for crn in db.retry_crns(conn, term, subject) if crn not in opened]
        if opened and on_opened:
            try:
                on_opened(term, subject, opened)
            except TimetableBlocked as e:  # VT said stop during a re-check
                log.error("%s: VT answered %s during an alert re-check; ending this sweep", subject, e)
                _rollback(conn)
                blocked = e
                break
            except Exception:
                log.exception("%s: alerting failed", subject)
                _rollback(conn)

    conn.execute(
        "UPDATE runs SET finished=?, subjects_ok=?, subjects_failed=?, changes=? WHERE id=?",
        (db.now_iso(), ok, failed, sum(changes.values()), run_id),
    )
    conn.commit()
    return {"ok": ok, "failed": failed, "changes": changes, "blocked": blocked}


def main() -> int:
    p = argparse.ArgumentParser(description="Record VT section open/full history.")
    p.add_argument("--term", required=True, help="TERMYEAR code, e.g. 202701 for Spring 2027")
    p.add_argument("--subjects", help="comma-separated subject codes (default: all)")
    p.add_argument("--once", action="store_true", help="run one sweep and exit")
    p.add_argument("--interval", type=float, default=10, help="minutes between sweep starts (min 5)")
    p.add_argument("--night-interval", type=float, default=60,
                   help="minutes between sweep starts from 1 to 6 a.m. Eastern (never below --interval)")
    p.add_argument("--delay", type=float, default=3, help="seconds between requests (min 2)")
    p.add_argument("--catalog-hours", type=float, default=6,
                   help="hours between full catalog refreshes (also catches full sections)")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    tt = Timetable(delay=max(args.delay, 2.0))
    conn = db.connect()
    try:
        lock = acquire_lock(conn)
    except AlreadyRunning as e:
        log.error("%s; only one scraper may use a database", e)
        return 2
    try:
        return _run(args, tt, conn)
    finally:
        lock.close()


def _run(args, tt, conn) -> int:
    # When running continuously, keep retrying, so a VT outage at startup (or a term
    # that isn't posted yet) doesn't end the process.
    while True:
        try:
            terms, subjects_by_term = tt.terms_and_subjects()
            term = args.term
            if term in subjects_by_term:
                break
            problem = f"term {term} is not on the Timetable; available: {terms}"
        except TimetableBlocked as e:
            alerts.notify_ops(f"Seatcast stopped: VT answered HTTP {e.status} to the search form. "
                              "Restart it by hand once you know why.")
            return 3
        except Exception as e:
            problem = f"could not load the Timetable search form ({e})"
        if args.once:
            log.error(problem)
            return 1
        log.error("%s; trying again in 10 minutes", problem)
        time.sleep(600)

    try:
        subjects = parse_subjects(args.subjects, subjects_by_term[term])
    except ValueError as e:
        log.error("%s", e)
        return 2
    log.info("term %s (%s), %d subjects", term, terms.get(term, "?"), len(subjects))

    push_on = False
    if os.environ.get("SEATCAST_VAPID_PRIVATE_KEY") and os.environ.get("SEATCAST_VAPID_SUBJECT"):
        try:
            import pywebpush  # noqa: F401  (checked once here, so a missing install can't fail every alert)
            push_on = True
        except ImportError:
            log.error("push alerts are off: pywebpush is not installed (pip install -r requirements.txt)")
            alerts.notify_ops("Seatcast alerts are off: pywebpush is not installed on the scraper's Python.")
    else:
        log.info("push alerts are off: SEATCAST_VAPID_PRIVATE_KEY or SEATCAST_VAPID_SUBJECT is not set")
    log.info("email alerts are %s", "on" if emails.configured() else "off: SMTP settings are not set")
    on_opened = alerts.Alerter(tt, conn).handle_opened if push_on or emails.configured() else None

    day_minutes = max(args.interval, 5)
    last_catalog = None
    blocked_before = False
    while True:
        started = datetime.now(timezone.utc)
        refresh = last_catalog is None or started - last_catalog >= timedelta(hours=args.catalog_hours)
        try:
            result = sweep(tt, conn, term, subjects, refresh_catalog=refresh, on_opened=on_opened)
        except Exception:  # e.g. the database is locked or the disk is full
            log.exception("sweep failed; trying again at the next interval")
            _rollback(conn)
            result = {"ok": 0, "failed": 0, "changes": Counter(), "blocked": None}
        if refresh and result["ok"]:
            last_catalog = started
        minutes = (datetime.now(timezone.utc) - started).total_seconds() / 60
        log.info("sweep done in %.1f min: %d subjects ok, %d failed%s",
                 minutes, result["ok"], result["failed"], _summary(result["changes"]))
        e = result["blocked"]
        if e is not None:
            if args.once or blocked_before:
                twice = " twice in a row" if blocked_before else ""
                alerts.notify_ops(f"Seatcast stopped: VT answered HTTP {e.status}{twice}. "
                                  "Restart it by hand once you know why.")
                return 3
            pause = block_wait(e)
            alerts.notify_ops(f"Seatcast paused: VT answered HTTP {e.status}. "
                              f"Next sweep in {pause / 60:.0f} minutes.")
            blocked_before = True
            time.sleep(pause)
            continue
        blocked_before = False
        if result["ok"]:
            alerts.ping_heartbeat()
        try:
            alerts.purge_emails(conn)
        except Exception as e:  # housekeeping must never stop the scraper; it runs again next sweep
            log.warning("could not clear old email addresses: %s", type(e).__name__)
            _rollback(conn)
        if args.once:
            return 0 if result["ok"] else 1
        interval = sweep_interval(started, day_minutes, args.night_interval)
        wait = max((started + interval - datetime.now(timezone.utc)).total_seconds(), 60)
        while wait > 0:  # naps, so Healthchecks.io hears from us during long night waits
            nap = min(wait, NAP_SECONDS)
            time.sleep(nap)
            wait -= nap
            if result["ok"]:
                alerts.ping_heartbeat()


if __name__ == "__main__":
    sys.exit(main())
