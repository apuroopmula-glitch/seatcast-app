"""A section's open/full timeline and simple stats, built from its snapshots (read-only)."""

from datetime import datetime, timezone


def _t(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def build(snapshots, capacity, now: datetime) -> dict:
    """snapshots: rows with ts, status and prev_ts, oldest first. Returns status, tracked_since,
    periods (open/full stretches, each ending at the next change or now), changes (newest first)
    and stats. A 'removed' snapshot ends the timeline. Capacity 0 is 'held': no periods."""
    snaps = list(snapshots)
    status = snaps[-1]["status"] if snaps else "unknown"
    out = {"status": "held" if capacity == 0 else status,
           "tracked_since": snaps[0]["ts"] if snaps else None,
           "periods": [], "changes": [],
           "stats": {"reopened": 0, "open_seconds": 0, "longest_open_seconds": 0, "open_share": None}}
    if capacity == 0 or not snaps:
        return out

    now_iso = now.astimezone(timezone.utc).isoformat(timespec="seconds")
    periods, gap = [], False
    for i, s in enumerate(snaps):
        if s["status"] == "removed":  # off the Timetable until relisted: a gap, not a period
            gap = True
            continue
        end = max(snaps[i + 1]["ts"] if i + 1 < len(snaps) else now_iso, s["ts"])
        if periods and not gap and periods[-1]["status"] == s["status"]:  # a capacity-only change
            periods[-1]["end"] = end
        else:
            periods.append({"status": s["status"], "start": s["ts"], "end": end})
        gap = False

    total = open_s = longest = 0
    for p in periods:
        secs = max(0, int((_t(p["end"]) - _t(p["start"])).total_seconds()))
        total += secs
        if p["status"] == "open":
            open_s += secs
            longest = max(longest, secs)
    reopened = sum(1 for a, b in zip(periods, periods[1:]) if a["status"] == "full" and b["status"] == "open")

    changes, last = [], None
    for s in snaps:
        if s["status"] != last:
            changes.append({"status": s["status"], "ts": s["ts"], "prev_ts": s["prev_ts"]})
            last = s["status"]
    out["periods"] = periods
    out["changes"] = changes[::-1][:20]
    out["stats"] = {"reopened": reopened, "open_seconds": open_s, "longest_open_seconds": longest,
                    "open_share": open_s / total if total else None}
    return out
