#!/usr/bin/env bash
# Daily Seatcast backup: copy the live database with db.py backup (safe while the scraper runs),
# gzip it, upload it to the private Oracle Object Storage bucket, check the uploaded size, and
# delete only the local staging copy. Pings Healthchecks.io on success and reports the reason on failure.
# Never deletes anything in the bucket. Run by seatcast-backup.service; see deploy/README.md.
set -euo pipefail

SEATCAST_APP=${SEATCAST_APP:-/srv/seatcast/app}
SEATCAST_PY=${SEATCAST_PY:-/srv/seatcast/venv/bin/python}
STAGING=${STAGING:-/var/lib/seatcast/backup-staging}
OCI=${OCI:-/srv/seatcast/oci-venv/bin/oci}
SEATCAST_DB=${SEATCAST_DB:-/var/lib/seatcast/seatcast.db}
MIN_FREE_KB=2000000  # kept free on top of room for the raw and gzipped copies

reason="unexpected error"

ping() {  # never print the URL: it is a secret
    [ -n "${BACKUP_HC_URL:-}" ] || return 0
    curl -fsS -m 10 --retry 3 -o /dev/null "$@" || echo "backup: could not reach Healthchecks.io" >&2
}

clear_staging() {  # only our own copies in our own folder: partial ones from a failed or killed run too
    find "$STAGING" -maxdepth 1 -type f -name 'seatcast-*.db*' -delete || true
}

finish() {
    local status=$?
    clear_staging
    if [ "$status" -eq 0 ]; then
        ping "${BACKUP_HC_URL:-}"
    else
        echo "backup failed: $reason" >&2
        ping --data-raw "$reason" "${BACKUP_HC_URL:-}/fail"
    fi
}
trap finish EXIT

reason="BACKUP_BUCKET and BACKUP_NAMESPACE must be set"
[ -n "${BACKUP_BUCKET:-}" ] && [ -n "${BACKUP_NAMESPACE:-}" ]

clear_staging

reason="could not read free space in $STAGING"
free_kb=$(df -Pk "$STAGING" | awk 'NR==2 {print $4}')
db_kb=0
if [ -f "$SEATCAST_DB" ]; then db_kb=$(( $(wc -c < "$SEATCAST_DB") / 1024 )); fi
need_kb=$(( db_kb * 2 + MIN_FREE_KB ))
reason="not enough free space in $STAGING: ${free_kb} KB, need ${need_kb}"
[ "$free_kb" -ge "$need_kb" ]

reason="db.py backup failed"
out=$("$SEATCAST_PY" "$SEATCAST_APP/db.py" backup "$STAGING")
staged=${out##*saved }
[ -f "$staged" ]

reason="gzip failed"
gzip -9 "$staged"
staged="$staged.gz"

object="$(date -u +%Y/%m)/$(basename "$staged")"
where=(--namespace "$BACKUP_NAMESPACE" --bucket-name "$BACKUP_BUCKET" --name "$object")
reason="upload to the bucket failed"
# --no-overwrite: the VM may only add objects, never replace one. --no-multipart: one request, no parts to clean up.
"$OCI" os object put "${where[@]}" --file "$staged" --no-overwrite --no-multipart >/dev/null

reason="could not check the uploaded backup"
local_size=$(wc -c < "$staged" | tr -d ' ')
remote_size=$("$OCI" os object head "${where[@]}" --query '"content-length"' --raw-output)
reason="uploaded size ${remote_size:-unknown} does not match local size $local_size"
[ "$remote_size" = "$local_size" ]

echo "backup uploaded: $BACKUP_BUCKET/$object ($local_size bytes)"
