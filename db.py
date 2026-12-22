"""SQLite storage for Seatcast.

Tables
  sections      one row per (term, crn): what the section is, and whether the Timetable still lists it
  snapshots     one row each time a section's status (open, full or removed) or capacity changes
  observations  one row per subject per sweep: when it was checked, whether the check worked, and
                which CRNs were open (the list is stored only when it changed)
  runs          one row per scrape sweep, for monitoring

Reading the history
  A snapshot's ts is the first check that saw the new status, and prev_ts is the successful check
  before it, so the real change happened between prev_ts and ts. Failed checks and downtime show up
  as ok=0 rows or missing rows in observations, never as "no change".
  A "full" snapshot followed by "removed" at the next catalog refresh means the section was dropped
  from the Timetable, not that it filled.

Usage
  python db.py history 13270                   # status changes for one CRN
  python db.py stats                           # quick totals
  python db.py backup ~/seatcast-backups       # safe copy, fine while the scraper runs

Set SEATCAST_DB to keep the database somewhere else (for example outside a synced folder).
"""

import os
import secrets
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# HOKIESEATS_DB is an older name for the same setting.
DB_PATH = Path(os.environ.get("SEATCAST_DB") or os.environ.get("HOKIESEATS_DB")
               or Path(__file__).with_name("seatcast.db")).expanduser()

EASTERN = ZoneInfo("America/New_York")  # VT's local time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sections (
    term          TEXT NOT NULL,
    crn           TEXT NOT NULL,
    course        TEXT,
    title         TEXT,
    schedule_type TEXT,
    modality      TEXT,
    credits       TEXT,
    capacity      INTEGER,
    instructor    TEXT,
    meetings      TEXT,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    last_catalog_seen TEXT,          -- last catalog refresh that listed it
    removed_at    TEXT,              -- when a catalog refresh stopped listing it (NULL while listed)
    PRIMARY KEY (term, crn)
);

CREATE TABLE IF NOT EXISTS snapshots (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    term      TEXT NOT NULL,
    crn       TEXT NOT NULL,
    ts        TEXT NOT NULL,         -- first check that saw this status
    is_open   INTEGER NOT NULL,      -- 1 only when open
    capacity  INTEGER,
    status    TEXT,                  -- 'open', 'full' or 'removed'
    prev_ts   TEXT,                  -- the successful check of this subject before ts
    run_id    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_snapshots_crn ON snapshots (term, crn, ts);

CREATE TABLE IF NOT EXISTS observations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     INTEGER NOT NULL,
    term       TEXT NOT NULL,
    subject    TEXT NOT NULL,
    ts         TEXT NOT NULL,
    ok         INTEGER NOT NULL,
    n_listed   INTEGER,              -- sections in the full list (catalog refreshes only)
    n_open     INTEGER,
    open_crns  TEXT,                 -- space-separated; stored only when the open set changed
    error      TEXT
);
CREATE INDEX IF NOT EXISTS idx_observations_subject ON observations (term, subject, id);
CREATE INDEX IF NOT EXISTS idx_observations_lists ON observations (term, subject, id)
    WHERE open_crns IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_observations_ok ON observations (term, subject, ts) WHERE ok = 1;
CREATE INDEX IF NOT EXISTS idx_observations_ok_ts ON observations (term, ts) WHERE ok = 1;

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    term        TEXT NOT NULL,
    started     TEXT NOT NULL,
    finished    TEXT,
    subjects_ok INTEGER DEFAULT 0,
    subjects_failed INTEGER DEFAULT 0,
    changes     INTEGER DEFAULT 0
);

-- Seat alerts: no accounts or names. A row is one browser's push subscription, or one confirmed email
-- address: endpoint 'mailto:<address>' with empty keys, so watches work the same for both.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint TEXT NOT NULL UNIQUE,  -- the push service URL the browser gave us
    p256dh   TEXT NOT NULL,         -- the browser's public key
    auth     TEXT NOT NULL,         -- the browser's auth secret
    created  TEXT NOT NULL,
    gone_at  TEXT                   -- set when the push service answers 404 or 410
);

CREATE TABLE IF NOT EXISTS watches (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    term            TEXT NOT NULL,
    crn             TEXT NOT NULL,
    subscription_id INTEGER NOT NULL,
    created         TEXT NOT NULL,
    expires_at      TEXT NOT NULL,  -- end of the term's last day to add (Eastern), stored in UTC
    ended_at        TEXT            -- set when the watcher stops it or the subscription is gone
);
CREATE INDEX IF NOT EXISTS idx_watches_crn ON watches (term, crn);

CREATE TABLE IF NOT EXISTS alerts_sent (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id  INTEGER NOT NULL,
    term      TEXT NOT NULL,
    crn       TEXT NOT NULL,
    opened_ts TEXT NOT NULL,        -- ts of the 'open' snapshot that set it off
    ts        TEXT NOT NULL,        -- when it was handled
    outcome   TEXT NOT NULL,        -- 'sent', 'not_open', 'check_failed', 'send_failed' or 'gone'
    attempts  INTEGER NOT NULL DEFAULT 1,  -- a failed re-check or send is retried, up to ALERT_ATTEMPTS
    UNIQUE (watch_id, opened_ts)
);

-- Each browser that confirmed an email address holds its own key; only the hash is kept.
CREATE TABLE IF NOT EXISTS email_keys (
    key_hash        TEXT PRIMARY KEY,
    subscription_id INTEGER NOT NULL,
    created         TEXT NOT NULL
);

-- Confirmation codes sent in the last day. Hashes only: an address is stored once it's confirmed.
CREATE TABLE IF NOT EXISTS email_codes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    addr_hash  TEXT NOT NULL,        -- the address as typed: the code works for it alone
    cap_hash   TEXT NOT NULL,        -- its canonical form, shared by its aliases: what the limits count
    code_hash  TEXT NOT NULL,
    sent_at    TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    tries      INTEGER NOT NULL DEFAULT 0,
    used_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_email_codes_addr ON email_codes (addr_hash, id);

-- Course grade history from VT's University Data Commons, loaded by `python grades.py import <csv>`.
-- One row per section per term; letter columns are percents of graded students.
CREATE TABLE IF NOT EXISTS grades (
    term        TEXT NOT NULL,      -- sort key YYYYMM: 202409 is Fall 2024
    term_label  TEXT NOT NULL,      -- "Fall 2024"
    course      TEXT NOT NULL,      -- "CMDA-2006", like sections.course
    title       TEXT,
    crn         TEXT NOT NULL,
    instructor  TEXT,
    gpa         REAL,
    a REAL, a_minus REAL, b_plus REAL, b REAL, b_minus REAL, c_plus REAL, c REAL, c_minus REAL,
    d_plus REAL, d REAL, d_minus REAL, f REAL,
    withdrawals INTEGER,
    graded      INTEGER,            -- graded students
    loaded_at   TEXT NOT NULL,
    PRIMARY KEY (term, crn)
);
CREATE INDEX IF NOT EXISTS idx_grades_course ON grades (course, term);
"""

# Columns added after the first version, so an older database file gets them too.
_ADDED_COLUMNS = {
    "sections": {"last_catalog_seen": "TEXT", "removed_at": "TEXT"},
    "snapshots": {"status": "TEXT", "prev_ts": "TEXT", "run_id": "INTEGER"},
    "push_subscriptions": {"key_hash": "TEXT",  # SHA-256 of the website's device key (never the key)
                           "stop_token": "TEXT",  # email only: goes in stop links, can only stop alerts
                           "contact_id": "INTEGER"},  # push only: the email contact this browser also uses
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_iso(dt: datetime) -> str:
    """An aware datetime in the now_iso() format: UTC, to the second."""
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def connect(path=None, migrate=True) -> sqlite3.Connection:
    """Open the database. migrate=False only opens it, for the website's per-request connections:
    the schema and migrations run once, when the site starts."""
    conn = sqlite3.connect(path or DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")  # readers (db.py, backups, a website) don't block the scraper
    conn.execute("PRAGMA secure_delete=ON")  # a forgotten email address is overwritten, not just unlinked
    if migrate:
        conn.executescript(SCHEMA)
        _migrate(conn)
    return conn


def _migrate(conn) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute("UPDATE snapshots SET status = CASE is_open WHEN 1 THEN 'open' ELSE 'full' END "
                 "WHERE status IS NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_push_key ON push_subscriptions (key_hash) "
                 "WHERE key_hash IS NOT NULL")
    conn.commit()


# --------------------------------------------------------------------------- sections

def upsert_section(conn, term: str, s: dict, ts: str, from_catalog: bool = False) -> None:
    """Insert or update a section seen at ts. Seeing a removed section again re-lists it."""
    conn.execute(
        """
        INSERT INTO sections (term, crn, course, title, schedule_type, modality, credits, capacity,
                              instructor, meetings, first_seen, last_seen, last_catalog_seen, removed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
        ON CONFLICT (term, crn) DO UPDATE SET
            course=excluded.course, title=excluded.title,
            schedule_type=excluded.schedule_type, modality=excluded.modality,
            credits=excluded.credits, capacity=excluded.capacity,
            instructor=excluded.instructor, meetings=excluded.meetings,
            last_seen=excluded.last_seen,
            last_catalog_seen=COALESCE(excluded.last_catalog_seen, last_catalog_seen),
            removed_at=NULL
        """,
        (term, s["crn"], s["course"], s["title"], s["schedule_type"], s["modality"],
         s["credits"], s["capacity"], s["instructor"], s["meetings"], ts, ts,
         ts if from_catalog else None),
    )


def crns_for_subject(conn, term: str, subject: str) -> dict:
    """CRN -> capacity for every section of a subject (e.g. 'CMDA') that the Timetable still lists."""
    rows = conn.execute(
        "SELECT crn, capacity FROM sections WHERE term=? AND course LIKE ? AND removed_at IS NULL",
        (term, f"{subject}-%"),
    )
    return {r["crn"]: r["capacity"] for r in rows}


def catalog_last_seen(conn, term: str, crns) -> dict:
    """CRN -> when a catalog refresh last listed it (its first sighting if never)."""
    crns = list(crns)
    if not crns:
        return {}
    marks = ",".join("?" * len(crns))
    rows = conn.execute(
        f"SELECT crn, COALESCE(last_catalog_seen, first_seen) AS seen FROM sections "
        f"WHERE term=? AND crn IN ({marks})",
        (term, *crns),
    )
    return {r["crn"]: r["seen"] for r in rows}


def mark_removed(conn, term: str, crns: dict, ts: str, prev_ts=None, run_id=None) -> list:
    """Mark sections (CRN -> capacity) that a catalog refresh no longer lists. Returns their CRNs."""
    for crn, capacity in crns.items():
        conn.execute("UPDATE sections SET removed_at=? WHERE term=? AND crn=?", (ts, term, crn))
        _insert_snapshot(conn, term, crn, ts, "removed", capacity, prev_ts, run_id)
    return list(crns)


# --------------------------------------------------------------------------- snapshots

def last_status(conn, term: str, crn: str):
    return conn.execute(
        "SELECT status, is_open, capacity, ts, prev_ts FROM snapshots WHERE term=? AND crn=? "
        "ORDER BY id DESC LIMIT 1",
        (term, crn),
    ).fetchone()


def _insert_snapshot(conn, term, crn, ts, status, capacity, prev_ts, run_id) -> None:
    conn.execute(
        "INSERT INTO snapshots (term, crn, ts, is_open, capacity, status, prev_ts, run_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (term, crn, ts, int(status == "open"), capacity, status, prev_ts, run_id),
    )


def record_if_changed(conn, term: str, crn: str, is_open: bool, capacity, ts: str,
                      prev_ts=None, run_id=None):
    """Insert a snapshot only when the status or capacity changed.

    Returns what changed ('new', 'opened', 'filled', 'capacity', or 'relisted' for a removed
    section that is listed again), or None. 'opened' is the full-to-open flip alerts fire on.
    """
    status = "open" if is_open else "full"
    prev = last_status(conn, term, crn)
    if prev is None:
        change = "new"
    else:
        before = prev["status"] or ("open" if prev["is_open"] else "full")
        if before == status and prev["capacity"] == capacity:
            return None
        if before == "removed":
            change = "relisted"
        elif before == status:
            change = "capacity"
        elif status == "open":
            change = "opened"
        else:
            change = "filled"
    _insert_snapshot(conn, term, crn, ts, status, capacity, prev_ts, run_id)
    return change


def section(conn, term: str, crn: str):
    return conn.execute("SELECT * FROM sections WHERE term=? AND crn=?", (term, crn)).fetchone()


# --------------------------------------------------------------------------- alerts

def upsert_subscription(conn, endpoint: str, p256dh: str, auth: str, created: str) -> int:
    """Save a browser's push subscription. An endpoint seen before keeps its id and comes back."""
    conn.execute(
        "INSERT INTO push_subscriptions (endpoint, p256dh, auth, created) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth, gone_at=NULL",
        (endpoint, p256dh, auth, created),
    )
    return conn.execute("SELECT id FROM push_subscriptions WHERE endpoint=?", (endpoint,)).fetchone()["id"]


def subscription(conn, subscription_id: int):
    return conn.execute("SELECT * FROM push_subscriptions WHERE id=?", (subscription_id,)).fetchone()


def set_device_key(conn, subscription_id: int, key_hash: str) -> None:
    """Store the hash of the website's device key for this subscription, replacing any older one."""
    conn.execute("UPDATE push_subscriptions SET key_hash=? WHERE id=?", (key_hash, subscription_id))


def subscription_by_key(conn, key_hash: str):
    """The subscription with this device key hash, unless the push service or the student ended it."""
    return conn.execute("SELECT * FROM push_subscriptions WHERE key_hash=? AND gone_at IS NULL",
                        (key_hash,)).fetchone()


def mark_subscription_gone(conn, subscription_id: int, ts: str) -> int:
    """The push service forgot this browser: mark it gone and end its watches. Returns how many."""
    conn.execute("UPDATE push_subscriptions SET gone_at=? WHERE id=?", (ts, subscription_id))
    return conn.execute("UPDATE watches SET ended_at=? WHERE subscription_id=? AND ended_at IS NULL",
                        (ts, subscription_id)).rowcount


MAILTO = "mailto:"
CODE_TRIES = 5


def is_email(sub) -> bool:
    """Whether this subscription (or due watch) row is an email address, not a browser."""
    return sub["endpoint"].startswith(MAILTO)


def email_address(sub):
    return sub["endpoint"][len(MAILTO):] if is_email(sub) else None


def link_contact(conn, subscription_id: int, contact_id) -> None:
    """Remember which email contact a push subscription belongs with (None: not any)."""
    conn.execute("UPDATE push_subscriptions SET contact_id=? WHERE id=?", (contact_id, subscription_id))


def linked_subscriptions(conn, subs) -> list:
    """These subscriptions, plus their email contact and every push device linked to it."""
    found = {s["id"]: s for s in subs}
    for cid in {s["id"] if is_email(s) else s["contact_id"] for s in subs} - {None}:
        for r in conn.execute("SELECT * FROM push_subscriptions WHERE gone_at IS NULL AND (id=? OR contact_id=?)",
                              (cid, cid)):
            found[r["id"]] = r
    return list(found.values())


def email_subscription(conn, email: str, ts: str) -> int:
    """The contact for a confirmed address (already lower-cased by emails.valid), made if it's new."""
    conn.execute(
        "INSERT INTO push_subscriptions (endpoint, p256dh, auth, created, stop_token) VALUES (?, '', '', ?, ?) "
        "ON CONFLICT (endpoint) DO UPDATE SET created=excluded.created",
        (MAILTO + email, ts, secrets.token_urlsafe(24)),
    )
    return conn.execute("SELECT id FROM push_subscriptions WHERE endpoint=?", (MAILTO + email,)).fetchone()["id"]


def add_email_key(conn, subscription_id: int, key_hash: str, ts: str) -> None:
    conn.execute("INSERT INTO email_keys (key_hash, subscription_id, created) VALUES (?, ?, ?)",
                 (key_hash, subscription_id, ts))


def subscription_by_email_key(conn, key_hash: str):
    return conn.execute("SELECT p.* FROM push_subscriptions p JOIN email_keys k ON k.subscription_id = p.id "
                        "WHERE k.key_hash=? AND p.gone_at IS NULL", (key_hash,)).fetchone()


def subscription_by_stop_token(conn, token: str):
    return conn.execute("SELECT * FROM push_subscriptions WHERE stop_token=? AND gone_at IS NULL",
                        (token,)).fetchone()


def forget_email(conn, subscription_id: int, ts: str) -> None:
    """Delete an email contact's address, keys and stop token, and end its watches.
    Linked push devices keep theirs."""
    sub = subscription(conn, subscription_id)
    if sub is None or not is_email(sub):
        return
    mark_subscription_gone(conn, subscription_id, ts)
    conn.execute("UPDATE push_subscriptions SET endpoint='email-removed:' || id, stop_token=NULL WHERE id=?",
                 (subscription_id,))
    conn.execute("DELETE FROM email_keys WHERE subscription_id=?", (subscription_id,))
    conn.execute("UPDATE push_subscriptions SET contact_id=NULL WHERE contact_id=?", (subscription_id,))


def purge_emails(conn, now: str, created_before: str, codes_before: str) -> int:
    """Forget addresses whose last watch has expired, and ones confirmed before created_before that
    never watched anything. Also drop codes sent before codes_before. Returns how many addresses went."""
    rows = conn.execute(
        """
        SELECT p.id FROM push_subscriptions p
        LEFT JOIN (SELECT subscription_id, MAX(expires_at) AS last FROM watches GROUP BY subscription_id) w
            ON w.subscription_id = p.id
        WHERE p.endpoint LIKE 'mailto:%' AND p.created < ? AND (w.last IS NULL OR w.last <= ?)
           OR p.endpoint LIKE 'mailto:%' AND w.last <= ? AND p.created <= w.last
        """, (created_before, now, now)).fetchall()
    for r in rows:
        forget_email(conn, r["id"], now)
    conn.execute("DELETE FROM email_codes WHERE sent_at < ?", (codes_before,))
    return len(rows)


def add_email_code(conn, addr_hash: str, code_hash: str, sent_at: str, expires_at: str, cap_hash=None) -> int:
    return conn.execute("INSERT INTO email_codes (addr_hash, cap_hash, code_hash, sent_at, expires_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (addr_hash, cap_hash or addr_hash, code_hash, sent_at, expires_at)).lastrowid


def void_email_code(conn, code_id: int) -> None:
    """The code couldn't be sent: no address matches it anymore, but it still counts toward the limits."""
    conn.execute("UPDATE email_codes SET addr_hash='' WHERE id=?", (code_id,))


def try_email_code(conn, addr_hash: str, code_hash: str, now: str) -> bool:
    """Whether this is the address's newest code, unused and in time. Every call uses up one of its tries."""
    r = conn.execute("SELECT * FROM email_codes WHERE addr_hash=? ORDER BY id DESC LIMIT 1", (addr_hash,)).fetchone()
    if r is None or conn.execute(
            "UPDATE email_codes SET tries = tries + 1 WHERE id=? AND used_at IS NULL AND expires_at > ? AND tries < ?",
            (r["id"], now, CODE_TRIES)).rowcount == 0:
        return False
    if not secrets.compare_digest(r["code_hash"], code_hash):
        return False
    return conn.execute("UPDATE email_codes SET used_at=? WHERE id=? AND used_at IS NULL",
                        (now, r["id"])).rowcount > 0


def count_email_codes(conn, since: str, cap_hash=None) -> int:
    """How many codes were asked for since then, for one mailbox or for all."""
    return conn.execute("SELECT COUNT(*) FROM email_codes WHERE sent_at > ? AND (? IS NULL OR cap_hash = ?)",
                        (since, cap_hash, cap_hash)).fetchone()[0]


def insert_watch(conn, term: str, crn: str, subscription_id: int, created: str, expires_at: str) -> int:
    """Add a watch, or return the id of the same running (unended, unexpired) watch if there is one."""
    r = conn.execute("SELECT id FROM watches WHERE term=? AND crn=? AND subscription_id=? AND ended_at IS NULL "
                     "AND expires_at > ?", (term, crn, subscription_id, created)).fetchone()
    if r:
        return r["id"]
    return conn.execute(
        "INSERT INTO watches (term, crn, subscription_id, created, expires_at) VALUES (?, ?, ?, ?, ?)",
        (term, crn, subscription_id, created, expires_at),
    ).lastrowid


def end_watch(conn, watch_id: int, ts: str) -> bool:
    return conn.execute("UPDATE watches SET ended_at=? WHERE id=? AND ended_at IS NULL",
                        (ts, watch_id)).rowcount > 0


def watches(conn, active_at: str, term=None) -> list:
    """Watches that are running at active_at: not ended, not expired, and their device still there."""
    sql = ("SELECT w.* FROM watches w JOIN push_subscriptions p ON p.id = w.subscription_id "
           "WHERE w.ended_at IS NULL AND w.expires_at > ? AND p.gone_at IS NULL")
    args = [active_at]
    if term is not None:
        sql += " AND w.term=?"
        args.append(term)
    return conn.execute(sql + " ORDER BY w.id", args).fetchall()


def device_watches(conn, subscription_id: int, active_at: str) -> list:
    """One device's running watches, newest first, with the section's course, title, type, meetings,
    capacity, newest status, and removed_at if it's no longer listed."""
    return conn.execute(
        """
        SELECT w.*, s.course, s.title, s.schedule_type, s.meetings, s.capacity, s.removed_at,
            (SELECT status FROM snapshots n WHERE n.term = w.term AND n.crn = w.crn
             ORDER BY n.id DESC LIMIT 1) AS status
        FROM watches w LEFT JOIN sections s ON s.term = w.term AND s.crn = w.crn
        WHERE w.subscription_id = ? AND w.ended_at IS NULL AND w.expires_at > ?
        ORDER BY w.id DESC
        """,
        (subscription_id, active_at),
    ).fetchall()


ALERT_ATTEMPTS = 3  # tries per watch per opening when the re-check or the send fails


def due_watches(conn, term: str, crn: str, opened_ts: str, now: str, cooldown_since: str) -> list:
    """Watches on this CRN to alert for the opening at opened_ts, with their device's push keys.

    Active at now, not yet handled for this opening (a failed re-check or send doesn't count as
    handled), and not sent an alert after cooldown_since.
    """
    return conn.execute(
        """
        SELECT w.*, p.endpoint, p.p256dh, p.auth, p.stop_token
        FROM watches w JOIN push_subscriptions p ON p.id = w.subscription_id
        WHERE w.term=? AND w.crn=? AND w.ended_at IS NULL AND w.expires_at > ? AND p.gone_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM alerts_sent a WHERE a.watch_id = w.id AND a.opened_ts = ?
                          AND (a.outcome NOT IN ('check_failed', 'send_failed') OR a.attempts >= ?))
          AND NOT EXISTS (SELECT 1 FROM alerts_sent a WHERE a.watch_id = w.id AND a.outcome = 'sent'
                          AND a.ts > ?)
        ORDER BY w.id
        """,
        (term, crn, now, opened_ts, ALERT_ATTEMPTS, cooldown_since),
    ).fetchall()


def record_alert(conn, watch_id: int, term: str, crn: str, opened_ts: str, ts: str, outcome: str) -> bool:
    """Log how one watch's alert for one opening went. A retry replaces a failed re-check or send.

    False if that watch already has a final outcome for this opening.
    """
    return conn.execute(
        "INSERT INTO alerts_sent (watch_id, term, crn, opened_ts, ts, outcome) VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (watch_id, opened_ts) DO UPDATE SET ts=excluded.ts, outcome=excluded.outcome, "
        "attempts=alerts_sent.attempts + 1 "
        "WHERE alerts_sent.outcome IN ('check_failed', 'send_failed') AND alerts_sent.attempts < ?",
        (watch_id, term, crn, opened_ts, ts, outcome, ALERT_ATTEMPTS),
    ).rowcount > 0


def retry_crns(conn, term: str, subject: str) -> list:
    """CRNs of a subject that are still open and have a watch whose alert for this opening failed
    fewer than ALERT_ATTEMPTS times."""
    rows = conn.execute(
        """
        SELECT DISTINCT w.crn
        FROM watches w
        JOIN push_subscriptions p ON p.id = w.subscription_id
        JOIN sections sec ON sec.term = w.term AND sec.crn = w.crn
        JOIN snapshots s ON s.id = (SELECT MAX(id) FROM snapshots t WHERE t.term = w.term AND t.crn = w.crn)
        JOIN alerts_sent a ON a.watch_id = w.id AND a.opened_ts = s.ts
        WHERE w.term = ? AND sec.course LIKE ? AND w.ended_at IS NULL AND p.gone_at IS NULL
          AND s.status = 'open' AND a.outcome IN ('check_failed', 'send_failed') AND a.attempts < ?
        ORDER BY w.crn
        """,
        (term, f"{subject}-%", ALERT_ATTEMPTS),
    )
    return [r["crn"] for r in rows]


# --------------------------------------------------------------------------- observations

def last_ok_check(conn, term: str, subject: str):
    """When this subject was last checked successfully, or None."""
    r = conn.execute(
        "SELECT ts FROM observations WHERE term=? AND subject=? AND ok=1 ORDER BY id DESC LIMIT 1",
        (term, subject),
    ).fetchone()
    return r["ts"] if r else None


def last_open_count(conn, term: str, subject: str):
    """How many sections the newest successful check of this subject found open, or None."""
    r = conn.execute(
        "SELECT n_open FROM observations WHERE term=? AND subject=? AND ok=1 ORDER BY id DESC LIMIT 1",
        (term, subject),
    ).fetchone()
    return r["n_open"] if r else None


def last_catalog_check(conn, term: str, subject: str):
    """When this subject's full section list was last downloaded successfully, or None."""
    r = conn.execute(
        "SELECT ts FROM observations WHERE term=? AND subject=? AND ok=1 AND n_listed IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (term, subject),
    ).fetchone()
    return r["ts"] if r else None


def record_observation(conn, run_id: int, term: str, subject: str, ts: str, ok: bool,
                       open_crns=None, n_listed=None, error=None) -> None:
    """Log one check of one subject. The open CRN list is stored only when it changed."""
    stored = None
    if open_crns is not None:
        text = " ".join(sorted(open_crns))
        last = conn.execute(
            "SELECT open_crns FROM observations WHERE term=? AND subject=? AND open_crns IS NOT NULL "
            "ORDER BY id DESC LIMIT 1",
            (term, subject),
        ).fetchone()
        if last is None or last["open_crns"] != text:
            stored = text
    conn.execute(
        "INSERT INTO observations (run_id, term, subject, ts, ok, n_listed, n_open, open_crns, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, term, subject, ts, int(ok), n_listed,
         None if open_crns is None else len(open_crns), stored, error),
    )


# --------------------------------------------------------------------------- website

def _like(text: str) -> str:
    """Escape LIKE's wildcards so a student's % and _ match literally (use with ESCAPE '\\')."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# Sections with `status` (their newest snapshot) and `checked` (the newest ok check of their subject).
_SECTIONS = """
        SELECT s.*,
            (SELECT status FROM snapshots n WHERE n.term = s.term AND n.crn = s.crn
             ORDER BY n.id DESC LIMIT 1) AS status,
            (SELECT MAX(o.ts) FROM observations o WHERE o.term = s.term AND o.ok = 1
             AND o.subject = substr(s.course, 1, instr(s.course, '-') - 1)) AS checked
        FROM sections s
"""


def search_sections(conn, term: str, kind: str, value: str, limit: int = 60) -> list:
    """Listed sections matching a parsed search, by course then CRN, each with `status` (its newest
    snapshot) and `checked` (the newest ok check of its subject)."""
    where = {
        "crn": ("s.crn = ?", value),
        "course": ("s.course = ?", value),
        "subject": ("s.course LIKE ? ESCAPE '\\'", _like(value) + "-%"),
        "title": ("s.title LIKE ? ESCAPE '\\'", "%" + _like(value) + "%"),
    }[kind]
    return conn.execute(
        f"""{_SECTIONS}
        WHERE s.term = ? AND s.removed_at IS NULL AND {where[0]}
        ORDER BY s.course, s.crn LIMIT ?
        """,
        (term, where[1], limit),
    ).fetchall()


def sections_by_crn(conn, term: str, crns: list) -> dict:
    """CRN -> its section in search_sections' form, removed ones included, for the CRNs Seatcast has
    seen this term. One query for the whole list."""
    rows = conn.execute(
        f"""{_SECTIONS}
        WHERE s.term = ? AND s.crn IN ({",".join("?" * len(crns))})
        """,
        (term, *crns),
    )
    return {r["crn"]: r for r in rows}


def class_key(row) -> tuple:
    """What makes two sections the same class: special topics share a course code under different
    titles, and a lab can't stand in for a lecture."""
    return row["course"], row["title"], row["schedule_type"]


def open_siblings(conn, term: str, secs) -> dict:
    """Each section's CRN -> the other listed sections of its class that are open now, by CRN, in
    search_sections' form. One query for each course, however many of its sections are asked about."""
    opened = {course: [r for r in search_sections(conn, term, "course", course, limit=-1)  # -1: no limit
                       if r["status"] == "open" and (r["capacity"] or 0) > 0]
              for course in {s["course"] for s in secs}}
    return {s["crn"]: [r for r in opened[s["course"]] if r["crn"] != s["crn"] and class_key(r) == class_key(s)]
            for s in secs}


def open_class_counts(conn, term: str, rows) -> dict:
    """class_key -> how many of its sections are open, for every course in rows (classes with none
    are left out). One query for a whole page of search results."""
    courses = sorted({r["course"] for r in rows if r["course"]})
    counts = conn.execute(
        f"""
        SELECT s.course, s.title, s.schedule_type, COUNT(*) AS n
        FROM sections s
        WHERE s.term = ? AND s.removed_at IS NULL AND s.capacity > 0
          AND s.course IN ({",".join("?" * len(courses))})
          AND (SELECT status FROM snapshots n WHERE n.term = s.term AND n.crn = s.crn
               ORDER BY n.id DESC LIMIT 1) = 'open'
        GROUP BY s.course, s.title, s.schedule_type
        """,
        (term, *courses),
    )
    return {class_key(r): r["n"] for r in counts}


def section_snapshots(conn, term: str, crn: str):
    """(section row, its snapshots oldest first) for one CRN, removed sections included, or
    (None, []) when Seatcast has never seen it."""
    sec = conn.execute("SELECT * FROM sections WHERE term=? AND crn=?", (term, crn)).fetchone()
    if sec is None:
        return None, []
    snaps = conn.execute("SELECT ts, status, capacity, prev_ts FROM snapshots WHERE term=? AND crn=? "
                         "ORDER BY id", (term, crn)).fetchall()
    return sec, snaps


def newest_ok_check(conn, term: str):
    """The newest successful check of any subject in the term, or None."""
    return conn.execute("SELECT MAX(ts) AS ts FROM observations WHERE term=? AND ok=1",
                        (term,)).fetchone()["ts"]


def section_counts(conn, term: str) -> tuple[int, int]:
    """(open, tracked): listed sections with seats (capacity above 0), and how many of them
    have an open newest snapshot."""
    row = conn.execute(
        """
        SELECT COUNT(*) AS tracked, COALESCE(SUM(
            (SELECT status FROM snapshots n WHERE n.term = s.term AND n.crn = s.crn
             ORDER BY n.id DESC LIMIT 1) = 'open'), 0) AS open
        FROM sections s
        WHERE s.term = ? AND s.removed_at IS NULL AND s.capacity > 0
        """,
        (term,),
    ).fetchone()
    return row["open"], row["tracked"]


# --------------------------------------------------------------------------- command line

def backup(dest_dir: str) -> Path:
    """Copy the database into dest_dir with a timestamped name. Safe while the scraper runs.
    Email addresses are left out of the copy, so deleting one from the live file deletes it for good."""
    if not DB_PATH.exists():
        raise SystemExit(f"No database at {DB_PATH} yet.")
    folder = Path(dest_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"seatcast-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    src = sqlite3.connect(DB_PATH, timeout=30)
    out = sqlite3.connect(target)
    try:
        src.backup(out)
        _strip_emails(out)
    finally:
        out.close()
        src.close()
    return target


def _strip_emails(conn) -> None:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "email_keys" not in tables:
        return  # from before email alerts
    conn.execute("UPDATE push_subscriptions SET endpoint='email-removed:' || id, stop_token=NULL, gone_at=? "
                 "WHERE endpoint LIKE 'mailto:%'", (now_iso(),))
    conn.execute("DELETE FROM email_keys")
    conn.execute("DELETE FROM email_codes")
    conn.commit()
    conn.execute("VACUUM")  # rewrites the file, so nothing deleted is left in it


def _history(crn: str) -> None:
    conn = connect()
    sec = conn.execute("SELECT * FROM sections WHERE crn=? ORDER BY term DESC LIMIT 1", (crn,)).fetchone()
    if sec is None:
        print(f"No section with CRN {crn} yet.")
        return
    note = f", removed {sec['removed_at']}" if sec["removed_at"] else ""
    print(f"{sec['course']}  {sec['title']}  (CRN {crn}, term {sec['term']}, capacity {sec['capacity']}{note})")
    for r in conn.execute(
        "SELECT ts, status, capacity, prev_ts FROM snapshots WHERE term=? AND crn=? ORDER BY id",
        (sec["term"], crn),
    ):
        since = f"  (changed after {r['prev_ts']})" if r["prev_ts"] else ""
        print(f"  {r['ts']}  {(r['status'] or '?').upper():7}  cap={r['capacity']}{since}")


def _stats() -> None:
    conn = connect()
    q = lambda sql: conn.execute(sql).fetchone()[0]
    print("sections :", q("SELECT COUNT(*) FROM sections WHERE removed_at IS NULL"), "listed,",
          q("SELECT COUNT(*) FROM sections WHERE removed_at IS NOT NULL"), "removed")
    print("snapshots:", q("SELECT COUNT(*) FROM snapshots"))
    print("open now :", q("""SELECT COUNT(*) FROM snapshots s WHERE id = (
                             SELECT MAX(id) FROM snapshots t WHERE t.term=s.term AND t.crn=s.crn)
                             AND status='open'"""))
    print("checks   :", q("SELECT COUNT(*) FROM observations"), "subject checks,",
          q("SELECT COUNT(*) FROM observations WHERE ok=0"), "failed")
    print("devices  :", q("SELECT COUNT(*) FROM push_subscriptions WHERE gone_at IS NULL "
                             "AND endpoint NOT LIKE 'mailto:%'"), "with alerts on")
    print("emails   :", q("SELECT COUNT(*) FROM push_subscriptions WHERE endpoint LIKE 'mailto:%'"), "confirmed")
    print("watches  :", len(watches(conn, active_at=now_iso())), "active")
    print("alerts   :", q("SELECT COUNT(*) FROM alerts_sent WHERE outcome='sent'"), "sent")
    last = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        print(f"last run : {last['started']} ok={last['subjects_ok']} "
              f"failed={last['subjects_failed']} changes={last['changes']}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "history":
        _history(args[1])
    elif args == ["stats"]:
        _stats()
    elif len(args) == 2 and args[0] == "backup":
        print("saved", backup(args[1]))
    else:
        print(__doc__)
