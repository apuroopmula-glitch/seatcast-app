"""Offline tests for the server side of "Your schedule": meeting places, credits, the lookup by CRN, the
term's name, and scripts that stay fresh after a deploy. No network: temporary databases only.

Usage
  python test_schedule.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import contextlib
import logging
import sys

import test_collection_fixes as base
from test_collection_fixes import CATALOG, TERM, db
import test_web as web_tests
from test_web import CHECK
from test_alternatives import ARR, MW, TR, add, ask, make, phone

import grades
import web.app as app_mod
from web import schedule

MW_SLOTS = [["M", 870, 945, "DDS 230"], ["W", 870, 945, "DDS 230"]]
TR_SLOTS = [["T", 840, 915, "PAM 2030"], ["R", 840, 915, "PAM 2030"]]


# --------------------------------------------------------------------------- times with places

def test_slots_add_the_place():
    assert schedule.slots(MW) == (MW_SLOTS, True)
    assert schedule.slots(MW + " | " + TR) == (MW_SLOTS + TR_SLOTS, True)  # each meeting has its own
    assert schedule.slots("F 9:05AM 9:55AM") == ([["F", 545, 595, ""]], True)
    assert schedule.slots("F 9:05AM 9:55AM TBA") == ([["F", 545, 595, "TBA"]], True)  # VT's word, kept


def test_slots_agree_with_parse():
    odd = [ARR, "(ARR)", "", None, "TBA", "S U 9:00AM 10:00AM", "T 12:00AM 12:50AM X 1", "M 3:45PM 2:30PM DDS 230",
           "M X 2:30PM 3:45PM DDS 230", MW + " | see department"]
    for text in [s["meetings"] for s in CATALOG] + odd:
        slots, sure = schedule.slots(text)
        assert ([tuple(s[:3]) for s in slots], sure) == schedule.parse(text), text
        assert all(len(s) == 4 for s in slots), slots


# --------------------------------------------------------------------------- every section

def search(client, q="CMDA 2006"):
    return {s["crn"]: s for s in client.get("/api/search", params={"q": q}).json()["sections"]}


def test_every_section_has_credits_slots_and_times_unclear():
    client, conn = make()
    add(conn, "13272", credits="1 TO 19", meetings=MW + " | see department")
    add(conn, "13274", credits=None, meetings=ARR)
    add(conn, "13275", meetings=None)
    got = {crn: (s["credits"], s["slots"], s["times_unclear"]) for crn, s in search(client).items()}
    assert got == {"13270": ("3", TR_SLOTS, False), "13271": ("3", MW_SLOTS, False), "13273": ("3", TR_SLOTS, False),
                   "13272": ("1 TO 19", MW_SLOTS, True),  # the part that could be read stays
                   "13274": ("", [], False), "13275": ("3", [], False)}, got


def test_search_keeps_the_fields_the_extension_reads():
    client, _ = make()
    new = {"credits", "slots", "times_unclear"}
    assert {k: v for k, v in search(client)["13273"].items() if k not in new} == {
        "crn": "13273", "course": "CMDA 2006", "title": "Integrated Quant Sci", "type": "L",
        "modality": "Face-to-Face Instruction", "meetings": TR, "capacity": 40, "status": "full", "checked": CHECK,
        "watchable": True, "other_open": 2, "instructor": None, "rmp_url": None, "prof_grades": None,
        "udc_url": grades.udc_url("CMDA-2006", "Integrated Quant Sci")}


def test_alternatives_have_slots_and_the_same_times_unclear():
    client, conn = make()
    add(conn, "13272", meetings=MW + " | see department")
    add(conn, "20001", "CMDA-3606", is_open=False, meetings="see department", title="Modeling II")

    def got(headers=None):
        return {s["crn"]: (s["slots"], s["times_unclear"]) for s in ask(client, headers)["sections"]}

    assert got() == {"13270": (TR_SLOTS, False), "13271": (MW_SLOTS, False), "13272": (MW_SLOTS, True)}, got()
    unsure = got(phone(conn, "20001"))  # there it also means a watched section's times couldn't be read
    assert unsure == {"13270": (TR_SLOTS, True), "13271": (MW_SLOTS, True), "13272": (MW_SLOTS, True)}, unsure


def test_config_names_the_term():
    _, conn = make()
    for term, name in (("202701", "Spring 2027"), ("202706", "Summer I 2027"), ("202707", "Summer II 2027"),
                       ("202709", "Fall 2027"), ("202612", "Winter 2026-27"), ("202713", "202713")):
        client = web_tests.TestClient(app_mod.create_app(db_path=web_tests.db_path(conn), term=term))
        assert client.get("/api/config").json()["term_name"] == name, term


# --------------------------------------------------------------------------- the lookup

def look(client, planned=(), watched=()):
    r = client.post("/api/schedule", json={"planned": list(planned), "watched": list(watched)})
    assert r.status_code == 200, r.text
    return r.json()


def crns(sections):
    return [s["crn"] for s in sections]


def test_sections_come_in_the_order_sent_planned_first():
    client, _ = make()
    body = look(client, planned=["20000", "13270"], watched=["13273", "13271"])
    assert crns(body["sections"]) == ["20000", "13270", "13273", "13271"], body
    assert ["others" in s for s in body["sections"]] == [False, False, True, True], body  # watched ones only
    assert body["missing"] == [] and body["stale"] is False, body


def test_a_section_is_the_same_as_in_search():
    client, conn = make()
    add(conn, "13274", is_open=False, credits="1 TO 19", instructor="JA Smith")
    add(conn, "13288", is_open=False, capacity=0)
    db.upsert_section(conn, TERM, {**web_tests.section("13289", "CMDA-2006"), "meetings": ARR}, CHECK)  # unchecked
    conn.commit()
    found = search(client)
    assert [s["status"] for s in found.values()] == ["open", "open", "full", "full", "held", "unknown"], found
    assert found["13274"]["other_open"] == 2, found
    assert look(client, planned=found)["sections"] == list(found.values())


def test_professor_grades_stay_in_search():
    client, conn = make()
    grades.import_csv(conn, base.FIX / "grades-sample.csv")
    add(conn, "13273", is_open=False, instructor="JA Smith")
    assert search(client)["13273"]["prof_grades"]["graded"] == 150
    s = look(client, planned=["13273"])["sections"][0]
    assert s["instructor"] == "JA Smith" and s["prof_grades"] is None, s


def test_repeats_are_merged():
    client, _ = make()
    body = look(client, planned=["13270", "13270", "99999"], watched=["13273", "99999", "13273"])
    assert crns(body["sections"]) == ["13270", "13273"] and body["missing"] == ["99999"], body


def test_a_section_both_planned_and_watched_appears_once():
    client, _ = make()
    body = look(client, planned=["13270", "13273"], watched=["20000", "13273"])
    assert crns(body["sections"]) == ["13270", "13273", "20000"], body
    assert ["others" in s for s in body["sections"]] == [False, True, True], body


def test_others_are_the_open_sections_of_the_same_class():
    client, conn = make()
    add(conn, "13280", title="Special Topics")
    add(conn, "13281", schedule_type="B")
    found = search(client)
    body = look(client, watched=["13273", "13270", "20000"])
    full, opened, alone = body["sections"]
    assert body["others"] == [found["13270"], found["13271"]], body  # the sections themselves, once each
    assert full["others"] == ["13270", "13271"], full
    assert opened["others"] == ["13271"], opened  # an open one lists the rest, not itself
    assert alone["others"] == [], alone


def test_a_removed_section_says_so_whatever_its_capacity():
    client, conn = make()
    add(conn, "13288", is_open=False, capacity=0)
    db.mark_removed(conn, TERM, {"13273": 40, "13288": 0}, CHECK)
    conn.commit()
    assert set(search(client)) == {"13270", "13271"}
    body = look(client, planned=["13273", "13288"])
    assert [(s["crn"], s["status"], s["watchable"]) for s in body["sections"]] == [
        ("13273", "removed", False), ("13288", "removed", False)], body
    assert body["missing"] == [], body
    s = look(client, watched=["13273"])["sections"][0]
    assert s["status"] == "removed" and s["others"] == ["13270", "13271"], s


def test_a_removed_watch_has_the_same_status_in_the_watch_list():
    client, conn = make()
    headers = phone(conn, "20000")
    add(conn, "20000", "CMDA-3605", is_open=False, capacity=0)
    db.mark_removed(conn, TERM, {"20000": 0}, CHECK)
    conn.commit()
    assert [w["status"] for w in client.get("/api/watches", headers=headers).json()["watches"]] == ["removed"]


def test_missing_is_what_this_term_has_never_had():
    client, conn = make()
    db.upsert_section(conn, "202709", web_tests.section("30000", "CMDA-3000"), CHECK)
    db.upsert_section(conn, "202709", web_tests.section("13270", "CS-1114"), CHECK)  # VT reuses CRNs
    conn.commit()
    body = look(client, planned=["99999", "13270", "30000"], watched=["88888", "13273", "99999"])
    assert body["missing"] == ["99999", "30000", "88888"], body
    assert [(s["crn"], s["course"]) for s in body["sections"]] == [("13270", "CMDA 2006"), ("13273", "CMDA 2006")], body


def test_bad_bodies_are_refused():
    client, _ = make()
    ok = "13270"
    bad = [None, ok, {ok: ok}, [13270], ["1327"], ["132700"], ["abcde"], [ok + "\n"], ["١٢٣٤٥"], [None], [[ok]],
           [ok, "1327"]]
    bodies = [{"planned": b, "watched": []} for b in bad + [[ok] * 13]]
    bodies += [{"planned": [], "watched": b} for b in bad + [[ok] * 21]]
    bodies += [{"planned": []}, {"watched": []}, {}, [], [[], []], "x", 5]
    answers = [(b, client.post("/api/schedule", json=b)) for b in bodies]
    answers += [(raw, client.post("/api/schedule", content=raw)) for raw in (b"", b"null", b"{not json", b"\xff")]
    for body, r in answers:
        assert r.status_code == 400, (body, r.status_code)
        assert r.json() == {"error": "That schedule doesn't look right. Reload the page and try again."}, body


def test_twelve_planned_and_twenty_watched_are_fine():
    client, conn = make()
    many = [str(14000 + i) for i in range(32)]
    for crn in many:
        add(conn, crn, "CS-2114")
    assert crns(look(client, many[:12], many[12:])["sections"]) == many
    assert crns(look(client, ["13270"] * 12, ["13273"] * 20)["sections"]) == ["13270", "13273"]


def test_empty_lists_are_an_empty_schedule():
    client, _ = make()
    assert look(client) == {"sections": [], "others": [], "missing": [], "stale": False}


def test_stale_data_says_so():
    _, conn = make()
    late = web_tests.at("2026-12-18T15:31:00+00:00", web_tests.db_path(conn))
    assert look(late, planned=["13270"])["stale"] is True
    never, _ = web_tests.make()
    assert look(never, planned=["13270"]) == {"sections": [], "others": [], "missing": ["13270"], "stale": True}


@contextlib.contextmanager
def statements():
    """The first word of every SQL statement the website runs inside the block."""
    ran, connect = [], db.connect

    def traced(path=None, migrate=True):
        conn = connect(path, migrate)
        conn.set_trace_callback(lambda sql: ran.append(sql.split()[0]) if not sql.startswith("--") else None)
        return conn

    db.connect = traced
    try:
        yield ran
    finally:
        db.connect = connect


def test_the_lookup_only_reads_with_one_query_for_the_whole_list():
    client, conn = make()
    many = [str(14000 + i) for i in range(11)]
    for i, crn in enumerate(many):
        add(conn, crn, f"CS-{2000 + i}", is_open=i % 2 == 0)
    db.mark_removed(conn, TERM, {many[-1]: 40}, CHECK)
    conn.commit()
    before = list(conn.iterdump())
    with statements() as for_one:
        look(client, many[:1], ["13273"])
    with statements() as for_all:
        look(client, many + ["99999"], ["13273", "13270", "13271"])  # one class, watched three times
    assert len(for_one) == len(for_all) and set(for_all) == {"SELECT"}, (for_one, for_all)
    assert list(conn.iterdump()) == before


def test_sixty_first_lookup_from_one_address_is_429():
    client, _ = web_tests.make(rate_limit=True)
    codes = [client.post("/api/schedule", json={"planned": [], "watched": []}).status_code for _ in range(61)]
    assert codes[:60].count(200) == 60 and codes[60] == 429, codes
    assert client.get("/api/config").status_code == 200  # the rest of the site still answers


def test_crns_are_not_logged_even_when_the_lookup_crashes():
    client, _ = make()
    client = web_tests.TestClient(client.app, raise_server_exceptions=False)
    base.CAPTURE.records.clear()
    look(client, ["13270"], ["13273"])
    real, db.newest_ok_check = db.newest_ok_check, lambda *a: 1 / 0
    try:
        r = client.post("/api/schedule", json={"planned": ["13270"], "watched": ["13273"]})
    finally:
        db.newest_ok_check = real
    logged = "\n".join(logging.Formatter().format(record) for record in base.CAPTURE.records)
    assert r.status_code == 500 and "ZeroDivisionError" in logged, logged
    assert "13270" not in logged and "13273" not in logged, logged


# --------------------------------------------------------------------------- after a deploy

def test_scripts_and_styles_are_checked_on_every_load():
    client, _ = make()
    for path in ("/static/app.js", "/static/app.js?v=2", "/static/style.css"):
        first = client.get(path)
        assert first.status_code == 200 and first.headers["cache-control"] == "no-cache", path
        again = client.get(path, headers={"If-None-Match": first.headers["etag"]})
        assert again.status_code == 304 and again.content == b"", path
        assert again.headers["cache-control"] == "no-cache" and again.headers["etag"] == first.headers["etag"], path
    for path in ("/static/icon-180.png", "/static/fonts/big-shoulders-display-latin.woff2"):
        r = client.get(path)
        assert r.status_code == 200 and "cache-control" not in r.headers, path


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
