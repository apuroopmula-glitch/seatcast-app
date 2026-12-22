"""Offline tests for "other open sections": meeting times and the website's answer. No network:
temporary databases only.

Usage
  python test_alternatives.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import sys

import test_collection_fixes as base
from test_collection_fixes import CATALOG, TERM, db
import test_web as web_tests
from test_web import CHECK, NOW

import alerts
import web.app as app_mod
from web import schedule, search

ARR = "(ARR) ----- (ARR) ----- ----- (ARR) ----- TBA"  # as the Timetable page comes out of the scraper
MW, TR = "M W 2:30PM 3:45PM DDS 230", "T R 2:00PM 3:15PM PAM 2030"
MW_SLOTS = [("M", 870, 945), ("W", 870, 945)]
LATER = ["M W 4:00PM 5:15PM", "T R 8:00AM 9:15AM", "F 9:05AM 9:55AM"]


# --------------------------------------------------------------------------- meeting times

def test_parse_one_meeting():
    assert schedule.parse(MW) == (MW_SLOTS, True)
    assert schedule.parse("F 9:05AM 9:55AM") == ([("F", 545, 595)], True)  # no place


def test_parse_several_meetings():
    assert schedule.parse(MW + " | F 9:05AM 9:55AM TBA") == (MW_SLOTS + [("F", 545, 595)], True)
    assert schedule.parse(MW + " | " + ARR) == (MW_SLOTS, True)


def test_parse_arranged_and_empty_are_sure():
    for text in (ARR, "(ARR)", "", None):
        assert schedule.parse(text) == ([], True), text


def test_parse_noon_and_midnight():
    assert schedule.parse("T 12:30PM 1:45PM X 1") == ([("T", 750, 825)], True)
    assert schedule.parse("T 12:00AM 12:50AM X 1") == ([("T", 0, 50)], True)
    assert schedule.parse("T 11:00AM 12:15PM X 1") == ([("T", 660, 735)], True)


def test_parse_weekend_days():
    assert schedule.parse("S U 9:00AM 10:00AM") == ([("S", 540, 600), ("U", 540, 600)], True)


def test_parse_unreadable_is_unsure_and_keeps_the_rest():
    for bad in ("TBA", "M W", "M W F 10:10AM-11:00AM", "MW 2:30PM 3:45PM", "M 13:30PM 2:00PM", "M 0:30PM 2:00PM",
                "M 2:60PM 3:45PM", "M 2:30 3:45", "2:30PM 3:45PM DDS 230", "M 3:45PM 2:30PM DDS 230",
                "M 2:30PM 2:30PM", "(ARR) 2:30PM 3:45PM", "M 2:30PM 3:45PMX", "nonsense"):
        assert schedule.parse(bad) == ([], False), bad
        assert schedule.parse(MW + " | " + bad) == (MW_SLOTS, False), bad
    assert schedule.parse("M X 2:30PM 3:45PM DDS 230") == ([("M", 870, 945)], False)


def test_every_saved_meeting_text_is_sure():
    assert len(CATALOG) == 57
    for s in CATALOG:
        slots, sure = schedule.parse(s["meetings"])
        assert sure and bool(slots) == ("(ARR)" not in s["meetings"]), s["meetings"]


def test_overlap_needs_a_shared_day_and_crossing_times():
    def hit(a, b):
        a, b = schedule.parse(a)[0], schedule.parse(b)[0]
        assert schedule.overlap(a, b) == schedule.overlap(b, a)
        return schedule.overlap(a, b)

    assert hit(MW, MW)
    assert hit(MW, "W F 3:44PM 4:00PM")
    assert hit(MW, "M 3:00PM 3:10PM")                  # inside the other
    assert not hit(MW, "T R 2:30PM 3:45PM")            # same hours, other days
    assert not hit(MW, "M W 3:45PM 5:00PM")            # one ends the minute the other starts
    assert hit("F 9:00AM 9:50AM | M 3:00PM 4:00PM", MW)  # by its second meeting
    assert not hit(ARR, MW) and not hit(ARR, ARR)


# --------------------------------------------------------------------------- the website

def add(conn, crn, course="CMDA-2006", is_open=True, meetings=TR, capacity=40, **more):
    s = {**web_tests.section(crn, course, capacity), "meetings": meetings, **more}
    db.upsert_section(conn, TERM, s, CHECK, from_catalog=True)
    db.record_if_changed(conn, TERM, crn, is_open, capacity, CHECK)
    conn.commit()


def make():
    """CMDA 2006: 13273 full; 13270 (T R) and 13271 (M W) open. CMDA 3605: 20000 full, M W."""
    client, conn = web_tests.make()
    add(conn, "13273", is_open=False)
    add(conn, "13271", meetings=MW)
    add(conn, "13270")
    add(conn, "20000", "CMDA-3605", is_open=False, meetings=MW, title="Math Modeling")
    db.record_observation(conn, 1, TERM, "CMDA", CHECK, True, open_crns=["13270", "13271"])
    conn.commit()
    return client, conn


def phone(conn, *crns, key="phone-key"):
    """A browser with alerts on that watches these CRNs: its request headers."""
    sid = db.upsert_subscription(conn, "https://fcm.googleapis.com/fcm/send/" + key, "p", "a", CHECK)
    db.set_device_key(conn, sid, app_mod._key_hash(key))
    return watch(conn, sid, crns, {"X-Device-Key": key})


def mailbox(conn, *crns, key="email-key"):
    sid = db.email_subscription(conn, "amy@vt.edu", CHECK)
    db.add_email_key(conn, sid, app_mod._key_hash(key), CHECK)
    return watch(conn, sid, crns, {"X-Email-Key": key})


def watch(conn, sid, crns, headers):
    for crn in crns:
        alerts.add_watch(conn, TERM, crn, sid, now=NOW)
    conn.commit()
    return headers


def ask(client, headers=None, crn="13273"):
    r = client.get(f"/api/sections/{crn}/alternatives", headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


def listed(body):
    return [s["crn"] for s in body["sections"]]


def other_open(client, q):
    return {s["crn"]: s["other_open"] for s in client.get("/api/search", params={"q": q}).json()["sections"]}


def test_without_watches_every_open_sibling_is_listed():
    client, conn = make()
    entry = {"modality": "Face-to-Face Instruction", "instructor": None, "rmp_url": None,
             "checked": CHECK, "times_unclear": False}
    assert ask(client) == {
        "crn": "13273", "course": "CMDA 2006", "compared": 0,
        "sections": [{"crn": "13270", "meetings": TR, "slots": schedule.slots(TR)[0], **entry},
                     {"crn": "13271", "meetings": MW, "slots": schedule.slots(MW)[0], **entry}],
        "overlapping": [], "stale": False}


def test_a_named_professor_comes_with_a_link():
    client, conn = make()
    add(conn, "13270", instructor="JA Smith")
    got = ask(client)["sections"][0]
    assert got["instructor"] == "JA Smith" and got["rmp_url"].endswith("?q=Smith"), got


def test_overlap_with_a_watch_is_counted_not_offered():
    client, conn = make()
    body = ask(client, phone(conn, "13273", "20000"))
    assert body["compared"] == 1 and listed(body) == ["13270"], body  # 13273 itself isn't compared
    assert body["overlapping"] == [{"crn": "13271", "with": [{"crn": "20000", "course": "CMDA 3605"}]}], body


def test_every_overlapping_watch_is_named_in_crn_order():
    client, conn = make()
    add(conn, "19000", "CS-2114", is_open=False, meetings="W 3:00PM 4:00PM", title="Software Design")
    body = ask(client, phone(conn, "19000", "20000"))
    assert body["compared"] == 2
    assert [w["crn"] for w in body["overlapping"][0]["with"]] == ["19000", "20000"], body


def test_watches_count_through_phone_and_email():
    client, conn = make()
    add(conn, "20001", "CMDA-3606", is_open=False, meetings=TR, title="Modeling II")
    p, m = phone(conn, "20000"), mailbox(conn, "20001")
    assert listed(ask(client, p)) == ["13270"]
    assert listed(ask(client, m)) == ["13271"]
    both = ask(client, {**p, **m})
    assert both["compared"] == 2 and listed(both) == [], both
    assert [o["crn"] for o in both["overlapping"]] == ["13270", "13271"], both


def test_a_section_watched_by_phone_and_email_counts_once():
    client, conn = make()
    assert ask(client, {**phone(conn, "20000"), **mailbox(conn, "20000")})["compared"] == 1


def test_a_dead_key_means_no_watches():
    client, conn = make()
    h = phone(conn, "20000")
    db.mark_subscription_gone(conn, 1, CHECK)
    conn.commit()
    for headers in (h, {"X-Device-Key": "nope"}, {"X-Email-Key": "nope"}, {"X-Device-Key": "x" * 200}):
        body = ask(client, headers)
        assert body["compared"] == 0 and listed(body) == ["13270", "13271"], (headers, body)


def test_same_class_means_course_title_and_type():
    client, conn = make()
    add(conn, "13280", title="Special Topics")
    add(conn, "13281", schedule_type="B")
    add(conn, "13282", "CMDA-2005")
    assert listed(ask(client)) == ["13270", "13271"]
    assert other_open(client, "13273") == {"13273": 2}


def test_missing_title_and_type_still_match():
    client, conn = make()
    add(conn, "13400", "CMDA-4000", is_open=False, title=None, schedule_type=None)
    add(conn, "13401", "CMDA-4000", title=None, schedule_type=None)
    add(conn, "13402", "CMDA-4000", schedule_type=None)
    assert listed(ask(client, crn="13400")) == ["13401"]
    assert other_open(client, "13400") == {"13400": 1}


def test_watch_on_a_sibling_is_not_compared():
    client, conn = make()
    add(conn, "13274", is_open=False, meetings=TR)  # another full section at 13270's hours
    body = ask(client, phone(conn, "13274"))
    assert body["compared"] == 0 and listed(body) == ["13270", "13271"], body


def test_watched_lab_of_the_same_course_is_compared():
    client, conn = make()
    add(conn, "13290", is_open=False, meetings="R 2:00PM 4:45PM", schedule_type="B")
    body = ask(client, phone(conn, "13290"))
    assert body["compared"] == 1 and listed(body) == ["13271"], body
    assert body["overlapping"] == [{"crn": "13270", "with": [{"crn": "13290", "course": "CMDA 2006"}]}], body


def test_full_held_and_removed_siblings_are_left_out():
    client, conn = make()
    add(conn, "13274", is_open=False)
    add(conn, "13275", capacity=0)
    add(conn, "13276")
    db.mark_removed(conn, TERM, {"13276": 40}, CHECK)
    conn.commit()
    assert listed(ask(client)) == ["13270", "13271"]
    assert other_open(client, "13273") == {"13273": 2}


def test_only_the_newest_snapshot_counts():
    client, conn = make()
    db.record_if_changed(conn, TERM, "13270", False, 40, CHECK)
    conn.commit()
    assert listed(ask(client)) == ["13271"]
    assert other_open(client, "13273") == {"13273": 1}


def test_ended_removed_and_other_term_watches_are_not_compared():
    client, conn = make()
    add(conn, "20001", "CMDA-3606", is_open=False, meetings=MW, title="Modeling II")
    h = phone(conn, "20000", "20001")
    db.end_watch(conn, 1, CHECK)
    db.mark_removed(conn, TERM, {"20001": 40}, CHECK)
    fall = {**web_tests.section("30000", "CMDA-3000"), "meetings": MW}
    db.upsert_section(conn, "202709", fall, CHECK)
    db.insert_watch(conn, "202709", "30000", 1, CHECK, "2027-09-01T00:00:00+00:00")
    conn.commit()
    body = ask(client, h)
    assert body["compared"] == 0 and body["overlapping"] == [], body


def test_unreadable_times_are_listed_and_marked():
    client, conn = make()
    add(conn, "13272", meetings="M W 2:30PM 3:45PM DDS 230 | X 9:00AM 9:50AM")
    add(conn, "13274", meetings="see department")
    add(conn, "13275", meetings=ARR)
    got = {s["crn"]: s["times_unclear"] for s in ask(client)["sections"]}
    assert got == {"13270": False, "13271": False, "13272": True, "13274": True, "13275": False}, got
    body = ask(client, phone(conn, "20000"))  # the part that was read does overlap
    assert [o["crn"] for o in body["overlapping"]] == ["13271", "13272"], body
    assert listed(body) == ["13270", "13274", "13275"], body


def test_an_unreadable_watch_marks_the_timed_sections():
    client, conn = make()
    add(conn, "20001", "CMDA-3606", is_open=False, meetings="see department", title="Modeling II")
    body = ask(client, phone(conn, "20001"))
    assert body["compared"] == 1 and [s["times_unclear"] for s in body["sections"]] == [True, True], body


def test_two_watched_sections_of_one_class_are_alternatives():
    """A student takes one of them, so a section is left out only when it overlaps both."""
    client, conn = make()
    add(conn, "20002", "CMDA-3605", is_open=False, meetings=TR, title="Math Modeling")
    h = phone(conn, "20000", "20002")  # MW and TR
    body = ask(client, h)
    assert body["compared"] == 2 and listed(body) == ["13270", "13271"] and body["overlapping"] == [], body
    add(conn, "13272", meetings=MW + " | " + TR)
    body = ask(client, h)
    assert listed(body) == ["13270", "13271"], body
    assert [(o["crn"], [w["crn"] for w in o["with"]]) for o in body["overlapping"]] == [
        ("13272", ["20000", "20002"])], body


def test_an_unreadable_alternative_is_unclear_not_an_overlap():
    client, conn = make()
    add(conn, "20002", "CMDA-3605", is_open=False, meetings="see department", title="Math Modeling")
    got = {s["crn"]: s["times_unclear"] for s in ask(client, phone(conn, "20000", "20002"))["sections"]}
    assert got == {"13270": False, "13271": True}, got  # 13270 fits with 20000 whatever 20002's times are


def test_arranged_times_are_clear_even_with_an_unreadable_watch():
    client, conn = make()
    add(conn, "13275", meetings=ARR)
    add(conn, "20001", "CMDA-3606", is_open=False, meetings="see department", title="Modeling II")
    got = {s["crn"]: s["times_unclear"] for s in ask(client, phone(conn, "20001"))["sections"]}
    assert got == {"13270": True, "13271": True, "13275": False}, got


def test_bad_unknown_and_removed_crns():
    client, conn = make()
    add(conn, "13299", is_open=False)
    db.mark_removed(conn, TERM, {"13299": 40}, CHECK)
    conn.commit()
    for bad in ("1327", "abcde", "132733"):
        r = client.get(f"/api/sections/{bad}/alternatives")
        assert r.status_code == 400 and r.json()["error"] == search.MESSAGE, bad
    for crn in ("99999", "13299"):
        r = client.get(f"/api/sections/{crn}/alternatives")
        assert r.status_code == 404 and r.json()["error"] == app_mod.NO_SECTION, crn


def test_stale_data_says_so():
    _, conn = make()
    late = web_tests.at("2026-12-18T15:31:00+00:00", web_tests.db_path(conn))
    assert ask(late)["stale"] is True


def test_search_counts_only_for_full_sections():
    client, conn = make()
    add(conn, "13288", is_open=False, capacity=0)
    unchecked = {**web_tests.section("13289", "CMDA-2006"), "meetings": TR}  # no snapshot yet
    db.upsert_section(conn, TERM, unchecked, CHECK)
    conn.commit()
    assert other_open(client, "CMDA 2006") == {"13270": 0, "13271": 0, "13273": 2, "13288": 0, "13289": 0}
    assert other_open(client, "20000") == {"20000": 0}


def test_courses_with_more_than_60_siblings():
    client, conn = make()
    for i in range(70):
        add(conn, str(14000 + i))
    add(conn, "13001", is_open=False)  # sorts first, so the page is cut before most siblings
    counts = other_open(client, "CMDA 2006")
    assert len(counts) == 60 and counts["13001"] == counts["13273"] == 72, counts
    assert len(ask(client)["sections"]) == 72


def test_search_counts_in_one_query():
    _, conn = make()
    for i in range(20):
        add(conn, str(14000 + i), f"CMDA-{4000 + i}", is_open=False)
        add(conn, str(15000 + i), f"CMDA-{4000 + i}")
    rows = db.search_sections(conn, TERM, "subject", "CMDA")
    ran = []
    conn.set_trace_callback(lambda sql: ran.append(sql) if not sql.startswith("--") else None)
    counts = db.open_class_counts(conn, TERM, rows)
    assert len(ran) == 1, ran
    assert sum(counts[db.class_key(r)] for r in rows if r["crn"].startswith("140")) == 20, counts


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
