"""Working hours, caps and spacing. Pure functions so they're easy to test."""
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .store import count_since


def to_local(now_utc: datetime, tz: str) -> datetime:
    return now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(tz))


def local_day_start_utc(now_utc: datetime, tz: str) -> datetime:
    local = to_local(now_utc, tz)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def in_work_hours(now_utc: datetime, s: dict) -> bool:
    local = to_local(now_utc, s["timezone"])
    return local.weekday() in s["work_days"] and s["work_start_hour"] <= local.hour < s["work_end_hour"]


def in_watch_hours(now_utc: datetime, s: dict) -> bool:
    local = to_local(now_utc, s["timezone"])
    return s["watch_start_hour"] <= local.hour < s["watch_end_hour"]


def seconds_until_work(now_utc: datetime, s: dict) -> int:
    """0 if inside working hours, else seconds until the next working window opens."""
    if in_work_hours(now_utc, s):
        return 0
    local = to_local(now_utc, s["timezone"])
    for d in range(0, 8):
        day = (local + timedelta(days=d)).replace(hour=s["work_start_hour"], minute=0, second=0, microsecond=0)
        if day.weekday() in s["work_days"] and day > local:
            return int((day - local).total_seconds())
    return 3600


def invite_spacing_seconds(s: dict) -> float:
    """Spread the daily cap over the working day, with jitter."""
    work_seconds = max(1, s["work_end_hour"] - s["work_start_hour"]) * 3600
    base = work_seconds / max(1, s["daily_invite_cap"])
    return random.uniform(0.6, 1.4) * base


def followup_due(accepted_at: datetime, s: dict) -> datetime:
    lo, hi = s["followup_delay_min_hours"], max(s["followup_delay_min_hours"], s["followup_delay_max_hours"])
    return accepted_at + timedelta(hours=random.uniform(lo, hi))


def usage(db, now_utc: datetime, s: dict) -> dict:
    day_start = local_day_start_utc(now_utc, s["timezone"])
    week_start = now_utc - timedelta(days=7)
    return {
        "invites_today": count_since(db, "invited_at", day_start) + count_since(db, "dry_run_invite_at", day_start),
        "invites_week": count_since(db, "invited_at", week_start),
        "messages_today": count_since(db, "messaged_at", day_start) + count_since(db, "dry_run_message_at", day_start),
    }


def invite_block_reason(db, now_utc: datetime, s: dict, state: dict):
    if not in_work_hours(now_utc, s):
        return "outside working hours"
    blocked = state.get("invites_blocked_until")
    if blocked and blocked > now_utc:
        until = to_local(blocked, s["timezone"]).strftime("%a %-I:%M %p")
        return f"invites on hold until {until} ({state.get('invites_blocked_reason', '')})"
    u = usage(db, now_utc, s)
    if u["invites_today"] >= s["daily_invite_cap"]:
        return "daily invite cap reached"
    if u["invites_week"] >= s["weekly_invite_cap"]:
        return "weekly invite cap reached"
    nxt = state.get("next_invite_at")
    if nxt and nxt > now_utc:
        return f"next invite after {to_local(nxt, s['timezone']):%-I:%M %p} (spacing them out)"
    return None


def message_block_reason(db, now_utc: datetime, s: dict):
    if not in_work_hours(now_utc, s):
        return "outside working hours"
    if usage(db, now_utc, s)["messages_today"] >= s["daily_message_cap"]:
        return "daily message cap reached"
    return None
