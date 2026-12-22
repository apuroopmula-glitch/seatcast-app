<p align="center">
  <img src="docs/brand/seatcast-logo.svg" width="88" alt="Seatcast logo: three theater seats, the middle one green and sending a signal">
</p>

<h1 align="center">Seatcast</h1>

<p align="center">
  Free seat alerts for Virginia Tech classes, with the open and full history behind them.<br>
  <b><a href="https://seatcast.net">seatcast.net</a></b>
</p>

<p align="center">
  <img src="docs/images/demo.gif" width="760" alt="Demo: searching MATH 2204, opening a section's open and full history and the course's grade history, then watching a full section by email until its ticket appears">
</p>

When a class is full at Virginia Tech, you refresh the timetable and hope. Seatcast does that for you. It checks every Spring 2027 section about every 10 minutes (hourly from 1 to 6 a.m.) and tells you when a full one you're watching opens.

It also keeps what it sees. Virginia Tech's public timetable only shows whether a section is open or full right now, so Seatcast records each change and shows when a section filled, how often it reopened and how long it stayed open.

As of December 21, 2026 it tracks about 10,900 sections, 7,300 of them with a capacity above 0, and has been collecting around the clock since December 17. The public beta is planned for January 12, 2027.

I'm Apuroop Mula, a Computational Modeling and Data Analytics (CMDA) student at Virginia Tech, and I'm building this over winter break.

*Not affiliated with or endorsed by Virginia Tech.*

## What it does

| Search by course, subject, CRN or title | See when a section opened and filled |
|:---:|:---:|
| <img src="docs/images/search.png" width="300" alt="Phone search results for MATH 2204: 3 of 21 sections are open, and each full one has a Watch button"> | <img src="docs/images/history.png" width="300" alt="Open and full history of one section: reopened 4 times, open 12% of the time, with a list of recent changes"> |
| **GPA and A to F split by term** | **A ticket for each full section you watch** |
| <img src="docs/images/grades.png" width="300" alt="Grade history for MATH 2204: average GPA, A to F distribution and GPA by term"> | <img src="docs/images/ticket.png" width="300" alt="A ticket for a watched full section, waiting for it to open"> |

**Plan your week around the section you want**

<img src="docs/images/schedule.png" width="760" alt="Your schedule: four classes on a week calendar, with a watched MATH 2204 section that overlaps CS 2114 on Monday in red and two open sections that fit instead in green">

- **Alerts by phone notification, email or both.** They usually arrive within about 10 minutes of a seat opening, or up to about an hour overnight. There's no account to make.
- **Other open sections.** Search a full section's CRN and Seatcast lists the open ones of the same class that don't overlap your schedule or your other watches.
- **Schedule builder.** Put your classes on a week calendar and see whether a section you're watching would fit, or which open one fits instead. The plan stays in your browser, and its CRNs copy in one tap for HokieSPA.
- **Grade history** for 20 popular courses and every CMDA and CS course, with links to Virginia Tech's own grade page for the rest.
- **A Chrome extension**, [Seatcast tab](extension/README.md), that keeps a course's sections and your saved CRNs beside Virginia Tech's grade and registration pages. Its Chrome Web Store listing is in review.

Seatcast never registers anyone. Alerts link to HokieSPA, where students register themselves.

## How it works

```mermaid
flowchart TB
    VT["VT Timetable of Classes<br>(public page)"] -->|"one subject at a time,<br>every 10 min"| S["Scraper<br>scrape.py"]
    S -->|"changes only"| DB[("SQLite")]
    S -->|"full section opened"| R{"Still open?<br>re-check that CRN"}
    R -->|yes| N["Web push and email"]
    UDC["VT grade data<br>(copied in a browser)"] -->|grades.py| DB
    DB <--> W["Website<br>FastAPI"]
    W <--> U["Student's browser"]
    N --> U
```

1. **Collect.** For each of about 150 subjects, the scraper asks the timetable which sections are open. A known section missing from that list is full. Every 6 hours it also downloads the full section lists, to find new sections and spot cancelled ones.
2. **Record changes.** A row is written only when a section is first seen, opens, fills, changes capacity or is dropped. Each row stores the check that saw the change and the one before it, so the data says "between 4:59 and 5:09 PM" instead of pretending to know the minute.
3. **Alert.** When a watched section flips from full to open, Seatcast checks that one section again, then sends the alert. A watch goes quiet for 30 minutes after an alert, and ends on the last day to add.

### Problems worth solving

- **No seat counts.** The public page shows capacity but never seats remaining. Seatcast works out open and full from which sections appear in the open-only list, and says so rather than guessing at counts.
- **One bad response could alert everyone.** An empty page would make a whole subject look full, then open again on the next check. When a subject suddenly has no open sections, Seatcast asks once more before recording it.
- **Silence isn't data.** Every check of every subject is logged, failed ones included, so a gap in collection never looks like "nothing changed".
- **"Full" isn't always full.** Sections with a capacity of 0 hold their seats elsewhere, for example under a cross-listed course. They're labeled separately and can't be watched.
- **Little personal data to lose.** There are no accounts, passwords or names. The keys that identify a browser and the email codes are stored only as hashes; what Seatcast does keep is the push subscription needed to notify a browser. An email address is kept only once it's confirmed, is left out of backups, and is deleted when email alerts are turned off or after the last day to add.

### Going easy on Virginia Tech's servers

Seatcast reads public pages only, with no login. It sends one request at a time, waits 3 seconds after each response, and slows to hourly from 1 to 6 a.m. The code refuses to go faster than set minimums. The first time the server answers "stop" (403 or 429), the sweep ends and the scraper waits at least an hour.

## Built with

| Part | Tools |
|---|---|
| Scraper | Python, requests, pandas, lxml |
| Data | SQLite in WAL mode, shared by the scraper and the website |
| Website | FastAPI, with plain HTML, CSS and JavaScript and no build step |
| Alerts | Web Push (VAPID) through a service worker, and email over SMTP |
| Extension | Chrome Manifest V3, plain JavaScript |
| Hosting | One free Oracle Cloud machine: Ubuntu, systemd, Caddy for https, daily backups to object storage, uptime alerts from Healthchecks.io |
| Tests | 289 offline Python tests, using saved timetable pages, plus 40 for the schedule rules and 22 for the extension |

## Run it yourself

You need Python 3.12 or newer on macOS or Linux, and Node.js for the schedule and extension tests.

```bash
git clone https://github.com/apuroopmula-glitch/seatcast-app.git
cd seatcast-app
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# collect one subject from the live timetable
python scrape.py --once --term 202701 --subjects CMDA

# start the website, then open http://127.0.0.1:8000
uvicorn web.app:app --port 8000
```

Run the tests, which never touch the network:

```bash
for t in tests/test_*.py; do python "$t" . tests/fixtures; done
node --test extension/tests/*.test.mjs
```

[Running Seatcast](docs/running.md) covers the options, alert settings and grade import. [deploy/](deploy/README.md) has the server setup.

## What's next

- **January 2027:** public beta, before the first week of classes.
- **April 2027:** full launch, in time for Fall 2027 add/drop, which should give the first complete record of how fast sections fill.
- **After that:** predictions of how fast a section fills and how likely a full one is to reopen. Their accuracy against the next semester will be reported here.

## Data sources and credits

- **Sections and open or full status:** Virginia Tech's public [Timetable of Classes](https://selfservice.banner.vt.edu/ssb/HZSKVTSC.P_DispRequest).
- **Grades:** Virginia Tech's [University Data Commons](https://udc.vt.edu/irdata/data/courses/grades), copied from the public page in a browser, then imported. Seatcast itself never fetches it.
- **Professor ratings:** none are stored or shown. Seatcast only links to a Rate My Professors search.
- **Timetable request format:** learned from [vt-timetable](https://pypi.org/project/vt-timetable/) (MIT License).
- **Display font:** Big Shoulders Display ([SIL Open Font License](web/static/fonts/OFL.txt)).

The demo and screenshots show the live site on December 21, 2026. The email sign-up and the watch in them use a stand-in address and simulated replies.
