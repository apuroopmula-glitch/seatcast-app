"""The Seatcast website: a small JSON API plus a static page, sharing the scraper's SQLite file.

Run it:  uvicorn web.app:app --host 127.0.0.1 --port 8000
"""

import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pathlib import Path

import alerts
import db
import emails
import grades
from web import history, limits, schedule, search

log = logging.getLogger("seatcast.web")

SITE_NAME = "Seatcast"
STATIC = Path(__file__).resolve().parent / "static"
THEME = "#4a1124"
DEFAULT_TERM = "202701"
STALE_AFTER = timedelta(minutes=30)
PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com")
MAX_ENDPOINT = 1000

BAD_SUBSCRIPTION = "That browser subscription doesn't look right. Try turning alerts on again."
NO_VAPID = "Alerts aren't set up on this server yet."
NO_DEVICE = "This device doesn't have alerts turned on."
MAX_WATCHES = 10  # per student: their email address and every browser linked to it count together
TOO_MANY = f"You can watch up to {MAX_WATCHES} sections at once. Stop one first."
NO_WATCH = "No such watch on this device."

CODE_MINUTES = 10
CODES_PER_HOUR, CODES_PER_ADDRESS_DAY = 3, 6  # to one address
CODES_PER_DAY = 250  # to everyone, so sign-ups can't use up the mail account's 500 a day
NO_EMAIL = "Email alerts aren't set up on this server yet."
BAD_EMAIL = "That email address doesn't look right."
BAD_CODE = "That code didn't work. Check the newest email from Seatcast, or send a new code."
CODE_LIMIT = "We already sent a few codes to that address. Check your spam folder, or try again later."
CODES_GONE = "Seatcast has sent all the codes it can today. Try again tomorrow, or use notifications."
MAIL_DOWN = "Seatcast can't send email right now. Try again in a few minutes, or use notifications."
MAIL_PAUSE = timedelta(minutes=5)  # after the mail account itself fails
SEND_FAILED = "Couldn't send the email. Check the address and try again."
NO_EMAIL_KEY = "Email alerts aren't turned on in this browser."
BAD_STOP = "This link no longer works. These emails may already be stopped."
NOT_A_COURSE = "Give a course like CMDA 2006."
NO_SECTION = "Seatcast hasn't seen a section with that CRN this term."
MAX_PLANNED = 12  # classes on one schedule, like Plan.MAX in static/plan.js
MAX_WATCHED = 2 * MAX_WATCHES  # one browser can hold two full lists: its notifications and an email address
BAD_SCHEDULE = "That schedule doesn't look right. Reload the page and try again."


def valid_endpoint(url) -> bool:
    """Only a known push service's https address: the server must never be pointed anywhere else."""
    if not isinstance(url, str) or len(url) > MAX_ENDPOINT or any(ord(ch) <= 32 or ord(ch) >= 127 for ch in url):
        return False  # urlsplit drops whitespace before parsing; refuse it instead of storing it
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username is not None or parts.password is not None or port is not None:
        return False
    return host in PUSH_HOSTS or host.endswith(".notify.windows.com")


_B64URL = re.compile(r"[A-Za-z0-9_-]+={0,2}")


def _b64_bytes(value):
    """The bytes of a strict base64url string (padding optional), or None."""
    if not isinstance(value, str) or len(value) > 200 or not _B64URL.fullmatch(value):
        return None
    stripped = value.rstrip("=")
    if len(value) != len(stripped) and len(value) % 4:
        return None  # padding, when present, must be the right amount
    value = stripped
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return None


def _valid_keys(keys) -> bool:
    """p256dh is a 65-byte uncompressed P-256 point (starts 0x04), auth a 16-byte secret."""
    if not isinstance(keys, dict):
        return False
    point, auth = _b64_bytes(keys.get("p256dh")), _b64_bytes(keys.get("auth"))
    return point is not None and len(point) == 65 and point[0] == 4 and auth is not None and len(auth) == 16


def vapid_public_key():
    """The web push public key (base64url, 65-byte uncompressed point) derived from
    SEATCAST_VAPID_PRIVATE_KEY, or None when it isn't set."""
    private = os.environ.get("SEATCAST_VAPID_PRIVATE_KEY")
    if not private:
        return None
    import py_vapid
    from cryptography.hazmat.primitives import serialization

    raw = py_vapid.Vapid.from_string(private).public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _address_hash(email: str) -> str:
    return _key_hash("address:" + email)


def _code_hash(email: str, code: str) -> str:
    return _key_hash(f"code:{email}:{code}")


async def _json_body(request: Request):
    try:
        return json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        return None


MAX_BODY = 4096
TOO_MANY_REQUESTS = "Too many requests. Try again in a minute."
TOO_MANY_CODES = "Too many codes requested. Try again in an hour, or use notifications."
TOO_LARGE = "That request is too large."
SERVER_ERROR = "Something went wrong. Try again."
SECURITY_HEADERS = [
    (b"content-security-policy", b"default-src 'self'; img-src 'self' data:; object-src 'none'; "
                                 b"base-uri 'none'; frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
]


def client_address(request) -> str:
    """Who is asking: the last X-Forwarded-For address only when the request came through Caddy on
    this machine (peer 127.0.0.1); otherwise the peer itself, so the header can't be forged."""
    peer = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if peer == "127.0.0.1" and forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            peer = last
    return _rate_key(peer)


def _rate_key(address: str) -> str:
    """IPv6 users get a whole /64 each, so one of them counts as one /64, not as many addresses."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 4:
        return str(ip)
    if ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network(f"{ip}/64", strict=False))


class Guard:
    """ASGI middleware: security headers on every response; on /api/*, rate limits and a body cap."""

    def __init__(self, app, rate_limit=True):
        self.app = app
        self.rate_limit = rate_limit
        # Per address. Generous, since a campus NAT can put many students behind one address.
        self.all_api = limits.RateLimiter(300)
        self.new_devices = limits.RateLimiter(30)
        self.lookups = limits.RateLimiter(60)  # one can read several whole courses
        # Per device key (per address when there is none): each student's own 10 a minute.
        self.new_watches = limits.RateLimiter(10)
        self.new_codes = limits.RateLimiter(20)  # per address, like the next two
        self.hourly_codes = limits.RateLimiter(30, window=3600)
        self.code_tries = limits.RateLimiter(30)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [
                    (k, v) for k, v in SECURITY_HEADERS if k not in names]
            await send(message)

        started = False

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send_with_headers(message)

        try:
            return await self._handle(scope, receive, tracking_send)
        except Exception:
            if started:
                raise
            log.exception("request failed")  # the traceback, never the request body or headers
            return await JSONResponse({"error": SERVER_ERROR}, status_code=500)(scope, receive, send_with_headers)

    async def _handle(self, scope, receive, send_with_headers):
        path, method = scope["path"], scope["method"]
        if not path.startswith("/api/"):
            return await self.app(scope, receive, send_with_headers)

        if self.rate_limit:
            who = client_address(Request(scope))
            ok, message, wait = self.all_api.allow(who), TOO_MANY_REQUESTS, "60"
            if ok and (method, path) == ("POST", "/api/devices"):
                ok = self.new_devices.allow(who)
            elif ok and (method, path.rstrip("/")) == ("POST", "/api/schedule"):
                ok = self.lookups.allow(who)
            elif ok and (method, path) == ("POST", "/api/email"):
                ok = self.new_codes.allow(who)
                if ok and not self.hourly_codes.allow(who):
                    ok, message, wait = False, TOO_MANY_CODES, "3600"
            elif ok and (method, path) == ("POST", "/api/email/confirm"):
                ok = self.code_tries.allow(who)
            elif ok and (method, path) == ("POST", "/api/watches"):
                sent = dict(scope.get("headers", []))
                key = sent.get(b"x-device-key") or sent.get(b"x-email-key")
                ok = self.new_watches.allow(
                    "key:" + hashlib.sha256(key).hexdigest() if key else who)
            if not ok:
                return await JSONResponse({"error": message}, status_code=429,
                                          headers={"Retry-After": wait})(scope, receive, send_with_headers)

        too_large = JSONResponse({"error": TOO_LARGE}, status_code=413)
        length = dict(scope.get("headers", [])).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            return await too_large(scope, receive, send_with_headers)
        body, more = b"", True
        while more:  # read the body here, so a chunked upload can't get past the cap either
            message = await receive()
            if message["type"] != "http.request":
                return  # the client went away mid-upload: nobody to answer
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY:
                return await too_large(scope, receive, send_with_headers)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send_with_headers)


class FreshStaticFiles(StaticFiles):
    """Browsers check scripts and styles with the server on every load (a 304 when nothing changed), so
    after a deploy nobody runs an old script against a new page. Fonts and images are left alone."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.endswith((".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _wall_clock():
    return datetime.now(timezone.utc)


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


SEASONS = {"01": "Spring", "06": "Summer I", "07": "Summer II", "09": "Fall", "12": "Winter"}  # VT's term endings


def term_name(term: str) -> str:
    """202701 is "Spring 2027", and 202612, which runs into January, is "Winter 2026-27"."""
    year, season = term[:4], SEASONS.get(term[4:])
    if season is None:
        return term
    return f"{season} {year}-{(int(year) + 1) % 100:02d}" if season == "Winter" else f"{season} {year}"


def _valid_crns(value, limit: int) -> bool:
    """Whether value is a list of at most limit CRNs, counting repeats."""
    return (isinstance(value, list) and len(value) <= limit
            and all(isinstance(crn, str) and search.CRN.fullmatch(crn) for crn in value))


def _status(row) -> str:
    if row["removed_at"] is not None:
        return "removed"  # VT dropped it, whatever its capacity was
    return "held" if row["capacity"] == 0 else (row["status"] or "unknown")


def _watch_json(row) -> dict:
    expires = datetime.fromisoformat(row["expires_at"]).astimezone(db.EASTERN).date()
    return {"id": row["id"], "crn": row["crn"], "course": (row["course"] or "").replace("-", " "),
            "title": row["title"], "meetings": row["meetings"], "status": _status(row),
            "expires": alerts._day(expires)}


# Rate My Professors: link out to a search only (never fetch, store or show ratings). 1349 is Virginia Tech.
RMP_SEARCH = "https://www.ratemyprofessors.com/search/professors/1349?q="


def instructor_name(value):
    """The instructor as VT lists it, or None while it's only placeholders (N/A, TBA, TBD, Staff, blank)."""
    return (value or "").strip() if grades.named(value) else None


def rmp_url(value):
    """An RMP search for the (first) instructor's last name at VT, or None when none is assigned.
    VT lists initials first ("JA Smith"), which RMP matches poorly, so they're dropped (grades.last_name)."""
    name = grades.last_name(value)
    return RMP_SEARCH + quote(name, safe="") if name else None


def _section_json(row, prof_grades=None, open_in_class=0) -> dict:
    status = _status(row)
    slots, sure = schedule.slots(row["meetings"])
    return {
        "crn": row["crn"],
        "course": (row["course"] or "").replace("-", " "),
        "title": row["title"],
        "type": row["schedule_type"],
        "modality": row["modality"],
        "credits": row["credits"] or "",  # as VT writes them: "3", or "1 TO 19"
        "meetings": row["meetings"],
        "slots": slots,  # meetings as [day, start, end, place]
        "times_unclear": not sure,
        "capacity": row["capacity"],
        "status": status,
        "checked": row["checked"],
        "watchable": status == "full",
        "other_open": open_in_class if status == "full" else 0,  # open sections of the same class
        "instructor": instructor_name(row["instructor"]),
        "rmp_url": rmp_url(row["instructor"]),
        "prof_grades": prof_grades,
        "udc_url": grades.udc_url(row["course"], row["title"]),  # VT's own grade page for the course  # the named professor's past grades in this course, or None
    }


def create_app(db_path=None, term=None, now=None, rate_limit=True) -> FastAPI:
    db_path = str(db_path or db.DB_PATH)
    term = term or os.environ.get("SEATCAST_TERM") or DEFAULT_TERM
    now = now or _wall_clock
    db.connect(db_path).close()  # create or migrate the schema once, not on every request
    public_key = vapid_public_key()  # once, at startup
    mail_paused_until = None

    app = FastAPI(title=SITE_NAME, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard, rate_limit=rate_limit)

    def conn():
        return db.connect(db_path, migrate=False)

    def stale(newest) -> bool:
        return newest is None or datetime.fromisoformat(newest) < now() - STALE_AFTER

    @app.get("/api/search")
    def api_search(q: str = ""):
        try:
            kind, value = search.parse_query(q)
        except ValueError as e:
            return _error(400, str(e))
        c = conn()
        try:
            rows = db.search_sections(c, term, kind, value)
            newest = db.newest_ok_check(c, term)
            open_counts = db.open_class_counts(c, term, [r for r in rows if _status(r) == "full"])
            found = {}  # (course, professor key) -> grades, one lookup each per search
            for r in rows:
                k = (r["course"], grades.instructor_key(r["instructor"]))
                if k[1] and k not in found:
                    found[k] = grades.professor_grades(c, *k)
        finally:
            c.close()
        return {"sections": [_section_json(r, found.get((r["course"], grades.instructor_key(r["instructor"]))),
                                           open_counts.get(db.class_key(r), 0))
                             for r in rows], "stale": stale(newest)}

    @app.get("/api/sections/{crn}/history")
    def api_history(crn: str):
        if not search.CRN.fullmatch(crn):
            return _error(400, search.MESSAGE)
        c = conn()
        try:
            sec, snaps = db.section_snapshots(c, term, crn)
        finally:
            c.close()
        if sec is None:
            return _error(404, NO_SECTION)
        body = history.build(snaps, sec["capacity"], now())
        return {"crn": crn, "course": (sec["course"] or "").replace("-", " "), "title": sec["title"],
                "now": db.to_iso(now()), **body}

    @app.get("/api/sections/{crn}/alternatives")
    def api_alternatives(crn: str, request: Request):
        """Open sections of the same class, split by whether they overlap the caller's other watches.
        A student takes one section of a class, so watches on this class aren't compared, and another
        class only rules a section out when all of its watched sections overlap it."""
        if not search.CRN.fullmatch(crn):
            return _error(400, search.MESSAGE)
        c = conn()
        try:
            sec = db.section(c, term, crn)
            if sec is None or sec["removed_at"] is not None:
                return _error(404, NO_SECTION)
            siblings = db.open_siblings(c, term, [sec])[crn]
            watched = [w for w in merged_watches(c, channels(c, request), now())
                       if w["term"] == term and w["removed_at"] is None and db.class_key(w) != db.class_key(sec)]
            newest = db.newest_ok_check(c, term)
        finally:
            c.close()
        classes = {}  # each watched class -> its watched sections; the student takes one of them
        for w in watched:
            classes.setdefault(db.class_key(w), []).append((w, *schedule.parse(w["meetings"])))
        fits, overlapping = [], []
        for s in siblings:
            slots, sure = schedule.parse(s["meetings"])
            clashes, unclear = [], not sure
            for options in classes.values():
                hits = [w for w, taken, _ in options if schedule.overlap(slots, taken)]
                if len(hits) == len(options):
                    clashes += hits
                elif all(w in hits or not read for w, _, read in options):
                    unclear = unclear or bool(slots)  # only an option with unread times could still fit
            if clashes:
                overlapping.append({"crn": s["crn"], "with": [
                    {"crn": w["crn"], "course": (w["course"] or "").replace("-", " ")}
                    for w in sorted(clashes, key=lambda w: w["crn"])]})
            else:
                fits.append({"crn": s["crn"], "meetings": s["meetings"], "modality": s["modality"],
                             "slots": schedule.slots(s["meetings"])[0],
                             "instructor": instructor_name(s["instructor"]), "rmp_url": rmp_url(s["instructor"]),
                             "checked": s["checked"], "times_unclear": unclear})
        return {"crn": crn, "course": (sec["course"] or "").replace("-", " "), "compared": len(watched),
                "sections": fits, "overlapping": overlapping, "stale": stale(newest)}

    @app.post("/api/schedule")
    def api_schedule(body=Depends(_json_body)):  # a plain def: its queries run in a thread, like the other reads
        """Look up a student's planned and watched sections. The list lives in their browser: it isn't
        stored here, and it comes in the body to stay out of the access log."""
        planned, watched = (body.get("planned"), body.get("watched")) if isinstance(body, dict) else (None, None)
        if not (_valid_crns(planned, MAX_PLANNED) and _valid_crns(watched, MAX_WATCHED)):
            return _error(400, BAD_SCHEDULE)
        crns = list(dict.fromkeys(planned + watched))  # each once, in the order sent
        c = conn()
        try:
            rows = db.sections_by_crn(c, term, crns)
            open_counts = db.open_class_counts(c, term, [r for r in rows.values() if _status(r) == "full"])
            others = db.open_siblings(c, term, [r for crn, r in rows.items() if crn in watched])
            newest = db.newest_ok_check(c, term)
        finally:
            c.close()
        sections = []
        for r in [rows[crn] for crn in crns if crn in rows]:
            s = _section_json(r, open_in_class=open_counts.get(db.class_key(r), 0))
            if r["crn"] in others:
                s["others"] = [o["crn"] for o in others[r["crn"]]]
            sections.append(s)
        unique = {o["crn"]: o for group in others.values() for o in group}  # big classes are watched more than once
        return JSONResponse({"sections": sections, "others": [_section_json(unique[crn]) for crn in sorted(unique)],
                             "missing": [crn for crn in crns if crn not in rows], "stale": stale(newest)})

    @app.get("/api/courses/{course}/grades")
    def api_grades(course: str):
        try:
            kind, value = search.parse_query(course)
        except ValueError:
            kind = None
        if kind != "course":
            return _error(400, NOT_A_COURSE)
        c = conn()
        try:
            g = grades.course_grades(c, value)
        finally:
            c.close()
        for i in g["instructors"]:  # co-taught "Kim, Park" rows are already split into one name each
            i["rmp_url"] = rmp_url(i["name"])
        return g

    @app.get("/api/health")
    def api_health():
        c = conn()
        try:
            newest = db.newest_ok_check(c, term)
            opened, tracked = db.section_counts(c, term)
        finally:
            c.close()
        return {"ok": True, "newest_check": newest, "stale": stale(newest),
                "sections_open": opened, "sections_tracked": tracked}

    app.mount("/static", FreshStaticFiles(directory=STATIC), name="static")

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        body = {"name": SITE_NAME, "short_name": SITE_NAME, "description": "Seat alerts for Virginia Tech classes",
                "start_url": "/", "scope": "/", "display": "standalone",
                "background_color": "#f8f4f5", "theme_color": THEME,
                "icons": [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"}
                          for n in (192, 512)]}
        return JSONResponse(body, media_type="application/manifest+json")

    def device(c, request: Request):
        """The caller's subscription from its X-Device-Key header, or None."""
        key = request.headers.get("x-device-key")
        if not key or len(key) > 100:
            return None
        return db.subscription_by_key(c, _key_hash(key))

    def email_contact(c, request: Request):
        """The caller's confirmed address from its X-Email-Key header, or None."""
        key = request.headers.get("x-email-key")
        if not key or len(key) > 100:
            return None
        return db.subscription_by_email_key(c, _key_hash(key))

    def channels(c, request: Request) -> list:
        """Every way this browser gets alerts: its push subscription, its email address, both or none."""
        return [s for s in (device(c, request), email_contact(c, request)) if s is not None]

    def merged_watches(c, subs, at) -> list:
        """The running watches of all of the caller's channels, one row per CRN, newest first."""
        rows = {}
        for s in subs:
            for w in db.device_watches(c, s["id"], db.to_iso(at)):
                rows.setdefault(w["crn"], w)
        return sorted(rows.values(), key=lambda w: w["id"], reverse=True)

    def channels_json(subs) -> dict:
        return {"push": any(not db.is_email(s) for s in subs),
                "email": next((db.email_address(s) for s in subs if db.is_email(s)), None)}

    def share_watches(c, phone_id, contact_id, at) -> int:
        """Link a browser to an email contact and copy their watches to each other and to the contact's
        other browsers. Returns how many sections the limit of 10 kept off at least one of them."""
        db.link_contact(c, phone_id, contact_id)
        c.commit()
        subs = [db.subscription(c, phone_id), db.subscription(c, contact_id)]
        wanted = [w["crn"] for w in merged_watches(c, subs, at)]
        left_out = set()
        for s in db.linked_subscriptions(c, subs):
            have = {w["crn"] for w in db.device_watches(c, s["id"], db.to_iso(at))}
            missing, room = [crn for crn in wanted if crn not in have], max(0, MAX_WATCHES - len(have))
            left_out.update(missing[room:])
            for crn in missing[:room]:
                try:
                    alerts.add_watch(c, term, crn, s["id"], now=at)
                except alerts.WatchError:
                    pass  # the section was dropped since: nothing to watch
        return len(left_out)

    @app.get("/api/config")
    def api_config():
        last_day = alerts.LAST_DAY_TO_ADD.get(term)
        return {"name": SITE_NAME, "term": term, "term_name": term_name(term), "vapid_public_key": public_key,
                "email": emails.configured(),
                "last_day_to_add": last_day.isoformat() if last_day else None}

    @app.post("/api/devices", status_code=201)
    async def api_turn_on(request: Request):
        if public_key is None:
            return _error(503, NO_VAPID)
        body = await _json_body(request)
        keys = body.get("keys") if isinstance(body, dict) else None
        if not valid_endpoint(body.get("endpoint") if isinstance(body, dict) else None) or not _valid_keys(keys):
            return _error(400, BAD_SUBSCRIPTION)
        key = secrets.token_urlsafe(32)
        c = conn()
        try:
            sid = db.upsert_subscription(c, body["endpoint"], keys["p256dh"], keys["auth"], db.to_iso(now()))
            db.set_device_key(c, sid, _key_hash(key))
            db.link_contact(c, sid, None)  # an older link may be someone else's address by now
            c.commit()
            contact = email_contact(c, request)
            not_copied = share_watches(c, sid, contact["id"], now()) if contact is not None else 0
        finally:
            c.close()
        return JSONResponse({"device_key": key, "not_copied": not_copied}, status_code=201)

    @app.delete("/api/devices/me")
    def api_turn_off(request: Request):
        c = conn()
        try:
            sub = device(c, request)
            if sub is None:
                return _error(401, NO_DEVICE)
            db.mark_subscription_gone(c, sub["id"], db.to_iso(now()))
            c.commit()
        finally:
            c.close()
        return Response(status_code=204)

    @app.post("/api/email", status_code=202)
    async def api_email_code(request: Request):
        """Send a code to an address. Nothing but hashes is stored until the code comes back."""
        nonlocal mail_paused_until
        if not emails.configured():
            return _error(503, NO_EMAIL)
        body = await _json_body(request)
        email = emails.valid(body.get("email") if isinstance(body, dict) else None)
        if email is None:
            return _error(400, BAD_EMAIL)
        at, who, code = now(), _address_hash(emails.canonical(email)), f"{secrets.randbelow(10 ** 6):06d}"
        if mail_paused_until is not None and at < mail_paused_until:
            return _error(503, MAIL_DOWN)
        hour, day = db.to_iso(at - timedelta(hours=1)), db.to_iso(at - timedelta(days=1))
        c = conn()
        try:
            if (db.count_email_codes(c, hour, who) >= CODES_PER_HOUR
                    or db.count_email_codes(c, day, who) >= CODES_PER_ADDRESS_DAY):
                return _error(429, CODE_LIMIT)
            if db.count_email_codes(c, day) >= CODES_PER_DAY:
                return _error(503, CODES_GONE)
            # saved before sending, so requests at the same moment can't slip past the limits
            code_id = db.add_email_code(c, _address_hash(email), _code_hash(email, code), db.to_iso(at),
                                        db.to_iso(at + timedelta(minutes=CODE_MINUTES)), cap_hash=who)
            c.commit()

            def send():
                mailer = emails.Mailer()
                outcome = mailer.send(emails.code_message(email, code))
                mailer.close()
                if mailer.problem:
                    alerts.report_email_problem(mailer.problem, at)
                return outcome, bool(mailer.problem)

            outcome, broken = await run_in_threadpool(send)
            if broken:
                mail_paused_until = at + MAIL_PAUSE
            if outcome != "sent":
                db.void_email_code(c, code_id)
                c.commit()
                return _error(502, MAIL_DOWN if broken else SEND_FAILED)
        finally:
            c.close()
        return JSONResponse({"sent": True}, status_code=202)

    @app.post("/api/email/confirm", status_code=201)
    async def api_email_confirm(request: Request):
        body = await _json_body(request)
        body = body if isinstance(body, dict) else {}
        email, code = emails.valid(body.get("email")), body.get("code")
        code = re.sub(r"\s", "", code) if isinstance(code, str) else ""
        if email is None or not re.fullmatch(r"[0-9]{6}", code):
            return _error(400, BAD_CODE)
        at, key = now(), secrets.token_urlsafe(32)
        c = conn()
        try:
            ok = db.try_email_code(c, _address_hash(email), _code_hash(email, code), db.to_iso(at))
            c.commit()  # a wrong try counts
            if not ok:
                return _error(400, BAD_CODE)
            sid = db.email_subscription(c, email, db.to_iso(at))
            db.add_email_key(c, sid, _key_hash(key), db.to_iso(at))
            c.commit()
            phone = device(c, request)
            not_copied = share_watches(c, phone["id"], sid, at) if phone is not None else 0
        finally:
            c.close()
        return JSONResponse({"email_key": key, "email": email, "not_copied": not_copied}, status_code=201)

    @app.delete("/api/email/me")
    def api_email_off(request: Request):
        c = conn()
        try:
            contact = email_contact(c, request)
            if contact is None:
                return _error(401, NO_EMAIL_KEY)
            db.forget_email(c, contact["id"], db.to_iso(now()))
            c.commit()
        finally:
            c.close()
        return Response(status_code=204)

    @app.post("/api/email/stop")
    def api_email_stop(t: str = "", crn: str = ""):
        """The stop link's buttons, and mail apps' one-click Unsubscribe (which sends no CRN: stop it all)."""
        if crn and not search.CRN.fullmatch(crn):
            return _error(400, search.MESSAGE)
        c = conn()
        try:
            contact = db.subscription_by_stop_token(c, t) if 0 < len(t) <= 100 else None
            if contact is None:
                return _error(404, BAD_STOP)
            at = db.to_iso(now())
            if crn:
                for w in db.device_watches(c, contact["id"], at):
                    if w["crn"] == crn:
                        db.end_watch(c, w["id"], at)
            else:
                db.forget_email(c, contact["id"], at)
            c.commit()
        finally:
            c.close()
        return {"stopped": crn or "all"}

    @app.get("/stop", include_in_schema=False)
    def stop_page():  # only shows buttons: mail scanners open every link in an email
        return FileResponse(STATIC / "stop.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/watches")
    def api_watches(request: Request):
        c = conn()
        try:
            subs = channels(c, request)
            if not subs:
                return _error(401, NO_DEVICE)
            if len(subs) == 2 and subs[0]["contact_id"] != subs[1]["id"]:  # push, then email
                db.link_contact(c, subs[0]["id"], subs[1]["id"])
                c.commit()
            rows = merged_watches(c, subs, now())
        finally:
            c.close()
        return {"watches": [_watch_json(r) for r in rows], "channels": channels_json(subs)}

    @app.post("/api/watches", status_code=201)
    async def api_add_watch(request: Request):
        body = await _json_body(request)
        c = conn()
        try:
            subs = channels(c, request)
            if not subs:
                return _error(401, NO_DEVICE)
            crn = body.get("crn") if isinstance(body, dict) else None
            if not isinstance(crn, str) or not search.CRN.fullmatch(crn):
                return _error(400, search.MESSAGE)
            at = now()
            linked = db.linked_subscriptions(c, subs)
            active = merged_watches(c, linked, at)
            if len(active) >= MAX_WATCHES and crn not in {w["crn"] for w in active}:
                return _error(400, TOO_MANY)
            try:
                for s in linked:
                    alerts.add_watch(c, term, crn, s["id"], now=at)
            except alerts.WatchError as e:
                return _error(400, str(e))
            row = next(r for r in merged_watches(c, subs, at) if r["crn"] == crn)
        finally:
            c.close()
        return JSONResponse({"watch": _watch_json(row), "channels": channels_json(subs)}, status_code=201)

    @app.delete("/api/watches/{watch_id}")
    def api_stop_watch(watch_id: str, request: Request):
        c = conn()
        try:
            subs = channels(c, request)
            if not subs:
                return _error(401, NO_DEVICE)
            at = db.to_iso(now())
            mine = [w for s in subs for w in db.device_watches(c, s["id"], at)]
            crn = next((w["crn"] for w in mine if str(w["id"]) == watch_id), None)
            if crn is None:
                return _error(404, NO_WATCH)
            for s in db.linked_subscriptions(c, subs):  # everywhere: one ticket stands for all of them
                for w in db.device_watches(c, s["id"], at):
                    if w["crn"] == crn:
                        db.end_watch(c, w["id"], at)
            c.commit()
        finally:
            c.close()
        return Response(status_code=204)

    return app


_app = None


def __getattr__(name):
    """`web.app.app` is built on first use, so importing this module touches no database."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
