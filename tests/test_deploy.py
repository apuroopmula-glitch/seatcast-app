"""Offline checks for the server deploy files in deploy/: the systemd units, the backup script
(run against fake oci, curl, df and python), the Caddyfile and the placeholder page. No network.

Usage
  python test_deploy.py CODE_DIR FIXTURES_DIR [test_name ...]
"""

import configparser
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import test_collection_fixes as base

DEPLOY = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve() / "deploy"
HC_URL = "https://hc.example/ping/abc"


def unit(name):
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read_string((DEPLOY / name).read_text())
    return cp


def _script(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run_backup(oci_size="match", free_kb=20_000_000, python_fails=False, leftover=False, db_bytes=4096):
    tmp = Path(tempfile.mkdtemp(prefix="seatcast-deploy-"))
    fake, staging = tmp / "bin", tmp / "staging"
    fake.mkdir()
    staging.mkdir()
    _script(fake / "oci", f"""
echo "$*" >> "{tmp}/oci.log"
arg() {{ while [ $# -gt 0 ]; do [ "$1" = "$want" ] && {{ echo "$2"; return; }}; shift; done; }}
if [ "$1 $2 $3" = "os object put" ]; then want=--file; f=$(arg "$@"); wc -c < "$f" | tr -d ' ' > "{tmp}/size"; exit 0; fi
if [ "$1 $2 $3" = "os object head" ]; then
  size=$(cat "{tmp}/size")
  [ "{oci_size}" = short ] && size=$((size - 1))
  echo "$size"
  exit 0
fi
exit 1
""")
    _script(fake / "curl", f"""
last="${{@: -1}}"
case " $* " in *" --data-raw "*) echo "POST ${{last#{HC_URL}}}" >> "{tmp}/hc.log";; *) echo GET >> "{tmp}/hc.log";; esac
""")
    _script(fake / "df", f"""
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/sda1 30000000 1000 {free_kb} 1% /"
""")
    _script(tmp / "python", f"""
head -c 1024 /dev/urandom > "$3/seatcast-x.db"
{"exit 1" if python_fails else ""}
echo "saved $3/seatcast-x.db"
""")
    if leftover:
        (staging / "seatcast-20261201-091500.db").write_bytes(b"partial")
        (staging / "seatcast-20261202-091500.db.gz").write_bytes(b"partial")
    live = tmp / "seatcast.db"
    with open(live, "wb") as f:
        f.truncate(db_bytes)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", BACKUP_BUCKET="test-bucket", BACKUP_NAMESPACE="testns",
               BACKUP_HC_URL=HC_URL, SEATCAST_APP=str(tmp), SEATCAST_PY=str(tmp / "python"),
               STAGING=str(staging), SEATCAST_DB=str(live))
    env["OCI"] = "oci"  # the fake on PATH
    r = subprocess.run(["bash", str(DEPLOY / "backup.sh")], env=env, capture_output=True, text=True, timeout=60)
    read = lambda name: (tmp / name).read_text().splitlines() if (tmp / name).exists() else []
    return SimpleNamespace(returncode=r.returncode, stdout=r.stdout, stderr=r.stderr, staging=staging,
                           oci_calls=read("oci.log"), hc_calls=read("hc.log"))


def test_scraper_unit_runs_as_seatcast_and_restarts():
    u = unit("seatcast-scraper.service")
    assert u["Service"]["User"] == "seatcast"
    assert u["Service"]["Restart"] == "always"
    assert "--term 202701" in u["Service"]["ExecStart"]
    assert u["Service"]["EnvironmentFile"] == "/etc/seatcast/seatcast.env"
    assert "SEATCAST_DB=/var/lib/seatcast/seatcast.db" in u["Service"]["Environment"]
    assert u["Service"]["ReadWritePaths"] == "/var/lib/seatcast"
    for key in ("NoNewPrivileges", "ProtectHome", "PrivateTmp"):
        assert u["Service"][key] == "yes"
    assert u["Service"]["ProtectSystem"] == "strict"
    assert u["Install"]["WantedBy"] == "multi-user.target"


def test_scraper_unit_stays_off_after_vt_says_stop():
    assert unit("seatcast-scraper.service")["Service"].get("RestartPreventExitStatus") == "3"  # scrape.py's exit code


def test_backup_unit_reads_the_live_database():
    u = unit("seatcast-backup.service")
    assert u["Service"]["Type"] == "oneshot" and u["Service"]["User"] == "seatcast"
    assert u["Service"]["EnvironmentFile"] == "/etc/seatcast/seatcast.env"
    env = u["Service"]["Environment"]
    assert "SEATCAST_DB=/var/lib/seatcast/seatcast.db" in env and "OCI_CLI_AUTH=instance_principal" in env
    assert u["Service"]["ExecStart"] == "/srv/seatcast/app/deploy/backup.sh"
    assert "CLOUDSDK" not in (DEPLOY / "seatcast-backup.service").read_text()


def test_backup_timer_is_daily_and_catches_up():
    t = unit("seatcast-backup.timer")
    assert t["Timer"]["OnCalendar"] == "*-*-* 09:15:00 UTC"
    assert t["Timer"]["Persistent"] == "true"
    assert t["Timer"]["RandomizedDelaySec"] == "10m"
    assert t["Install"]["WantedBy"] == "timers.target"


def test_backup_uploads_checks_size_then_cleans_up():
    r = run_backup(oci_size="match")
    assert r.returncode == 0, r.stderr
    put = next(c for c in r.oci_calls if c.startswith("os object put "))
    assert "--namespace testns" in put and "--bucket-name test-bucket" in put
    assert "--no-overwrite" in put and "--no-multipart" in put  # the VM may create objects but never replace them
    name = put.split("--name ")[1].split()[0]
    assert name.startswith("20") and name.count("/") == 2 and name.endswith("/seatcast-x.db.gz")
    assert any(c.startswith("os object head ") and f"--name {name}" in c for c in r.oci_calls)
    assert list(r.staging.iterdir()) == []
    assert r.hc_calls == ["GET"]
    assert HC_URL not in r.stdout + r.stderr


def test_backup_fails_loudly_when_sizes_differ():
    r = run_backup(oci_size="short")
    assert r.returncode != 0 and "does not match" in r.stderr
    assert r.hc_calls == ["POST /fail"]
    assert list(r.staging.iterdir()) == []
    assert HC_URL not in r.stdout + r.stderr


def test_backup_refuses_with_little_free_space():
    r = run_backup(free_kb=1_000_000)
    assert r.returncode != 0 and "free space" in r.stderr
    assert r.oci_calls == []
    assert r.hc_calls == ["POST /fail"]


def test_backup_clears_leftovers_from_earlier_runs():
    r = run_backup(leftover=True)
    assert r.returncode == 0, r.stderr
    assert list(r.staging.iterdir()) == []


def test_backup_cleans_up_a_partial_copy_when_db_backup_fails():
    r = run_backup(python_fails=True)
    assert r.returncode != 0 and r.hc_calls == ["POST /fail"]
    assert r.oci_calls == []
    assert list(r.staging.iterdir()) == []


def test_backup_needs_room_for_two_copies_of_a_big_database():
    r = run_backup(free_kb=2_500_000, db_bytes=400_000 * 1024)  # 400 MB db: 2 GB is not enough
    assert r.returncode != 0 and "free space" in r.stderr
    assert r.oci_calls == []
    assert run_backup(free_kb=2_500_000).returncode == 0  # small db: fine


def test_backup_never_deletes_from_the_bucket():
    text = (DEPLOY / "backup.sh").read_text()
    assert " rm " not in text.replace("rm -f -- \"$staged\"", "")
    assert "object delete" not in text and "bulk-delete" not in text
    assert os.access(DEPLOY / "backup.sh", os.X_OK)


def test_caddyfile_proxies_to_the_site_and_keeps_hsts():
    text = (DEPLOY / "Caddyfile").read_text()
    assert "{$SEATCAST_DOMAIN}" in text
    assert "reverse_proxy 127.0.0.1:8000" in text
    assert "file_server" not in text
    assert "Strict-Transport-Security" in text


def test_old_address_moves_its_page_but_keeps_answering():
    old = (DEPLOY / "Caddyfile").read_text().split("\nseatcast.duckdns.org {")[1]
    assert "@page path /\n" in old and "redir @page https://{$SEATCAST_DOMAIN}{uri}" in old
    assert "import site" in old  # the extension's API calls and old service workers still work


def test_web_unit_runs_one_local_worker_as_seatcast():
    u = unit("seatcast-web.service")
    svc = u["Service"]
    assert svc["User"] == "seatcast" and svc["Restart"] == "always"
    assert svc["EnvironmentFile"] == "/etc/seatcast/seatcast.env"
    assert "SEATCAST_DB=/var/lib/seatcast/seatcast.db" in svc["Environment"]
    assert svc["WorkingDirectory"] == "/srv/seatcast/app"
    start = svc["ExecStart"]
    assert start.startswith("/srv/seatcast/venv/bin/uvicorn web.app:app")
    assert "--host 127.0.0.1 --port 8000" in start and "--workers 1" in start
    assert "--proxy-headers" in start and "--forwarded-allow-ips 127.0.0.1" in start
    assert "--no-access-log" in start  # no client addresses or search queries in journald
    assert svc["ReadWritePaths"] == "/var/lib/seatcast"  # it saves subscriptions and watches
    for key in ("NoNewPrivileges", "ProtectHome", "PrivateTmp"):
        assert svc[key] == "yes"
    assert svc["ProtectSystem"] == "strict"
    assert u["Install"]["WantedBy"] == "multi-user.target"


def test_placeholder_has_not_affiliated_line():
    html = (DEPLOY / "placeholder" / "index.html").read_text()
    assert "Not affiliated with or endorsed by Virginia Tech" in html
    assert "Seatcast is coming in January." in html


if __name__ == "__main__":
    sys.exit(base.run_tests(globals(), sys.argv))
