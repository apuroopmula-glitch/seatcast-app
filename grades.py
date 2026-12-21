"""Course grade history from Virginia Tech's University Data Commons (UDC).

Seatcast never fetches grades itself. Copy a course's table (CSV or Excel) from
https://udc.vt.edu/irdata/data/courses/grades in a browser, then:

  python grades.py import grades.csv      # or grades.xlsx; SEATCAST_DB picks the database

Re-importing replaces each course's rows for the terms in the file, so files can be loaded
one subject at a time.
"""

import argparse
import csv
import json
import re
import sqlite3
import sys
import zipfile
from collections import Counter
from urllib.parse import quote
from pathlib import Path

import db

SOURCE = "Virginia Tech University Data Commons"

# Short names for the letter columns, in order; each maps to a UDC header like "A- (%)".
LETTERS = [("a", "A"), ("a_minus", "A-"), ("b_plus", "B+"), ("b", "B"), ("b_minus", "B-"),
           ("c_plus", "C+"), ("c", "C"), ("c_minus", "C-"), ("d_plus", "D+"), ("d", "D"),
           ("d_minus", "D-"), ("f", "F")]
GROUP = {"a": "A", "a_minus": "A", "b_plus": "B", "b": "B", "b_minus": "B", "c_plus": "C", "c": "C",
         "c_minus": "C", "d_plus": "D", "d": "D", "d_minus": "D", "f": "F"}

# Month each term starts in, and how many years after the academic year's first calendar year it
# falls. VT's academic year starts with summer: 2026-27 is Summer 2026, Fall 2026, Winter, Spring 2027.
_TERMS = {"summer i": ("06", 0), "summer ii": ("07", 0), "fall": ("09", 0), "winter": ("12", 0),
          "spring": ("01", 1)}


def term_key(academic_year: str, term: str) -> tuple:
    """("2024-25", "Fall") -> ("202409", "Fall 2024"); Spring falls in 2025, Summer in 2024."""
    m = re.fullmatch(r"\s*(\d{4})\s*-\s*(\d{2,4})\s*", academic_year or "")
    name = " ".join((term or "").split())
    if not m or name.lower() not in _TERMS:
        raise ValueError(f"Unknown academic year or term: {academic_year!r} {term!r}")
    month, offset = _TERMS[name.lower()]
    year = int(m.group(1)) + offset
    return f"{year}{month}", f"{name} {year}"


def _norm(header: str) -> str:
    header = (header or "").lower().replace("\u2212", "-").replace("\u2013", "-")  # the live table writes A− with U+2212
    return re.sub(r"[^a-z0-9+-]", "", header)


_WANTED = {"academicyear": "year", "term": "term", "subject": "subject", "courseno": "number",
           "coursetitle": "title", "instructor": "instructor", "gpa": "gpa", "withdraws": "withdrawals",
           "gradedenrollment": "graded", "crn": "crn"}
_WANTED.update({_norm(f"{label} (%)"): key for key, label in LETTERS})
_REQUIRED = {"year", "term", "subject", "number", "crn", "gpa", "graded"} | {k for k, _ in LETTERS}


def _num(text, kind=float):
    text = (text or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return kind(float(text))
    except ValueError:
        raise ValueError(f"not a number: {text!r}") from None


def _cell(value) -> str:
    """An Excel cell as the text a CSV would hold: 13270.0 -> "13270", None -> ""."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _lines(path):
    """(line number, cells) for every row of a .csv, .xlsx or .xlsm file, cells as text."""
    path = Path(path)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError:
            raise ValueError("reading Excel files needs openpyxl (pip install -r requirements.txt), "
                             "or save the file as CSV") from None
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for n, row in enumerate(book.worksheets[0].iter_rows(values_only=True), start=1):
                yield n, [_cell(v) for v in row]
        finally:
            book.close()
        return
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        for line in reader:
            yield reader.line_num, line


def import_csv(conn, path) -> int:
    """Load a UDC grade export (.csv or .xlsx). Rows above the header (a report title) are skipped.
    Raises ValueError, writing nothing, on a missing column or a bad row. Returns rows loaded."""
    cols, rows, seen = None, [], {}
    for n, line in _lines(path):
        if not any(cell.strip() for cell in line):
            continue
        if cols is None:
            found = {_WANTED[_norm(h)]: i for i, h in enumerate(line) if _norm(h) in _WANTED}
            if "crn" in found and "gpa" in found:  # the header row
                missing = _REQUIRED - found.keys()
                if missing:
                    raise ValueError("Not a UDC grade file: missing " + ", ".join(sorted(missing)))
                cols = found
            elif n >= 20:
                break
            continue
        try:
            row = _row(line, cols)
        except ValueError as e:
            raise ValueError(f"line {n}: {e}") from None
        key = (row["term"], row["crn"])
        if key not in seen:
            seen[key] = row
            rows.append(row)
            continue
        # A co-taught section is listed once per instructor with the same numbers: merge the names.
        first = seen[key]
        if any(first[k] != row[k] for k in row if k not in ("instructor", "loaded_at")):
            raise ValueError(f"line {n}: CRN {key[1]} appears twice for one term with different numbers")
        names = [x for x in (first["instructor"] or "").split(", ") if x]
        if row["instructor"] and row["instructor"] not in names:
            first["instructor"] = ", ".join(names + [row["instructor"]])
    if cols is None:
        raise ValueError("Not a UDC grade file: no header row with CRN and GPA columns")
    with conn:  # one transaction: all or nothing
        for term, course in {(r["term"], r["course"]) for r in rows}:  # files may cover one subject
            conn.execute("DELETE FROM grades WHERE term=? AND course=?", (term, course))
        names = list(rows[0]) if rows else []
        try:
            conn.executemany(f"INSERT INTO grades ({', '.join(names)}) VALUES "
                             f"({', '.join(':' + n for n in names)})", rows)
        except sqlite3.IntegrityError as e:  # a CRN already loaded under another course
            raise ValueError(f"CRN clash with rows already loaded: {e}") from None
    return len(rows)


def _row(line, cols) -> dict:
    get = lambda k: line[cols[k]].strip() if k in cols and cols[k] < len(line) else ""
    term, label = term_key(get("year"), get("term"))
    if not get("crn"):
        raise ValueError("blank CRN")
    return {
        "term": term, "term_label": label,
        "course": f"{get('subject').upper()}-{get('number')}", "title": get("title") or None,
        "crn": get("crn"), "instructor": get("instructor") or None, "gpa": _num(get("gpa")),
        **{k: _num(get(k)) for k, _ in LETTERS},
        "withdrawals": _num(get("withdrawals"), int), "graded": _num(get("graded"), int),
        "loaded_at": db.now_iso(),
    }


def _combine(rows) -> dict:
    """GPA, letter-group shares (percent) and totals for rows, weighted by graded students."""
    graded = sum(r["graded"] or 0 for r in rows)
    dist = {g: 0.0 for g in "ABCDF"}
    if not graded:
        return {"gpa": None, "graded": 0, "dist": dist}
    gpa_rows = [r for r in rows if r["gpa"] is not None and r["graded"]]
    gpa_n = sum(r["graded"] for r in gpa_rows)
    letter_rows = [r for r in rows if r["graded"] and any(r[k] is not None for k, _ in LETTERS)]
    letter_n = sum(r["graded"] for r in letter_rows)  # same denominator rule as the GPA
    for r in letter_rows:
        for key, _ in LETTERS:
            dist[GROUP[key]] += (r[key] or 0) * r["graded"] / letter_n
    return {"gpa": sum(r["gpa"] * r["graded"] for r in gpa_rows) / gpa_n if gpa_n else None,
            "graded": graded, "dist": {g: round(v, 4) for g, v in dist.items()}}


_PLACEHOLDERS = {"", "n/a", "tba", "tbd", "staff"}
_TITLES = {"dr", "dr.", "prof", "prof.", "professor"}
_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}


def named(value) -> list:
    """The real names in an instructor field, split on commas or semicolons, placeholders (N/A, TBA, Staff) left out."""
    parts = (" ".join(p.split()) for p in re.split(r"[,;]", value or ""))
    return [p for p in parts if p.lower() not in _PLACEHOLDERS]


def last_name(value):
    """The first instructor's last name as written: "JA Smith Jr" and "Dr. Smith" give "Smith". None for placeholders.
    One rule for the Rate My Professors search and the grade match, so the two always agree."""
    names = named(value)
    if not names:
        return None
    words = names[0].split()
    while len(words) > 1 and words[0].lower() in _TITLES:
        words.pop(0)
    while len(words) > 1 and re.fullmatch(r"[A-Z]{1,3}\.?", words[0]):  # VT writes initials first: "JA Smith"
        words.pop(0)
    while len(words) > 1 and words[-1].lower() in _SUFFIXES:
        words.pop()
    return " ".join(words)


def instructor_key(value):
    """A last-name key that matches the Timetable's "JA Smith" to the grade table's "Smith".
    Same-last-name professors in one course share a key; co-taught sections match on the first name."""
    name = last_name(value)
    return name.lower() if name else None


def _people(rows) -> dict:
    """Rows per professor key; co-taught rows ("Kim, Park") count for each. Spelling variants share a key."""
    people = {}
    for r in rows:
        for name in named(r["instructor"]):
            people.setdefault(instructor_key(name), []).append((name, r))
    return people


def _person(key, pairs) -> dict:
    rows = [r for _, r in pairs]
    return {"key": key, "terms": len({r["term"] for r in rows}),
            "last_label": max(rows, key=lambda r: r["term"])["term_label"], **_combine(rows)}


def professor_grades(conn, course: str, key):
    """One professor's grades in one course (GPA, A-F shares, students, newest term), or None without history."""
    if not key:
        return None
    rows = conn.execute("SELECT * FROM grades WHERE course=? ORDER BY term, crn", (course,)).fetchall()
    pairs = _people(rows).get(key)
    return _person(key, pairs) if pairs else None


UDC_GRADES = "https://udc.vt.edu/irdata/data/courses/grades"


def udc_url(course, title):
    """A link that opens VT's UDC grade page filtered to one course ("CS-2114").
    UDC reads its filters from ?dtmgr= (not documented, so it could change).
    The course must be written exactly as UDC lists it, "2114 - <title> (CS)"; without a title only the subject is set."""
    subject, _, number = (course or "").partition("-")
    if not subject:
        return None
    selections = [{"field": "subject_code", "values": [subject]}]
    if number and title:
        selections.append({"field": "course_number", "values": [f"{number} - {title.strip()} ({subject})"], "byName": True})
    return UDC_GRADES + "?dtmgr=" + quote(json.dumps({"selections": selections}, separators=(",", ":")), safe="")


def course_grades(conn, course: str) -> dict:
    """Grade history for "CMDA-2006": per term (oldest first), overall, and per instructor."""
    rows = conn.execute("SELECT * FROM grades WHERE course=? ORDER BY term, crn", (course,)).fetchall()
    terms, by_term = [], {}
    for r in rows:
        by_term.setdefault((r["term"], r["term_label"]), []).append(r)
    for (term, label), group in by_term.items():
        terms.append({"term": term, "label": label, "sections": len(group),
                      "withdrawals": sum(r["withdrawals"] or 0 for r in group), **_combine(group)})
    instructors = []
    for key, pairs in _people(rows).items():
        spellings = Counter(name for name, _ in pairs)
        instructors.append({"name": spellings.most_common(1)[0][0], **_person(key, pairs)})
    instructors.sort(key=lambda i: (-i["graded"], i["name"]))
    return {"course": course.replace("-", " "), "source": SOURCE, "terms": terms,
            "overall": _combine(rows) if rows else None, "instructors": instructors}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="load a UDC grade distribution export (.csv or .xlsx)")
    imp.add_argument("csv", type=Path)
    args = parser.parse_args(argv)
    conn = db.connect()
    try:
        n = import_csv(conn, args.csv)
    except (ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile, OSError) as e:
        hint = " Save the file as UTF-8 CSV and try again." if isinstance(e, UnicodeDecodeError) else ""
        print(f"{args.csv}: {e}.{hint}", file=sys.stderr)
        return 1
    print(f"Loaded {n} section rows into {db.DB_PATH}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
