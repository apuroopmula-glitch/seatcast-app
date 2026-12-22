"""Read the Timetable's meeting text into days and times, to tell whether two sections overlap."""

import re

_TIME = r"(1[0-2]|0?[1-9]):([0-5][0-9])([AP])M"
_MEETING = re.compile(rf"([A-Z](?: [A-Z])*) {_TIME} {_TIME}(?: (.*))?")
_DAYS = "MTWRFSU"  # R is Thursday, S Saturday, U Sunday


def _minute(hour: str, minute: str, half: str) -> int:
    """Minutes since midnight. 12 is the first hour of its half of the day, not the last."""
    return (int(hour) % 12 + (12 if half == "P" else 0)) * 60 + int(minute)


def slots(text) -> tuple:
    """(slots, sure): each slot is [day, start, end, place], in minutes since midnight, place as VT
    writes it ("" when it doesn't). sure is False when any part couldn't be read, so an unread time is
    never mistaken for a free one."""
    found, sure = [], True
    for meeting in (text or "").split(" | "):
        if not meeting or (meeting.startswith("(ARR)") and ":" not in meeting):
            continue  # no set time
        hit = _MEETING.fullmatch(meeting)
        start, end = (_minute(*hit.group(2, 3, 4)), _minute(*hit.group(5, 6, 7))) if hit else (0, 0)
        if end <= start:
            sure = False
            continue
        days = hit.group(1).split()
        found += [[day, start, end, hit.group(8) or ""] for day in days if day in _DAYS]
        sure = sure and all(day in _DAYS for day in days)
    return found, sure


def parse(text) -> tuple:
    """slots() without the places: each slot is (day, start, end), as overlap() compares them."""
    found, sure = slots(text)
    return [(day, start, end) for day, start, end, _ in found], sure


def overlap(a, b) -> bool:
    """Whether two lists of slots share a day and cross. Ending as the other starts is fine."""
    return any(d1 == d2 and s1 < e2 and s2 < e1 for d1, s1, e1 in a for d2, s2, e2 in b)
