"""Offline tests for the schedule's rules (web/static/plan.js): runs test_plan.js in Node, then compares
the page's overlap rule with the server's. No network. Skipped when Node isn't installed.

Usage
  python test_plan.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import json
import shutil
import subprocess
import sys

import test_collection_fixes as base
from test_collection_fixes import CATALOG, CODE, db, made_up

from web import schedule

NODE = shutil.which("node")

# The saved sections only ever overlap at identical hours. These meet them every other way: touching at
# both ends, across one end, inside and around.
ODD = ["M W 3:45PM 4:00PM", "T R 1:00PM 2:30PM", "W 3:00PM 3:10PM | T 8:00AM 8:00PM"]

# Reads sections from stdin and prints {crn: [the CRNs Plan.clashes finds for it]}.
CLASHES = """
const Plan = require(process.argv[1]);
const sections = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const found = sections.map((s) => [s.crn, Plan.clashes(s, sections).map((c) => c.section.crn)]);
console.log(JSON.stringify(Object.fromEntries(found)));
"""


def node(*args, stdin=None) -> str:
    r = subprocess.run([NODE, *map(str, args)], input=stdin, capture_output=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def test_rules():
    print(node(CODE / "tests" / "test_plan.js"), end="")


def test_clashes_agree_with_the_server():
    """The overlap rule is written twice, so both copies answer for every pair of saved CMDA sections.
    Only overlap() counts two sections of one class: a student takes one of them, so clashes() skips it."""
    assert len(CATALOG) == 57
    rows = CATALOG + [{**s, "meetings": odd} for s, odd in zip(made_up("ODD", len(ODD)), ODD)]
    slots = {s["crn"]: schedule.parse(s["meetings"])[0] for s in rows}
    want = {a["crn"]: [b["crn"] for b in rows if db.class_key(a) != db.class_key(b)
                       and schedule.overlap(slots[a["crn"]], slots[b["crn"]])] for a in rows}
    assert sum(map(len, want.values())) == 150, want  # 75 pairs, seen from both sides
    sections = [{"crn": s["crn"], "course": s["course"], "title": s["title"], "type": s["schedule_type"],
                 "slots": [[*slot, ""] for slot in slots[s["crn"]]]} for s in rows]
    got = json.loads(node("-e", CLASHES, CODE / "web" / "static" / "plan.js", stdin=json.dumps(sections)))
    assert got == want, got


if __name__ == "__main__":
    if NODE is None:
        print("skipped: Node isn't installed, so web/static/plan.js wasn't tested")
        sys.exit(0)
    sys.exit(base.run_tests(globals(), sys.argv))
