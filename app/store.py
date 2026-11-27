"""Data access helpers: statuses, runtime settings, bot state, events, stats."""
from datetime import datetime, timedelta
from typing import Any, Optional

from bson import ObjectId

from .db import utcnow


class S:
    """Lead statuses (the pipeline)."""

    QUEUED = "queued"          # imported, waiting for an invite slot
    INVITED = "invited"        # connection request sent, waiting for accept
    ACCEPTED = "accepted"      # connected, follow-up DM scheduled
    MESSAGED = "messaged"      # follow-up DM sent, waiting for reply
    REPLIED = "replied"        # they wrote back -> you take over
    EXPIRED = "expired"        # invite never accepted within the window
    SKIPPED = "skipped"        # can't/shouldn't contact (email required, no Connect button...)
    FAILED = "failed"          # repeated errors

    PIPELINE = [QUEUED, INVITED, ACCEPTED, MESSAGED, REPLIED]
    ALL = PIPELINE + [EXPIRED, SKIPPED, FAILED]
    # statuses where a reply from the person is meaningful
    REPLY_WATCH = [INVITED, ACCEPTED, MESSAGED]


DEFAULT_SETTINGS: dict[str, Any] = {
    "dry_run": True,                 # never clicks Connect/Send while on
    "daily_invite_cap": 15,
    "weekly_invite_cap": 80,         # rolling 7 days
    "daily_message_cap": 25,
    "timezone": "America/Los_Angeles",
    "work_days": [0, 1, 2, 3, 4],    # Mon..Fri (Python weekday numbers)
    "work_start_hour": 9,
    "work_end_hour": 17,
    "watch_start_hour": 7,           # reply checks run in this wider window, every day
    "watch_end_hour": 22,
    "reply_check_minutes": 30,
    "accept_check_minutes": 120,
    "followup_delay_min_hours": 2,
    "followup_delay_max_hours": 20,
    "invite_expire_days": 21,
    "min_acceptance_rate": 0.20,     # auto-pause if acceptance falls below this...
    "acceptance_rate_min_sample": 40,  # ...once this many invites are >7 days old
    "notify_emails": "",
    "notify_on_accept": False,
}

INT_SETTINGS = [k for k, v in DEFAULT_SETTINGS.items() if isinstance(v, int) and not isinstance(v, bool)]
FLOAT_SETTINGS = [k for k, v in DEFAULT_SETTINGS.items() if isinstance(v, float)]
BOOL_SETTINGS = [k for k, v in DEFAULT_SETTINGS.items() if isinstance(v, bool)]


def oid(x) -> Optional[ObjectId]:
    if isinstance(x, ObjectId):
        return x
    try:
        return ObjectId(str(x))
    except Exception:
        return None


# ---------------------------------------------------------------- settings / state

def get_settings(db) -> dict:
    doc = db.settings.find_one({"_id": "settings"}) or {}
    merged = dict(DEFAULT_SETTINGS)
    merged.update({k: v for k, v in doc.items() if k != "_id"})
    return merged


def update_settings(db, values: dict) -> dict:
    clean = {k: v for k, v in values.items() if k in DEFAULT_SETTINGS}
    db.settings.update_one({"_id": "settings"}, {"$set": clean}, upsert=True)
    return get_settings(db)


def get_state(db) -> dict:
    return db.state.find_one({"_id": "bot"}) or {"_id": "bot", "paused": False}


def update_state(db, **fields) -> None:
    db.state.update_one({"_id": "bot"}, {"$set": fields}, upsert=True)


def pause_bot(db, reason: str, kind: str = "manual") -> None:
    update_state(db, paused=True, pause_reason=reason, pause_kind=kind, paused_at=utcnow())


def resume_bot(db) -> None:
    update_state(db, paused=False, pause_reason=None, pause_kind=None, consecutive_errors=0,
                 resumed_at=utcnow())


# ---------------------------------------------------------------- events

def log_event(db, kind: str, detail: str = "", lead: Optional[dict] = None, **extra) -> None:
    doc = {"ts": utcnow(), "kind": kind, "detail": detail}
    if lead is not None:
        doc["lead_id"] = lead["_id"]
        doc["campaign_id"] = lead.get("campaign_id")
        doc["lead_name"] = lead.get("display_name") or lead.get("full_name")
    doc.update(extra)
    db.events.insert_one(doc)


def set_lead(db, lead: dict, **fields) -> dict:
    fields["updated_at"] = utcnow()
    db.leads.update_one({"_id": lead["_id"]}, {"$set": fields})
    lead.update(fields)
    return lead


# ---------------------------------------------------------------- campaigns

def create_campaign(db, name: str, note_template: str, message_template: str) -> ObjectId:
    res = db.campaigns.insert_one({
        "name": name.strip() or "Untitled campaign",
        "note_template": note_template.strip(),
        "message_template": message_template.strip(),
        "status": "active",
        "created_at": utcnow(),
    })
    return res.inserted_id


def active_campaign_ids(db) -> list:
    return [c["_id"] for c in db.campaigns.find({"status": "active"}, {"_id": 1})]


# ---------------------------------------------------------------- stats

def status_counts(db, match: Optional[dict] = None) -> dict:
    pipeline = []
    if match:
        pipeline.append({"$match": match})
    pipeline.append({"$group": {"_id": "$status", "n": {"$sum": 1}}})
    counts = {s: 0 for s in S.ALL}
    for row in db.leads.aggregate(pipeline):
        counts[row["_id"]] = row["n"]
    return counts


def funnel(counts: dict) -> dict:
    """Cumulative 'reached at least this stage' numbers + rates."""
    replied = counts.get(S.REPLIED, 0)
    messaged = counts.get(S.MESSAGED, 0) + replied
    accepted = counts.get(S.ACCEPTED, 0) + messaged
    invited = counts.get(S.INVITED, 0) + counts.get(S.EXPIRED, 0) + accepted
    total = sum(counts.values())
    return {
        "total": total,
        "queued": counts.get(S.QUEUED, 0),
        "invited": invited,
        "accepted": accepted,
        "messaged": messaged,
        "replied": replied,
        "accept_rate": (accepted / invited) if invited else None,
        "reply_rate": (replied / accepted) if accepted else None,
    }


def count_since(db, field: str, since: datetime) -> int:
    return db.leads.count_documents({field: {"$gte": since}})


def acceptance_rate_matured(db, now: datetime, min_age_days: int = 7) -> tuple[int, Optional[float]]:
    """Acceptance among invites old enough to have had a fair chance."""
    cutoff = now - timedelta(days=min_age_days)
    sample = db.leads.count_documents({"invited_at": {"$lte": cutoff}})
    if not sample:
        return 0, None
    accepted = db.leads.count_documents({"invited_at": {"$lte": cutoff}, "accepted_at": {"$ne": None}})
    return sample, accepted / sample
