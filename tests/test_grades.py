"""Offline tests for course grade data: grades.py's importer and GET /api/courses/{course}/grades.

Usage
  python test_grades.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import os
import sys
import tempfile
import warnings
from pathlib import Path

import test_collection_fixes as base
from test_collection_fixes import TERM, db, raises

warnings.filterwarnings("ignore", message=".*httpx.*deprecated.*")
from fastapi.testclient import TestClient  # noqa: E402

import grades  # noqa: E402
import web.app as app_mod  # noqa: E402

FIXTURES = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("fixtures")
SAMPLE = FIXTURES / "grades-sample.csv"


def fresh():
    path = Path(tempfile.mkdtemp(prefix="seatcast-grades-")) / "test.db"
    return path, db.connect(path)


def client_for(path):
    return TestClient(app_mod.create_app(db_path=str(path), term=TERM, rate_limit=False))


def test_term_key_and_label():
    assert grades.term_key("2024-25", "Fall") == ("202409", "Fall 2024")
    assert grades.term_key("2024-25", "Spring") == ("202501", "Spring 2025")
    # VT's academic year starts with summer: the live table's 2026-27 holds only Summer I (2026)
    assert grades.term_key("2024-25", "Summer I") == ("202406", "Summer I 2024")
    assert grades.term_key("2024-25", "Summer II") == ("202407", "Summer II 2024")
    assert grades.term_key("2024-25", "Winter") == ("202412", "Winter 2024")
    raises(ValueError, grades.term_key, "2024", "Fall")


def test_import_maps_udc_columns():
    _, conn = fresh()
    n = grades.import_csv(conn, SAMPLE)
    assert n == 4, n
    r = conn.execute("SELECT * FROM grades WHERE crn='13270'").fetchone()
    assert (r["term"], r["term_label"], r["course"], r["instructor"]) == ("202409", "Fall 2024", "CMDA-2006", "Smith")
    assert (r["gpa"], r["a"], r["a_minus"], r["f"], r["withdrawals"], r["graded"]) == (3.4, 40.0, 10.0, 5.0, 2, 100)


def test_import_reads_an_excel_export():
    # the UDC page may hand out .xlsx instead of .csv; numbers arrive as numbers, CRNs too
    import csv as _csv
    import openpyxl
    book = openpyxl.Workbook()
    sheet = book.active
    with open(SAMPLE, newline="") as fh:
        for i, line in enumerate(_csv.reader(fh)):
            if line:
                sheet.append(line if i == 0 else [float(c) if c.replace(".", "").isdigit() else c for c in line])
    xlsx = Path(tempfile.mkdtemp()) / "grades.xlsx"
    book.save(xlsx)
    _, conn = fresh()
    assert grades.import_csv(conn, xlsx) == 4
    r = conn.execute("SELECT * FROM grades WHERE crn='13270'").fetchone()
    assert r is not None and r["course"] == "CMDA-2006" and r["graded"] == 100, dict(r) if r else None


def test_import_skips_a_report_title_above_the_header():
    titled = Path(tempfile.mkdtemp()) / "titled.csv"
    titled.write_text("University Level Grade Distribution\n\n" + SAMPLE.read_text())
    _, conn = fresh()
    assert grades.import_csv(conn, titled) == 4


def test_import_merges_co_taught_rows_and_reads_unicode_minus_headers():
    # the live UDC table repeats a co-taught CRN once per instructor, with the same numbers, and
    # writes its minus grades with U+2212 ("A\u2212 (%)")
    header = SAMPLE.read_text().splitlines()[0].replace("-", "\u2212")
    path = Path(tempfile.mkdtemp()) / "co.csv"
    path.write_text(header + "\n" + "\n".join([ROW.format(graded=40, crn="30001"),
                                                 ROW.format(graded=40, crn="30001").replace('"Kim"', '"Park"')]) + "\n")
    _, conn = fresh()
    assert grades.import_csv(conn, path) == 1
    r = conn.execute("SELECT * FROM grades").fetchone()
    assert r["instructor"] == "Kim, Park" and r["a_minus"] == 10.0 and r["a"] == 10.0, dict(r)
    g = grades.course_grades(conn, "MATH-1225")
    assert {i["name"] for i in g["instructors"]} == {"Kim", "Park"}, g["instructors"]


def test_import_refuses_a_repeated_crn_with_different_numbers():
    _, conn = fresh()
    f = _csv_with(ROW.format(graded=40, crn="30001"), ROW.format(graded=41, crn="30001").replace('"Kim"', '"Park"'))
    raises(ValueError, grades.import_csv, conn, f)


def test_reimport_replaces_the_same_terms():
    _, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    grades.import_csv(conn, SAMPLE)
    assert conn.execute("SELECT COUNT(*) FROM grades").fetchone()[0] == 4


def test_import_of_one_subject_keeps_the_others():
    _, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    only_cs = Path(tempfile.mkdtemp()) / "cs.csv"
    lines = SAMPLE.read_text().splitlines()
    only_cs.write_text("\n".join([lines[0]] + [l for l in lines[1:] if '"CS"' in l]) + "\n")
    grades.import_csv(conn, only_cs)
    assert conn.execute("SELECT COUNT(*) FROM grades WHERE course='CMDA-2006'").fetchone()[0] == 3


def test_import_refuses_a_file_without_the_columns():
    _, conn = fresh()
    bad = Path(tempfile.mkdtemp()) / "bad.csv"
    bad.write_text("Course,Grade\nCMDA 2006,A\n")
    raises(ValueError, grades.import_csv, conn, bad)
    assert conn.execute("SELECT COUNT(*) FROM grades").fetchone()[0] == 0


def _csv_with(*rows):
    path = Path(tempfile.mkdtemp()) / "g.csv"
    path.write_text(SAMPLE.read_text().splitlines()[0] + "\n" + "\n".join(rows) + "\n")
    return path


ROW = '"2024-25","Fall","MATH","1225","Calc","Kim","3.00","10","10","10","10","10","10","10","10","5","5","0","10","0","{graded}","{crn}","4"'


def test_import_refuses_blank_and_duplicate_crns_and_writes_nothing():
    _, conn = fresh()
    for f in (_csv_with(ROW.format(graded=20, crn="")),
              _csv_with(ROW.format(graded=20, crn="30001"), ROW.format(graded=21, crn="30001"))):
        raises(ValueError, grades.import_csv, conn, f)
    assert conn.execute("SELECT COUNT(*) FROM grades").fetchone()[0] == 0


def test_import_names_the_line_of_a_bad_number():
    _, conn = fresh()
    try:
        grades.import_csv(conn, _csv_with(ROW.format(graded="N/A", crn="30001")))
    except ValueError as e:
        assert "line 2" in str(e), e
    else:
        raise AssertionError("no error")


def test_command_reports_a_non_utf8_file_without_a_traceback():
    path, _ = fresh()
    bad = Path(tempfile.mkdtemp()) / "cp1252.csv"
    bad.write_bytes(SAMPLE.read_bytes().replace(b"Smith", b"Sm\xefth"))
    os.environ["SEATCAST_DB"] = str(path)
    try:
        assert grades.main(["import", str(bad)]) == 1
    finally:
        os.environ.pop("SEATCAST_DB")


def test_course_with_no_graded_students_still_has_a_distribution():
    path, conn = fresh()
    grades.import_csv(conn, _csv_with(ROW.format(graded=0, crn="30001")))
    conn.close()
    g = client_for(path).get("/api/courses/MATH 1225/grades").json()
    assert g["overall"]["dist"] == {"A": 0, "B": 0, "C": 0, "D": 0, "F": 0}, g["overall"]


def test_course_grades_weighted_by_graded_students():
    path, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    conn.close()
    r = client_for(path).get("/api/courses/CMDA 2006/grades")
    assert r.status_code == 200, r.text
    g = r.json()
    assert g["course"] == "CMDA 2006" and "University Data Commons" in g["source"]
    assert [t["label"] for t in g["terms"]] == ["Fall 2024", "Spring 2025"], g["terms"]
    fall = g["terms"][0]
    assert fall["graded"] == 150 and fall["sections"] == 2 and fall["withdrawals"] == 3
    assert abs(fall["gpa"] - (3.4 * 100 + 2.8 * 50) / 150) < 1e-6, fall
    # A = A + A-: Smith 50% of 100, Jones 20% of 50 -> 60 of 150
    assert abs(fall["dist"]["A"] - 40.0) < 1e-6, fall["dist"]
    assert abs(sum(fall["dist"].values()) - 100.0) < 1e-6, fall["dist"]
    assert g["overall"]["graded"] == 200
    assert abs(g["overall"]["gpa"] - (3.4 * 100 + 2.8 * 50 + 3.0 * 50) / 200) < 1e-6
    names = {i["name"]: i for i in g["instructors"]}
    assert names["Smith"]["graded"] == 150 and names["Smith"]["terms"] == 2, names


def test_course_grades_accepts_dash_and_is_empty_when_unknown():
    path, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    conn.close()
    c = client_for(path)
    assert len(c.get("/api/courses/cmda-2006/grades").json()["terms"]) == 2
    empty = c.get("/api/courses/MATH 1225/grades").json()
    assert empty["terms"] == [] and empty["overall"] is None and empty["instructors"] == [], empty
    assert c.get("/api/courses/13270/grades").status_code == 400
    assert c.get("/api/courses/CMDA/grades").status_code == 400


def test_instructor_key_matches_timetable_and_udc_names():
    assert grades.instructor_key("Smith") == "smith"
    assert grades.instructor_key("JA Smith") == "smith"
    assert grades.instructor_key("M Van Der Berg") == grades.instructor_key("Van Der Berg") == "van der berg"
    assert grades.instructor_key("JA Smith, B Jones") == "smith"
    for value in ("N/A", "TBA", "", None, "Staff"):
        assert grades.instructor_key(value) is None, value
    assert grades.instructor_key("JA Smith Jr") == grades.instructor_key("Dr. Smith") == "smith"
    assert grades.instructor_key("Prof Smith III") == "smith"
    assert grades.last_name("JA Smith") == "Smith" and grades.last_name("N/A") is None


def test_spelling_variants_of_one_professor_merge():
    path, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    conn.execute("UPDATE grades SET instructor='SMITH' WHERE crn='13275'")
    conn.commit()
    g = grades.course_grades(conn, "CMDA-2006")
    smiths = [i for i in g["instructors"] if i["key"] == "smith"]
    assert len(smiths) == 1 and smiths[0]["graded"] == 150 and smiths[0]["terms"] == 2, g["instructors"]


def test_search_carries_the_named_professors_grades_in_the_course():
    import test_web as web_tests
    client, conn = web_tests.make()
    web_tests.seed(conn)
    grades.import_csv(conn, SAMPLE)
    for crn, name in (("13273", "JA Smith"), ("13270", "QZ Nobody")):
        conn.execute("UPDATE sections SET instructor=? WHERE crn=?", (name, crn))
    conn.commit()
    by_crn = {x["crn"]: x for x in client.get("/api/search", params={"q": "CMDA 2006"}).json()["sections"]}
    pg = by_crn["13273"]["prof_grades"]
    assert pg["graded"] == 150 and pg["last_label"] == "Spring 2025", pg
    assert abs(pg["gpa"] - (3.4 * 100 + 3.0 * 50) / 150) < 1e-6, pg
    assert abs(sum(pg["dist"].values()) - 100) < 1e-3, pg
    assert by_crn["13270"]["prof_grades"] is None, by_crn["13270"]
    assert all(x["prof_grades"] is None for c, x in by_crn.items() if c not in ("13273", "13270"))


def test_each_instructor_has_distribution_key_last_term_and_rmp_link():
    path, conn = fresh()
    grades.import_csv(conn, SAMPLE)
    conn.close()
    g = client_for(path).get("/api/courses/CMDA 2006/grades").json()
    smith = {i["name"]: i for i in g["instructors"]}["Smith"]
    assert smith["key"] == "smith" and smith["last_label"] == "Spring 2025", smith
    assert abs(sum(smith["dist"].values()) - 100.0) < 1e-3, smith["dist"]  # shares are rounded to 4 places
    assert smith["rmp_url"] == "https://www.ratemyprofessors.com/search/professors/1349?q=Smith", smith


def test_udc_url_opens_vt_grade_page_filtered_to_the_course():
    import json
    from urllib.parse import urlsplit, parse_qs
    url = grades.udc_url("CS-2114", "Softw Des & Data Structures")
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "udc.vt.edu", "/irdata/data/courses/grades"), url
    assert "&" not in parts.query and " " not in parts.query, url  # the course name is fully encoded
    sel = json.loads(parse_qs(parts.query)["dtmgr"][0])
    assert sel == {"selections": [
        {"field": "subject_code", "values": ["CS"]},
        {"field": "course_number", "values": ["2114 - Softw Des & Data Structures (CS)"], "byName": True}]}, sel


def test_udc_url_without_a_title_still_picks_the_subject():
    import json
    from urllib.parse import urlsplit, parse_qs
    sel = json.loads(parse_qs(urlsplit(grades.udc_url("CMDA-2006", None)).query)["dtmgr"][0])
    assert sel == {"selections": [{"field": "subject_code", "values": ["CMDA"]}]}, sel
    assert grades.udc_url("", "x") is None and grades.udc_url(None, None) is None


def test_search_sections_carry_the_udc_link():
    import test_web as web_tests
    client, conn = web_tests.make()
    web_tests.seed(conn)
    secs = client.get("/api/search", params={"q": "CMDA 2006"}).json()["sections"]
    assert secs and all(x["udc_url"].startswith("https://udc.vt.edu/irdata/data/courses/grades?dtmgr=") for x in secs), secs


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
