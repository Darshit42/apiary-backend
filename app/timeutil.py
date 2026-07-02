"""Parse engine timestamps (SQLite 'YYYY-MM-DD HH:MM:SS' UTC, or ISO) into ages."""
from __future__ import annotations

from datetime import datetime, timezone


def parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = ts.strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def age_seconds(ts: str | None) -> int | None:
    d = parse_ts(ts)
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - d).total_seconds()))
