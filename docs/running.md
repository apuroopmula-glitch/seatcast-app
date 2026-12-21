# Running Seatcast

Setup, commands and settings for the scraper, alerts, grade import and website. What Seatcast is and how it works: [README](../README.md).

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

The scraper needs macOS or Linux (its lock uses `fcntl`).

## Scraper

```bash
python scrape.py --once --term 202701 --subjects CMDA,CS   # quick test
python scrape.py --once --term 202701                      # one full sweep (all ~150 subjects)
python scrape.py --term 202701                             # keep running, a sweep every 10 min
```

Query and back up the data:

```bash
python db.py stats
python db.py history 13270
python db.py backup ~/seatcast-backups       # safe while the scraper is running
```

Options: `--term` is required (`202701` is Spring 2027). `--interval` is minutes between
sweeps (default 10, minimum 5), `--night-interval` minutes between sweeps from 1 to 6 a.m.
Eastern (default 60, never faster than `--interval`), `--delay` seconds between requests
(default 3, minimum 2), and `--catalog-hours` how often to re-download the full section list
(default 6). `--subjects` takes comma-separated codes; an unknown code stops it with exit 2.
After the last day to add (Jan 25, 2027 for Spring), restart it with `--interval 60`.

A bad page or a failed request skips that subject for one sweep and is logged. It never
stops the scraper, and if VT can't be reached at startup it retries every 10 minutes.

A 403 or 429 is different: the sweep ends and the scraper pauses at least an hour. A second one
in a row, or one on the search form at startup, makes it exit with status 3, so a supervisor must
not restart it on that status (see [Keep it running](#keep-it-running)). The pause is longer if
VT's `Retry-After` asks. Five failed subjects in a row also end a sweep.

Set `SEATCAST_USER_AGENT` to add a contact to the User-Agent, and read VT's
[acceptable use standard](https://www.vt.edu/acceptable-use.html) and
[Policy 7000](https://policies.vt.edu/7000.pdf) before running it.

In the data, a section that goes `full` and then `removed` at the next full-list refresh was
dropped from the Timetable, not filled.

## Website

```bash
SEATCAST_DB=./seatcast.db uvicorn web.app:app --host 127.0.0.1 --port 8000
```

It creates the database if there isn't one, and reads whatever the scraper has collected in the
same file. With an empty database the page loads but every search says no sections were found.
Phone and email alerts stay off until their settings below exist. `SEATCAST_TERM` picks the
term it serves (default `202701`).

## Seat alerts

When a watched full section opens, the scraper re-checks that one CRN on the Timetable and,
if it's still open, sends each watcher a web push notification, an email, or both. Alerts
come within about 10 minutes (up to about an hour from 1 to 6 a.m.), only when a full section opens, at most
once per watch every 30 minutes, until the term's last day to add. Each notification says the
seat may already be taken and links to HokieSPA: students always register themselves.
Capacity-0 sections can't be watched, since their seats are held by another section or the
department.

Students turn alerts on and tap Watch on the website. On iPhone, notifications need iOS 16.4 or
newer and the site added to the home screen; email works anywhere. There is no account: a watch
belongs to a browser's push subscription, a confirmed email address, or both.

Settings, as environment variables. They are secrets: keep them out of git and logs.

- `SEATCAST_VAPID_PRIVATE_KEY` and `SEATCAST_VAPID_SUBJECT` (a contact such as
  `mailto:you@example.com`): web push signing. With both set, alerts are on; otherwise the
  log says `push alerts are off`.
- `SEATCAST_SMTP_USER` and `SEATCAST_SMTP_PASSWORD`: the account that sends email alerts and sign-up
  codes (Gmail with an app password by default; the rest is in `emails.py`). Without both, email is off.
  Addresses are deleted when a student turns email off or after the last day to add, and `db.py backup`
  leaves them out.
- `SEATCAST_SITE_URL`: the site's address, for links in emails (default `https://seatcast.net`, so set
  it for your own copy).
- `SEATCAST_HEARTBEAT_URL`: a [Healthchecks.io](https://healthchecks.io) ping URL. The scraper
  pings it after good sweeps (and every 10 minutes while it waits), and reports there when VT
  says stop, so you hear about both a stopped scraper and a block.

```bash
pip install -r requirements.txt     # adds pywebpush
python alerts.py vapid-keys         # once, ever: new keys break every existing subscription
python alerts.py test-ops           # checks SEATCAST_HEARTBEAT_URL end to end
python alerts.py test-push --device 1       # sends a test notification to a saved device
python alerts.py test-email you@example.com # sends a test email
python alerts.py watch add 13273 --term 202701 --device 1   # watch from a saved device (testing)
python alerts.py watch list
python alerts.py watch stop 1
python db.py stats                  # now also counts devices, watches and alerts sent
```

## History charts and grade history

Each section in the search results has an **Open/full history** panel: a strip chart of when it was open (green) and full (red) since Seatcast first saw it, how many times it reopened, how long it stayed open, and its recent changes. It reads the `snapshots` the scraper already writes (`GET /api/sections/{crn}/history`). Times are within about 10 minutes, since a change happened somewhere between two checks.

Each course heading has a **Grade history** panel: average GPA by term, the A/B/C/D/F distribution and instructors, from Virginia Tech's University Data Commons (`GET /api/courses/{course}/grades`). Seatcast never fetches grades itself. The [UDC grade page](https://udc.vt.edu/irdata/data/courses/grades) has no export button, so copy a course's table into a CSV or Excel file (`tests/fixtures/grades-sample.csv` shows the columns), then load it:

```bash
SEATCAST_DB=/path/to/seatcast.db python grades.py import grades.csv   # or grades.xlsx
```

Re-importing replaces each course's rows for the terms in the file, so files can be loaded one subject at a time.

## Keep it running

It only collects while it runs, and a sleeping laptop collects nothing.

- **Stopgap on a Mac:** `caffeinate -s python scrape.py --term 202701` keeps the Mac
  awake while it's plugged in. Closing a MacBook's lid still puts it to sleep.
- **Better:** run it on one always-on machine (a home desktop, a Raspberry Pi, or a
  small cloud VM) under a supervisor that restarts it after a crash or reboot. On Linux,
  a systemd service works:

  ```ini
  # /etc/systemd/system/seatcast.service
  [Unit]
  Description=Seatcast scraper
  Wants=network-online.target
  After=network-online.target

  [Service]
  User=you
  WorkingDirectory=/home/you/Seatcast
  ExecStart=/home/you/Seatcast/.venv/bin/python scrape.py --term 202701
  Restart=always
  RestartSec=60
  RestartPreventExitStatus=3

  [Install]
  WantedBy=multi-user.target
  ```

  Then `sudo systemctl enable --now seatcast`, and `journalctl -u seatcast -f` shows the log.
  `RestartPreventExitStatus=3` keeps it stopped after VT has said stop twice.
- The live server's own units, backups and https setup are in [`deploy/`](../deploy/README.md).
- Run one copy at a time, against one database file. A second copy exits at once
  (`pgrep -fl scrape.py` shows what's running).
- Keep the live database out of synced folders (iCloud Drive, including a synced
  Documents folder, Dropbox, OneDrive). Sync tools can copy the `.db` file and its `-wal`
  file at different moments and leave a broken copy. Set `SEATCAST_DB=/path/to/seatcast.db`
  to put it elsewhere.
- Back it up off the machine once a day, for example with this cron line, and copy the
  backup folder somewhere else (a synced folder is fine for backups):
  `0 4 * * * cd /home/you/Seatcast && .venv/bin/python db.py backup ~/seatcast-backups`
