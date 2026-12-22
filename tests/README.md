# Offline tests and saved VT pages

No network: the tests feed saved Timetable pages to the scraper and use temporary databases,
never the live one. Run them from the project folder:

```bash
python tests/test_collection_fixes.py . tests/fixtures   # 27 tests: sweeps, bad pages, removed sections, backups
python tests/test_scraper_safety.py . tests/fixtures     # 16 tests: one copy, --term, blocks, delay, recheck, nights
python tests/test_alerts.py . tests/fixtures             # 32 tests: ops pings, watches, web push (needs pywebpush)
python tests/test_deploy.py . tests/fixtures             # 15 tests: backup.sh against fake oci, curl and df; unit files
python tests/test_email.py . tests/fixtures              # 52 tests: email sign-up and its limits, sending through a fake mail server, linked devices, stop links, forgetting addresses
python tests/test_web.py . tests/fixtures                # 60 tests: the website's API, limits, headers and section history (needs fastapi, httpx)
python tests/test_alternatives.py . tests/fixtures       # 32 tests: meeting times, overlaps and a full section's other open sections (needs fastapi, httpx)
python tests/test_schedule.py . tests/fixtures           # 23 tests: section times, and the lookup behind Your schedule (needs fastapi, httpx)
python tests/test_plan.py . tests/fixtures               # 2 tests: runs the 40 schedule-rule checks in test_plan.js (needs Node.js)
python tests/test_rmp.py . tests/fixtures                # 8 tests: the Rate My Professors link-out (needs fastapi, httpx)
python tests/test_grades.py . tests/fixtures             # 22 tests: the grade CSV and Excel importer, course grades API and per-professor grades
python tests/test_alerts.py . tests/fixtures test_alert_copy   # run only the tests you name
```

- The test files aren't pytest files: each takes the code folder and the fixtures folder as
  arguments, then optional test names. `test_collection_fixes.py` also holds the shared harness
  (`run_tests`, `FakeTT`, `FakeHTTP`, `Resp`), which the other suites import. The harness clears
  `SEATCAST_HEARTBEAT_URL` and the VAPID variables, so no test reaches Healthchecks.io or a push
  service, and every date-sensitive test passes an explicit time.

Fixtures, saved on Dec 17, 2026 from selfservice.banner.vt.edu (term 202701 = Spring 2027, campus 0 = Blacksburg).
The pages are Virginia Tech's, kept only as parser test data; all but the form have their scripts removed:

- `fixtures/form.html`: search form (terms, 150 subject codes)
- `fixtures/cmda_all_202701.html`: CMDA, all sections (57, including 4 "Additional Times" rows)
- `fixtures/cmda_open_202701.html`: CMDA, open only (10)
- `fixtures/no_sections_found.html`: the "NO SECTIONS FOUND FOR THIS INQUIRY." page (it also says "problem with your request")
- `fixtures/crn_13270_open_only_202701.html`: one-CRN CMDA search with "open only" for CRN 13270 (open: one row)
- `fixtures/crn_13273_open_only_202701.html`: the same for CRN 13273 (full: the NO SECTIONS FOUND page)
- `fixtures/grades-sample.csv`: made-up grade rows in the University Data Commons columns
