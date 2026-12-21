# Server deploy files

Config for the always-on Seatcast server (Oracle Cloud Always Free VM.Standard.E2.1.Micro, Ubuntu 24.04).

| File | Installed at | What it does |
|---|---|---|
| `seatcast-scraper.service` | `/etc/systemd/system/` | Runs `scrape.py --term 202701` as the `seatcast` user, restarts it 30 s after any exit except 3 (VT refused twice: it stays off until `sudo systemctl start seatcast-scraper`), sandboxed so it can only write `/var/lib/seatcast`. Enable it at boot only once it's the one copy polling VT. |
| `seatcast-backup.service` | `/etc/systemd/system/` | Runs `backup.sh` once, as `seatcast`. |
| `seatcast-backup.timer` | `/etc/systemd/system/` | Starts the backup daily at 09:15 UTC (4:15 a.m. EST), within 10 minutes; catches up after downtime. |
| `backup.sh` | used in place, from `/srv/seatcast/app/deploy/` | `db.py backup`, gzip, upload to the Object Storage bucket as `YYYY/MM/<file>.db.gz`, size check, delete the local copy only, ping Healthchecks.io. Refuses to run with under 2 GB free. Never deletes from the bucket. |
| `seatcast-web.service` | `/etc/systemd/system/` | Runs the website (`uvicorn web.app:app`, one worker on `127.0.0.1:8000`) as `seatcast`, sandboxed like the scraper; it writes push subscriptions and watches to the same database. Trusts `X-Forwarded-For` only from Caddy on 127.0.0.1. |
| `Caddyfile` | `/etc/caddy/Caddyfile` | https for `$SEATCAST_DOMAIN` (set in a `caddy.service` drop-in), proxying to the website and adding HSTS. `www` redirects to it. `seatcast.duckdns.org`, the first address, redirects its page there and still answers everything else. |
| `placeholder/index.html` | used in place | The page shown before the website went live; kept as a maintenance page (point the Caddyfile back at it with `root` and `file_server`). |

Settings live in `/etc/seatcast/seatcast.env` (root:seatcast, mode 640), never in this repo:
`BACKUP_NAMESPACE` (the tenancy's Object Storage namespace), `BACKUP_BUCKET` (the bucket name) and `BACKUP_HC_URL` (a Healthchecks.io check: 1 day period, 2 hour grace),
then the alerts variables (`SEATCAST_VAPID_PRIVATE_KEY`, `SEATCAST_VAPID_SUBJECT`, `SEATCAST_USER_AGENT` and `SEATCAST_HEARTBEAT_URL`; see `alerts.py`),
and for email alerts `SEATCAST_SMTP_USER`, `SEATCAST_SMTP_PASSWORD` (a Gmail app password, no spaces) and `SEATCAST_SITE_URL` (see `emails.py`). The database is `/var/lib/seatcast/seatcast.db`.

`backup.sh` uses the OCI CLI from its own virtual environment, `/srv/seatcast/oci-venv`, and signs in as the
machine itself (instance principal: a dynamic group plus a policy), which may only add and read objects in
the backup bucket. No API key is stored on the machine.

Updating the code: `sudo -u seatcast git -C /srv/seatcast/app pull`,
`sudo -u seatcast /srv/seatcast/venv/bin/pip install -r /srv/seatcast/app/requirements.txt`, run the
tests, then `sudo systemctl restart seatcast-scraper` and `sudo systemctl restart seatcast-web`. Copy changed unit files to `/etc/systemd/system/`
and run `sudo systemctl daemon-reload` first. For a Caddyfile change, copy it to `/etc/caddy/Caddyfile`, check it with
`sudo SEATCAST_DOMAIN=seatcast.net caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile`
(only `caddy.service` sets that variable; without it the check fails with a misleading "unrecognized global option"),
then `sudo systemctl reload caddy`.

## Turning on email alerts

1. Pull the code, install the requirements and run the tests, as above.
2. Add the settings from your own machine, with your server and sending address in place of `you@your-server` and
   `you@gmail.com`. Wait for `App password:` before pasting, so it never lands in shell history. It saves only 16 letters:

   ```
   ssh -t you@your-server 'read -rsp "App password: " P; echo; P="${P//[^a-z]/}"; if [ ${#P} -eq 16 ]; then printf "\nSEATCAST_SITE_URL=https://seatcast.net\nSEATCAST_SMTP_USER=you@gmail.com\nSEATCAST_SMTP_PASSWORD=%s\n" "$P" | sudo tee -a /etc/seatcast/seatcast.env >/dev/null && echo "Saved"; else echo "That was not 16 letters. Nothing saved, run it again."; fi'
   ```
3. Check them as the service user, without printing them:
   `sudo -u seatcast bash -c 'set -a; . /etc/seatcast/seatcast.env; cd /srv/seatcast/app; /srv/seatcast/venv/bin/python alerts.py test-email YOUR_ADDRESS'`.
   Try a `vt.edu` address and a Gmail one, and look in spam too.
4. Restart both services. The scraper log then says `email alerts are on`.

To turn email off, remove the password line and restart both.
