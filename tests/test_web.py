"""Offline tests for the Seatcast website (web/). No network: temporary databases only.

Usage
  python test_web.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import base64
import contextlib
import hashlib
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import test_collection_fixes as base
from test_collection_fixes import TERM, db, raises

import warnings

# Starlette suggests a renamed client package; httpx still works, so keep it quiet.
warnings.filterwarnings("ignore", message=".*httpx.*deprecated.*")
from fastapi.testclient import TestClient  # noqa: E402

import web.app as app_mod  # noqa: E402  (the harness put CODE_DIR on sys.path)
from web import limits, search  # noqa: E402
import alerts  # noqa: E402
import py_vapid  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

NOW = datetime(2026, 12, 18, 15, 10, tzinfo=timezone.utc)
CHECK = "2026-12-18T15:00:00+00:00"


def section(crn, course, capacity=40, title="Integrated Quant Sci"):
    return dict(crn=crn, course=course, title=title, schedule_type="L", modality="Face-to-Face Instruction",
                credits="3", capacity=capacity, instructor="N/A", meetings="M W F 10:10AM-11:00AM")


def seed(conn, newest_check=CHECK, extra_full=0):
    """CMDA-2006: 13270 open (cap 40), 13273 full (cap 40), 13288 capacity 0, 13299 removed.
    extra_full adds that many more full CMDA sections. One ok observation for CMDA at newest_check."""
    ts = "2026-12-18T14:00:00+00:00"
    rows = [(section("13270", "CMDA-2006"), True), (section("13273", "CMDA-2006"), False),
            (section("13288", "CMDA-2006", capacity=0), False), (section("13299", "CMDA-2006"), False)]
    rows += [(section(str(20000 + i), f"CMDA-{3000 + i}"), False) for i in range(extra_full)]
    for s, is_open in rows:
        db.upsert_section(conn, TERM, s, ts, from_catalog=True)
        db.record_if_changed(conn, TERM, s["crn"], is_open, s["capacity"], ts)
    db.mark_removed(conn, TERM, {"13299": 40}, ts)
    db.record_observation(conn, 1, TERM, "CMDA", newest_check, True, open_crns=["13270"])
    conn.commit()


def make(now=NOW, rate_limit=False):
    """A fresh temporary database and a test client on it: (client, conn). Rate limits are off
    unless asked for, so tests can make many requests."""
    path = Path(tempfile.mkdtemp(prefix="seatcast-web-")) / "test.db"
    client = TestClient(app_mod.create_app(db_path=str(path), term=TERM, now=lambda: now, rate_limit=rate_limit))
    return client, db.connect(path)


def at(iso, conn_path):
    return TestClient(app_mod.create_app(db_path=conn_path, term=TERM, rate_limit=False,
                                         now=lambda: datetime.fromisoformat(iso)))


def db_path(conn):
    return conn.execute("PRAGMA database_list").fetchone()["file"]


# --------------------------------------------------------------------------- search and health

def test_parse_query_kinds():
    assert search.parse_query(" 13270 ") == ("crn", "13270")
    for q in ("CMDA 2006", "cmda2006", "cmda-2006"):
        assert search.parse_query(q) == ("course", "CMDA-2006"), q
    assert search.parse_query("cmda") == ("subject", "CMDA")
    assert search.parse_query("data science") == ("title", "DATA SCIENCE")


def test_parse_query_refuses_short_and_long():
    for q in ("", " ", "c", "ab" * 31, "zz"[:1]):
        raises(ValueError, search.parse_query, q)


def test_search_course_shows_status_and_hides_removed():
    client, conn = make()
    seed(conn)
    r = client.get("/api/search", params={"q": "CMDA 2006"})
    assert r.status_code == 200, r.text
    got = {s["crn"]: (s["status"], s["watchable"]) for s in r.json()["sections"]}
    assert got == {"13270": ("open", False), "13273": ("full", True), "13288": ("held", False)}, got
    first = r.json()["sections"][0]
    assert first["course"] == "CMDA 2006"
    assert first["checked"] == CHECK


def test_search_subject_and_crn():
    client, conn = make()
    seed(conn, extra_full=2)
    assert len(client.get("/api/search", params={"q": "cmda"}).json()["sections"]) == 5
    crns = [s["crn"] for s in client.get("/api/search", params={"q": "13273"}).json()["sections"]]
    assert crns == ["13273"]


def test_search_title_treats_wildcards_literally():
    client, conn = make()
    seed(conn)
    for q in ("%%%", "___", "'; drop table sections; --", "x" * 60, "data 🎓"):
        r = client.get("/api/search", params={"q": q})
        assert r.status_code in (200, 400), (q, r.status_code)
        if r.status_code == 200:
            assert r.json()["sections"] == [], q
    assert conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0] > 0


def test_search_too_short_is_400_with_message():
    client, _ = make()
    r = client.get("/api/search", params={"q": "c"})
    assert r.status_code == 400 and "5-digit CRN" in r.json()["error"]
    assert client.get("/api/search").status_code == 400


def test_stale_after_30_minutes():
    _, conn = make()
    seed(conn, newest_check="2026-12-18T15:00:00+00:00")
    path = db_path(conn)
    assert at("2026-12-18T15:29:00+00:00", path).get("/api/health").json()["stale"] is False
    assert at("2026-12-18T15:31:00+00:00", path).get("/api/health").json()["stale"] is True
    assert at("2026-12-18T15:31:00+00:00", path).get("/api/search", params={"q": "CMDA"}).json()["stale"] is True


def test_stale_when_never_checked():
    client, _ = make()
    h = client.get("/api/health").json()
    assert h["ok"] is True and h["newest_check"] is None and h["stale"] is True


def test_connect_without_migrate_runs_no_schema():
    path = Path(tempfile.mkdtemp(prefix="seatcast-web-")) / "fresh.db"
    conn = db.connect(path, migrate=False)
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0


# --------------------------------------------------------------------------- schema and search edge cases

def test_checked_is_per_subject():
    client, conn = make()
    seed(conn)
    db.upsert_section(conn, TERM, section("30001", "CS-2114", title="Software Design"), CHECK, from_catalog=True)
    db.record_if_changed(conn, TERM, "30001", False, 40, CHECK)
    db.record_observation(conn, 1, TERM, "CS", "2026-12-18T15:05:00+00:00", True, open_crns=[])
    db.record_observation(conn, 1, TERM, "CMDA", "2026-12-18T15:06:00+00:00", False, error="boom")
    conn.commit()
    got = {s["crn"]: s["checked"] for s in client.get("/api/search", params={"q": "13270"}).json()["sections"]}
    assert got == {"13270": CHECK}, got
    got = client.get("/api/search", params={"q": "CS 2114"}).json()["sections"][0]["checked"]
    assert got == "2026-12-18T15:05:00+00:00"
    assert client.get("/api/health").json()["newest_check"] == "2026-12-18T15:05:00+00:00"


def test_check_queries_use_an_index():
    _, conn = make()
    for sql, args in (("SELECT MAX(ts) FROM observations WHERE term=? AND ok=1", (TERM,)),
                      ("SELECT MAX(ts) FROM observations WHERE term=? AND ok=1 AND subject=?", (TERM, "CMDA"))):
        plan = " ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "USING COVERING INDEX idx_observations_ok" in plan, plan


def test_control_characters_are_refused():
    for q in ("\x00abc", "ab\x00c", "data\nscience"):
        raises(ValueError, search.parse_query, q)


def test_section_without_snapshot_is_not_watchable():
    client, conn = make()
    db.upsert_section(conn, TERM, section("13271", "CMDA-2006"), CHECK, from_catalog=True)
    conn.commit()
    s = client.get("/api/search", params={"q": "13271"}).json()["sections"][0]
    assert s["status"] == "unknown" and s["watchable"] is False


def test_requests_do_not_migrate_and_import_opens_nothing():
    calls = []
    real = db.connect
    db.connect = lambda path=None, migrate=True: calls.append(migrate) or real(path, migrate)
    try:
        client, conn = make()
        seed(conn)
        calls.clear()
        client.get("/api/search", params={"q": "CMDA"})
        client.get("/api/health")
    finally:
        db.connect = real
    assert calls and all(m is False for m in calls), calls
    import importlib
    importlib.reload(app_mod)
    assert app_mod._app is None


def test_search_orders_by_course_then_crn_and_limits():
    client, conn = make()
    seed(conn, extra_full=70)
    secs = client.get("/api/search", params={"q": "CMDA"}).json()["sections"]
    assert len(secs) == 60
    keys = [(s["course"], s["crn"]) for s in secs]
    assert keys == sorted(keys) and keys[0] == ("CMDA 2006", "13270")
    assert client.get("/api/search", params={"q": "x" * 500}).status_code == 400


# --------------------------------------------------------------------------- alerts on and off

def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def subscription_body(endpoint="https://fcm.googleapis.com/fcm/send/test"):
    """A real-shaped browser subscription: a fresh P-256 public point and a 16-byte auth secret."""
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": endpoint, "keys": {"p256dh": b64(point), "auth": b64(secrets.token_bytes(16))}}


SUB = subscription_body()


@contextlib.contextmanager
def vapid():
    """Set SEATCAST_VAPID_PRIVATE_KEY to a throwaway key for the block."""
    key = py_vapid.Vapid()
    key.generate_keys()
    os.environ["SEATCAST_VAPID_PRIVATE_KEY"] = b64(key.private_key.private_numbers().private_value.to_bytes(32, "big"))
    try:
        yield
    finally:
        os.environ.pop("SEATCAST_VAPID_PRIVATE_KEY", None)


def with_vapid(fn):
    def run():
        with vapid():
            fn()
    run.__name__ = fn.__name__
    return run


def turn_on(client, endpoint="https://fcm.googleapis.com/fcm/send/test"):
    r = client.post("/api/devices", json=subscription_body(endpoint))
    assert r.status_code == 201, r.text
    return r.json()["device_key"]


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@with_vapid
def test_turn_on_alerts_stores_hash_not_key():
    client, conn = make()
    r = client.post("/api/devices", json=SUB)
    assert r.status_code == 201, r.text
    key = r.json()["device_key"]
    assert len(key) == 43
    row = conn.execute("SELECT * FROM push_subscriptions").fetchone()
    assert row["key_hash"] == hashlib.sha256(key.encode()).hexdigest()
    assert key not in str(dict(row))


@with_vapid
def test_resubscribing_replaces_the_key():
    client, conn = make()
    k1 = client.post("/api/devices", json=SUB).json()["device_key"]
    k2 = client.post("/api/devices", json=SUB).json()["device_key"]
    assert k1 != k2
    assert client.delete("/api/devices/me", headers={"X-Device-Key": k1}).status_code == 401
    assert count(conn, "push_subscriptions") == 1
    assert client.delete("/api/devices/me", headers={"X-Device-Key": k2}).status_code == 204


@with_vapid
def test_bad_endpoints_and_keys_store_nothing():
    client, conn = make()
    for endpoint in ("http://fcm.googleapis.com/x", "https://169.254.169.254/x",
                     "https://fcm.googleapis.com.evil.example/x", "https://u:p@web.push.apple.com/x",
                     "https://web.push.apple.com:8443/x", "https://web.push.apple.com/" + "a" * 1000,
                     "https://evilnotify.windows.com/x", "https://web.push.apple.com:abc/x", "", 42):
        r = client.post("/api/devices", json={**SUB, "endpoint": endpoint})
        assert r.status_code == 400, (endpoint, r.status_code)
        assert "doesn't look right" in r.json()["error"]
    for keys in ({"p256dh": "AAAA", "auth": SUB["keys"]["auth"]},
                 {"p256dh": SUB["keys"]["p256dh"], "auth": b64(b"x" * 15)},
                 {"p256dh": "!!not base64!!", "auth": SUB["keys"]["auth"]},
                 {"p256dh": SUB["keys"]["p256dh"]}, None, "keys"):
        assert client.post("/api/devices", json={**SUB, "keys": keys}).status_code == 400, keys
    for body in ([], "x", {"keys": SUB["keys"]}):
        assert client.post("/api/devices", json=body).status_code == 400, body
    assert client.post("/api/devices", content=b"{not json", headers={"Content-Type": "application/json"}).status_code == 400
    assert count(conn, "push_subscriptions") == 0


def test_windows_subdomain_allowed():
    assert app_mod.valid_endpoint("https://wns2-bl2p.notify.windows.com/w/?token=x")
    assert app_mod.valid_endpoint("https://web.push.apple.com/QGx")
    assert not app_mod.valid_endpoint("https://notify.windows.com.evil.example/x")


@with_vapid
def test_turn_off_alerts_ends_watches():
    client, conn = make()
    key = client.post("/api/devices", json=SUB).json()["device_key"]
    sub_id = conn.execute("SELECT id FROM push_subscriptions").fetchone()[0]
    seed(conn)
    alerts.add_watch(conn, TERM, "13273", sub_id, now=NOW)
    assert client.delete("/api/devices/me", headers={"X-Device-Key": key}).status_code == 204
    assert db.watches(conn, db.to_iso(NOW)) == []
    r = client.delete("/api/devices/me", headers={"X-Device-Key": key})
    assert r.status_code == 401 and r.json()["error"] == "This device doesn't have alerts turned on."
    assert client.delete("/api/devices/me").status_code == 401


@with_vapid
def test_config_has_public_key():
    client, _ = make()
    c = client.get("/api/config").json()
    assert c["name"] == app_mod.SITE_NAME and c["term"] == TERM and c["last_day_to_add"] == "2027-01-25"
    assert len(base64.urlsafe_b64decode(c["vapid_public_key"] + "=")) == 65


def test_config_without_vapid_key_and_503():
    client, conn = make()
    assert client.get("/api/config").json()["vapid_public_key"] is None
    r = client.post("/api/devices", json=SUB)
    assert r.status_code == 503 and r.json()["error"] == "Alerts aren't set up on this server yet."
    assert count(conn, "push_subscriptions") == 0



# --------------------------------------------------------------------------- watches

def full_crns(conn):
    return [r[0] for r in conn.execute(
        "SELECT s.crn FROM sections s WHERE s.removed_at IS NULL AND s.capacity > 0 AND "
        "(SELECT status FROM snapshots n WHERE n.crn = s.crn ORDER BY id DESC LIMIT 1) = 'full' ORDER BY s.crn")]


@with_vapid
def test_watch_add_list_stop():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    w = client.post("/api/watches", json={"crn": "13273"}, headers=h)
    assert w.status_code == 201, w.text
    listed = client.get("/api/watches", headers=h).json()["watches"]
    assert [x["crn"] for x in listed] == ["13273"]
    assert listed[0]["course"] == "CMDA 2006" and listed[0]["status"] == "full"
    assert listed[0]["expires"] == "Jan 25, 2027" and listed[0]["id"] == w.json()["watch"]["id"]
    assert client.delete(f"/api/watches/{w.json()['watch']['id']}", headers=h).status_code == 204
    assert client.get("/api/watches", headers=h).json()["watches"] == []
    assert client.delete(f"/api/watches/{w.json()['watch']['id']}", headers=h).status_code == 404


@with_vapid
def test_watching_twice_keeps_one_watch():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    a = client.post("/api/watches", json={"crn": "13273"}, headers=h).json()["watch"]["id"]
    b = client.post("/api/watches", json={"crn": "13273"}, headers=h).json()["watch"]["id"]
    assert a == b and len(client.get("/api/watches", headers=h).json()["watches"]) == 1


@with_vapid
def test_watch_refusals_pass_through_alerts_messages():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    r = client.post("/api/watches", json={"crn": "13288"}, headers=h)   # capacity 0
    assert r.status_code == 400 and "has capacity 0" in r.json()["error"]
    r = client.post("/api/watches", json={"crn": "99999"}, headers=h)   # unknown
    assert r.status_code == 400 and "isn't in the term" in r.json()["error"]
    for body in ({"crn": "1327"}, {"crn": 13273}, {"crn": "CMDA"}, {}, [], None):
        r = client.post("/api/watches", json=body, headers=h)
        assert r.status_code == 400 and "5-digit CRN" in r.json()["error"], body
    assert count(conn, "watches") == 0


@with_vapid
def test_eleventh_watch_refused():
    client, conn = make()
    seed(conn, extra_full=11)
    h = {"X-Device-Key": turn_on(client)}
    crns = full_crns(conn)[:11]
    for crn in crns[:10]:
        assert client.post("/api/watches", json={"crn": crn}, headers=h).status_code == 201
    r = client.post("/api/watches", json={"crn": crns[10]}, headers=h)
    assert r.status_code == 400 and r.json()["error"] == "You can watch up to 10 sections at once. Stop one first."
    assert client.post("/api/watches", json={"crn": crns[0]}, headers=h).status_code == 201  # already watched


@with_vapid
def test_other_devices_watch_is_invisible():
    client, conn = make()
    seed(conn)
    a = {"X-Device-Key": turn_on(client, endpoint="https://fcm.googleapis.com/fcm/send/a")}
    b = {"X-Device-Key": turn_on(client, endpoint="https://fcm.googleapis.com/fcm/send/b")}
    wid = client.post("/api/watches", json={"crn": "13273"}, headers=a).json()["watch"]["id"]
    assert client.get("/api/watches", headers=b).json()["watches"] == []
    assert client.delete(f"/api/watches/{wid}", headers=b).status_code == 404
    assert client.delete(f"/api/watches/{wid}").status_code == 401
    assert client.get("/api/watches").status_code == 401
    assert client.post("/api/watches", json={"crn": "13273"}, headers={"X-Device-Key": "nope"}).status_code == 401
    assert len(client.get("/api/watches", headers=a).json()["watches"]) == 1



# --------------------------------------------------------------------------- subscription edge cases

def test_endpoints_with_whitespace_refused():
    for url in (" https://fcm.googleapis.com/x", "https://fcm.googleapis.com\t/x",
                "https://fcm.googleapis.com/x\r\nHost: evil", "https://fcm.googleapis.com/x "):
        assert not app_mod.valid_endpoint(url), repr(url)


@with_vapid
def test_keys_must_be_strict_base64url_point():
    client, conn = make()
    p, a = SUB["keys"]["p256dh"], SUB["keys"]["auth"]
    for keys in ({"p256dh": " " + p, "auth": a}, {"p256dh": p + "\n", "auth": a}, {"p256dh": p + "==", "auth": a},
                 {"p256dh": b64(b"\x05" + b"x" * 64), "auth": a}, {"p256dh": p, "auth": "+" + a[1:]}):
        assert client.post("/api/devices", json={**SUB, "keys": keys}).status_code == 400, keys
    assert count(conn, "push_subscriptions") == 0


def test_old_database_gets_key_hash_and_index():
    path = Path(tempfile.mkdtemp(prefix="seatcast-web-")) / "old.db"
    import sqlite3
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE push_subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT NOT NULL "
                "UNIQUE, p256dh TEXT NOT NULL, auth TEXT NOT NULL, created TEXT NOT NULL, gone_at TEXT)")
    old.execute("INSERT INTO push_subscriptions (endpoint, p256dh, auth, created) VALUES ('e', 'p', 'a', 't')")
    old.commit(); old.close()
    conn = db.connect(path)
    assert "key_hash" in {r["name"] for r in conn.execute("PRAGMA table_info(push_subscriptions)")}
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_push_key'").fetchone()


@with_vapid
def test_gone_device_can_turn_alerts_on_again():
    client, conn = make()
    seed(conn)
    k1 = turn_on(client)
    client.post("/api/watches", json={"crn": "13273"}, headers={"X-Device-Key": k1})
    client.delete("/api/devices/me", headers={"X-Device-Key": k1})
    k2 = turn_on(client)
    assert client.get("/api/watches", headers={"X-Device-Key": k2}).json()["watches"] == []



# --------------------------------------------------------------------------- limits and headers

class FakeMonotonic:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeRequest:
    def __init__(self, peer, forwarded=None):
        self.client = type("Client", (), {"host": peer})()
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}


def test_rate_limit_window():
    clock = FakeMonotonic()
    rl = limits.RateLimiter(3, clock=clock)
    assert [rl.allow("a") for _ in range(4)] == [True, True, True, False]
    clock.t += 30
    assert rl.allow("a") is False
    clock.t += 31
    assert rl.allow("a") is True and rl.allow("b") is True


def test_rate_limiter_forgets_idle_keys():
    clock = FakeMonotonic()
    rl = limits.RateLimiter(3, clock=clock)
    for i in range(100):
        rl.allow(f"k{i}")
    clock.t += 121
    rl.allow("new")
    assert len(rl._hits) == 1


@with_vapid
def test_thirty_first_turn_on_from_one_address_is_429():
    client, _ = make(rate_limit=True)
    codes = [client.post("/api/devices", json=SUB).status_code for _ in range(31)]
    assert codes[:30].count(429) == 0 and codes[30] == 429, codes
    r = client.post("/api/devices", json=SUB)
    assert r.json()["error"] == "Too many requests. Try again in a minute." and r.headers["retry-after"] == "60"
    assert client.get("/api/health").status_code == 200  # reads have their own, larger limit


def test_three_hundred_first_api_request_is_429():
    client, _ = make(rate_limit=True)
    codes = [client.get("/api/health").status_code for _ in range(301)]
    assert codes[:300].count(429) == 0 and codes[300] == 429


def test_forwarded_for_only_trusted_from_localhost():
    assert app_mod.client_address(FakeRequest("127.0.0.1", "1.2.3.4, 5.6.7.8")) == "5.6.7.8"
    assert app_mod.client_address(FakeRequest("9.9.9.9", "1.2.3.4")) == "9.9.9.9"
    assert app_mod.client_address(FakeRequest("127.0.0.1")) == "127.0.0.1"


def test_big_body_is_413():
    client, _ = make()
    r = client.post("/api/watches", content=b"x" * 5000, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"] == "That request is too large."
    def chunks():
        for _ in range(5):
            yield b"x" * 1000
    r = client.post("/api/devices", content=chunks(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_security_headers_everywhere():
    client, _ = make()
    for path in ("/api/health", "/", "/api/search?q=c", "/nope"):
        h = client.get(path).headers
        assert "default-src 'self'" in h["content-security-policy"], path
        assert "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff"
        assert h["referrer-policy"] == "no-referrer"



# --------------------------------------------------------------------------- watch edge cases

@with_vapid
def test_expired_unended_watch_does_not_block_a_new_one():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    wid = client.post("/api/watches", json={"crn": "13273"}, headers=h).json()["watch"]["id"]
    conn.execute("UPDATE watches SET expires_at='2026-12-01T00:00:00+00:00' WHERE id=?", (wid,))
    conn.commit()
    assert client.get("/api/watches", headers=h).json()["watches"] == []
    r = client.post("/api/watches", json={"crn": "13273"}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["watch"]["id"] != wid
    assert client.delete(f"/api/watches/{wid}", headers=h).status_code == 404


@with_vapid
def test_ended_and_expired_watches_do_not_count_toward_limit():
    client, conn = make()
    seed(conn, extra_full=11)
    h = {"X-Device-Key": turn_on(client)}
    crns = full_crns(conn)
    ids = [client.post("/api/watches", json={"crn": c}, headers=h).json()["watch"]["id"] for c in crns[:10]]
    client.delete(f"/api/watches/{ids[0]}", headers=h)
    conn.execute("UPDATE watches SET expires_at='2026-12-01T00:00:00+00:00' WHERE id=?", (ids[1],))
    conn.commit()
    assert client.post("/api/watches", json={"crn": crns[10]}, headers=h).status_code == 201
    assert len(client.get("/api/watches", headers=h).json()["watches"]) == 9


@with_vapid
def test_gone_key_is_401_everywhere():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    wid = client.post("/api/watches", json={"crn": "13273"}, headers=h).json()["watch"]["id"]
    client.delete("/api/devices/me", headers=h)
    assert client.get("/api/watches", headers=h).status_code == 401
    assert client.post("/api/watches", json={"crn": "13273"}, headers=h).status_code == 401
    assert client.delete(f"/api/watches/{wid}", headers=h).status_code == 401


@with_vapid
def test_odd_watch_ids_and_crns():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    for wid in ("abc", "-1", "99999999999999999999999", "1.5"):
        r = client.delete(f"/api/watches/{wid}", headers=h)
        assert r.status_code == 404 and r.json()["error"] == "No such watch on this device.", (wid, r.text)
    r = client.post("/api/watches", json={"crn": "١٢٣٤٥"}, headers=h)
    assert r.status_code == 400 and "5-digit CRN" in r.json()["error"]


@with_vapid
def test_watch_lists_when_section_row_is_gone():
    client, conn = make()
    seed(conn)
    h = {"X-Device-Key": turn_on(client)}
    client.post("/api/watches", json={"crn": "13273"}, headers=h)
    conn.execute("DELETE FROM sections WHERE crn='13273'")
    conn.commit()
    w = client.get("/api/watches", headers=h).json()["watches"][0]
    assert w["crn"] == "13273" and w["course"] == ""



# --------------------------------------------------------------------------- limit and error edge cases

def test_rate_limiter_caps_its_keys():
    clock = FakeMonotonic()
    rl = limits.RateLimiter(3, clock=clock, max_keys=100)
    for i in range(1000):
        clock.t += 0.001
        rl.allow(f"k{i}")
    assert len(rl._hits) <= 100


def test_ipv6_is_keyed_by_its_64():
    a = app_mod.client_address(FakeRequest("2001:db8:1:2:aaaa::1"))
    b = app_mod.client_address(FakeRequest("2001:db8:1:2:bbbb::9"))
    c = app_mod.client_address(FakeRequest("2001:db8:1:3::1"))
    assert a == b != c
    assert app_mod.client_address(FakeRequest("127.0.0.1", "2001:db8:1:2::5")) == a


def test_headers_on_429_413_and_crashes():
    client, _ = make(rate_limit=True)
    for _ in range(301):
        r = client.get("/api/health")
    assert r.status_code == 429 and r.headers["x-content-type-options"] == "nosniff"
    client, _ = make()
    r = client.post("/api/watches", content=b"x" * 5000)
    assert r.status_code == 413 and "default-src" in r.headers["content-security-policy"]
    r = client.post("/api/watches", content=b"{}", headers={"Content-Length": "abc"})
    assert r.status_code in (400, 413)
    real = db.newest_ok_check
    db.newest_ok_check = lambda *a: 1 / 0
    try:
        r = TestClient(client.app, raise_server_exceptions=False).get("/api/health")
    finally:
        db.newest_ok_check = real
    assert r.status_code == 500 and r.headers["x-content-type-options"] == "nosniff"
    assert r.json() == {"error": "Something went wrong. Try again."}



# --------------------------------------------------------------------------- page, manifest, service worker

import re  # noqa: E402


def test_page_has_footer_and_no_inline_script():
    client, _ = make()
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    assert "Not affiliated with or endorsed by Virginia Tech. Register for classes yourself in HokieSPA." in html
    assert 'rel="manifest"' in html and 'rel="apple-touch-icon"' in html
    assert re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html) is None
    assert "<style" not in html and " style=" not in html and " on" + "click=" not in html
    assert f"<title>{app_mod.SITE_NAME}" in html


def test_static_files_served_with_headers():
    client, _ = make()
    for path in ("/static/app.js", "/static/style.css", "/static/icon-180.png"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["x-content-type-options"] == "nosniff"
    assert "innerHTML" not in client.get("/static/app.js").text


def test_chart_bars_do_not_restyle_the_header():
    client, _ = make()
    css = client.get("/static/style.css").text
    assert len(re.findall(r"^\.bar \{", css, re.M)) == 1  # the header; the GPA bars are svg.bar


def test_manifest_is_installable():
    client, _ = make()
    r = client.get("/manifest.webmanifest")
    assert r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["name"] == app_mod.SITE_NAME and m["display"] == "standalone" and m["start_url"] == "/"
    assert m["scope"] == "/"
    assert {i["sizes"] for i in m["icons"]} == {"192x192", "512x512"}
    for i in m["icons"]:
        got = client.get(i["src"])
        assert got.status_code == 200 and got.headers["content-type"] == "image/png"


def test_service_worker_from_root_not_cached():
    client, _ = make()
    r = client.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"
    assert "showNotification" in r.text and "notificationclick" in r.text




# --------------------------------------------------------------------------- per-device limits and the open counter

@with_vapid
def test_watch_limit_is_per_device_not_per_address():
    # a campus NAT puts many students behind one address: each device gets its own 10 a minute
    client, conn = make(rate_limit=True)
    seed(conn)
    a = {"X-Device-Key": turn_on(client)}
    b = {"X-Device-Key": turn_on(client, endpoint="https://fcm.googleapis.com/fcm/send/other")}
    codes_a = [client.post("/api/watches", json={"crn": "13273"}, headers=a).status_code for _ in range(10)]
    codes_b = [client.post("/api/watches", json={"crn": "13273"}, headers=b).status_code for _ in range(10)]
    assert 429 not in codes_a + codes_b, (codes_a, codes_b)
    assert client.post("/api/watches", json={"crn": "13273"}, headers=a).status_code == 429


def test_health_counts_open_and_tracked_sections():
    # the page's "Now open" counter: listed sections with seats, and how many are open now
    client, conn = make()
    seed(conn, extra_full=2)  # 13270 open, 13273 + 2 more full, 13288 capacity 0, 13299 removed
    h = client.get("/api/health").json()
    assert h["sections_open"] == 1 and h["sections_tracked"] == 4, h


def test_health_counts_are_zero_on_an_empty_database():
    client, _ = make()
    h = client.get("/api/health").json()
    assert h["sections_open"] == 0 and h["sections_tracked"] == 0, h



# --------------------------------------------------------------------------- section history

def seed_history(conn):
    """13273 (cap 40) on Dec 18 UTC: full 14:00, open 16:00 (after a 15:50 check), full 18:00, open
    20:00; 13288 has capacity 0. The history tests' clock (HNOW) is 22:00."""
    s = section("13273", "CMDA-2006")
    db.upsert_section(conn, TERM, s, "2026-12-18T14:00:00+00:00", from_catalog=True)
    for ts, prev, is_open in [("2026-12-18T14:00:00+00:00", None, False),
                              ("2026-12-18T16:00:00+00:00", "2026-12-18T15:50:00+00:00", True),
                              ("2026-12-18T18:00:00+00:00", "2026-12-18T17:50:00+00:00", False),
                              ("2026-12-18T20:00:00+00:00", "2026-12-18T19:50:00+00:00", True)]:
        db.record_if_changed(conn, TERM, "13273", is_open, 40, ts, prev_ts=prev)
    held = section("13288", "CMDA-2006", capacity=0)
    db.upsert_section(conn, TERM, held, "2026-12-18T14:00:00+00:00", from_catalog=True)
    db.record_if_changed(conn, TERM, "13288", False, 0, "2026-12-18T14:00:00+00:00")
    conn.commit()


HNOW = datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)


def test_history_periods_and_stats():
    client, conn = make(now=HNOW)
    seed_history(conn)
    r = client.get("/api/sections/13273/history")
    assert r.status_code == 200, r.text
    h = r.json()
    assert h["crn"] == "13273" and h["course"] == "CMDA 2006" and h["status"] == "open"
    assert h["tracked_since"] == "2026-12-18T14:00:00+00:00"
    assert [(p["status"], p["start"][11:16], p["end"][11:16]) for p in h["periods"]] == [
        ("full", "14:00", "16:00"), ("open", "16:00", "18:00"), ("full", "18:00", "20:00"),
        ("open", "20:00", "22:00")], h["periods"]
    st = h["stats"]
    assert st["reopened"] == 2, st
    assert st["open_seconds"] == 4 * 3600 and st["longest_open_seconds"] == 2 * 3600, st
    assert abs(st["open_share"] - 0.5) < 1e-9, st
    assert h["changes"][0] == {"status": "open", "ts": "2026-12-18T20:00:00+00:00",
                               "prev_ts": "2026-12-18T19:50:00+00:00"}, h["changes"][0]  # newest first


def test_history_held_section_has_no_periods():
    client, conn = make(now=HNOW)
    seed_history(conn)
    h = client.get("/api/sections/13288/history").json()
    assert h["status"] == "held" and h["periods"] == [] and h["stats"]["reopened"] == 0, h


def test_history_removed_ends_the_timeline():
    client, conn = make(now=HNOW)
    seed_history(conn)
    db.mark_removed(conn, TERM, {"13273": 40}, "2026-12-18T21:00:00+00:00")
    conn.commit()
    h = client.get("/api/sections/13273/history").json()
    assert h["status"] == "removed", h
    assert h["periods"][-1]["status"] == "open" and h["periods"][-1]["end"][11:16] == "21:00", h["periods"]
    assert h["stats"]["open_seconds"] == 3 * 3600, h["stats"]


def test_history_bad_and_unknown_crn():
    client, conn = make(now=HNOW)
    seed_history(conn)
    for bad in ("1327", "abcde", "132733"):
        assert client.get(f"/api/sections/{bad}/history").status_code == 400, bad
    assert client.get("/api/sections/99999/history").status_code == 404



def test_history_relisted_section_resumes_after_a_gap():
    client, conn = make(now=HNOW)
    seed_history(conn)
    db.mark_removed(conn, TERM, {"13273": 40}, "2026-12-18T20:30:00+00:00")
    db.record_if_changed(conn, TERM, "13273", True, 40, "2026-12-18T21:00:00+00:00")  # relisted, open
    conn.commit()
    h = client.get("/api/sections/13273/history").json()
    assert [(p["status"], p["start"][11:16], p["end"][11:16]) for p in h["periods"]][-2:] == [
        ("open", "20:00", "20:30"), ("open", "21:00", "22:00")], h["periods"]
    assert h["stats"]["open_seconds"] == 2 * 3600 + 30 * 60 + 3600, h["stats"]  # the gap isn't counted


def test_history_snapshot_after_now_never_runs_backwards():
    client, conn = make(now=datetime(2026, 12, 18, 19, 0, tzinfo=timezone.utc))
    seed_history(conn)  # its last snapshot (20:00) is after this clock
    h = client.get("/api/sections/13273/history").json()
    assert all(p["end"] >= p["start"] for p in h["periods"]), h["periods"]


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
