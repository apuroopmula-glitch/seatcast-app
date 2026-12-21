"""Offline tests for the Rate My Professors link-out. No network: temporary databases only.

Usage
  python test_rmp.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import sys

import test_collection_fixes as base
from test_collection_fixes import TERM, db
import test_web as web_tests

from web.app import rmp_url  # noqa: E402

BASE = "https://www.ratemyprofessors.com/search/professors/1349?q="


def test_rmp_url_searches_last_name_at_vt():
    assert rmp_url("JA Smith") == BASE + "Smith"


def test_rmp_url_is_none_for_placeholders():
    for value in ("N/A", "n/a", "tba", " Staff ", "", "   ", None):
        assert rmp_url(value) is None, value


def test_rmp_url_keeps_multiword_surnames_and_encodes():
    assert rmp_url("M Van Der Berg") == BASE + "Van%20Der%20Berg"
    assert rmp_url("K O'Brien") == BASE + "O%27Brien"
    assert rmp_url("L Smith-Jones") == BASE + "Smith-Jones"


def test_rmp_url_uses_first_of_several_instructors():
    assert rmp_url("JA Smith, B Jones") == BASE + "Smith"
    assert rmp_url("JA Smith; B Jones") == BASE + "Smith"


def test_rmp_url_skips_placeholder_lists():
    for value in ("TBD", "TBA, TBA", "N/A; N/A", "Staff, Staff"):
        assert rmp_url(value) is None, value
    assert rmp_url("TBA, JA Smith") == BASE + "Smith"


def test_search_sends_instructor_and_link_only_when_named():
    client, conn = web_tests.make()
    web_tests.seed(conn)  # every seeded section has instructor N/A
    s = client.get("/api/search", params={"q": "CMDA 2006"}).json()["sections"]
    assert s and all(x["instructor"] is None and x["rmp_url"] is None for x in s), s
    assert all(x["prof_grades"] is None for x in s), s


def test_newly_assigned_professor_shows_link():
    client, conn = web_tests.make()
    web_tests.seed(conn)
    named = web_tests.section("13273", "CMDA-2006")
    named["instructor"] = "JA Smith"
    db.upsert_section(conn, TERM, named, "2026-12-18T15:00:00+00:00", from_catalog=True)
    conn.commit()
    by_crn = {x["crn"]: x for x in client.get("/api/search", params={"q": "13273"}).json()["sections"]}
    assert by_crn["13273"]["instructor"] == "JA Smith", by_crn
    assert by_crn["13273"]["rmp_url"] == BASE + "Smith", by_crn
    assert by_crn["13273"]["prof_grades"] is None, by_crn  # no grade data loaded here


def test_missing_instructor_column_value_is_no_link():
    client, conn = web_tests.make()
    web_tests.seed(conn)
    conn.execute("UPDATE sections SET instructor = NULL WHERE crn = '13270'")
    conn.commit()
    x = client.get("/api/search", params={"q": "13270"}).json()["sections"][0]
    assert x["instructor"] is None and x["rmp_url"] is None, x


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
