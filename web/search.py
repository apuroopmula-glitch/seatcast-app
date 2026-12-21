"""Turn what a student typed into a kind of search: CRN, course, subject or title."""

import re

MESSAGE = "Type a course like CMDA 2006, a subject like CMDA, or a 5-digit CRN."

CRN = re.compile(r"[0-9]{5}")
_COURSE = re.compile(r"([A-Z]{2,4})[ -]?([0-9]{4})")
_SUBJECT = re.compile(r"[A-Z]{2,4}")


def parse_query(q: str) -> tuple:
    """Return (kind, value): ("crn", "13270"), ("course", "CMDA-2006"), ("subject", "CMDA") or
    ("title", text). Raises ValueError with a message a student can act on."""
    q = (q or "").strip().upper()
    if len(q) < 2 or len(q) > 60 or any(ord(ch) < 32 or ord(ch) == 127 for ch in q):
        raise ValueError(MESSAGE)
    if CRN.fullmatch(q):
        return "crn", q
    m = _COURSE.fullmatch(q)
    if m:
        return "course", f"{m.group(1)}-{m.group(2)}"
    if _SUBJECT.fullmatch(q):
        return "subject", q
    if len(q) < 3:
        raise ValueError(MESSAGE)
    return "title", q
