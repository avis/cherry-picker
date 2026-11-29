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
    # Test mode (default): the real list is read and counted, but every invite and message goes to
    # the test profile below, standing in for the campaign's top people one slot at a time.
    # Off = live: the real people are contacted. Turning it off needs a typed confirmation.
    "test_mode": True,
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
    # Test mode: a test-mode campaign only ever contacts this profile (your own test account)
    "test_profile_url": "https://www.linkedin.com/in/saranga/",
    "test_profile_name": "Avi Saranga",
    "juicebox_max_people": 2000,     # stop reading a Juicebox search after this many people
    # Message people with a free Open Profile instead of inviting them (never spends InMail credits).
    # Off until verified on a real Open Profile member: the compose markup is not verified live yet.
    "open_profile_messages": False,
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


def request_wake(db) -> None:
    """Ask the worker to stop idling and look again now (settings saved, campaign changed, …)."""
    update_state(db, wake_requested_at=utcnow())


def resume_bot(db) -> None:
    update_state(db, paused=False, pause_reason=None, pause_kind=None, consecutive_errors=0,
                 last_health_check=None, resumed_at=utcnow())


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

CAMPAIGN_DETAILS = ("hiring_company", "role", "job_url", "pitch")
TEST_SLOTS = 2  # test mode stands the test profile in for the campaign's top N people, one after another


def create_campaign(db, name: str, note_template: str, message_template: str, **details) -> ObjectId:
    """details: hiring_company, role, job_url, pitch (the {placeholders} of the same name)."""
    doc = {
        "name": name.strip() or "Untitled campaign",
        "note_template": note_template.strip(),
        "message_template": message_template.strip(),
        "status": "active",
        "test_slot": 0,
        "created_at": utcnow(),
    }
    doc.update({k: (details.get(k) or "").strip() for k in CAMPAIGN_DETAILS})
    return db.campaigns.insert_one(doc).inserted_id


def active_campaign_ids(db) -> list:
    return [c["_id"] for c in db.campaigns.find({"status": "active"}, {"_id": 1})]


def contactable_filter(db) -> dict:
    """Leads the worker may contact. Test mode: ONLY the test lead. Live: only real leads.
    Always limited to active campaigns."""
    q = {"campaign_id": {"$in": active_campaign_ids(db)}}
    if get_settings(db)["test_mode"]:
        q["is_test"] = True
    else:
        q["is_test"] = {"$ne": True}
    return q


def test_profile_key(db) -> str:
    from .importer import profile_key  # local import: importer imports this module
    return profile_key(get_settings(db).get("test_profile_url") or "") or ""


def test_slot_people(db, campaign_id, n: int = TEST_SLOTS) -> list:
    """The campaign's top n real people (list order), whom the test profile stands in for."""
    return list(db.leads.find({"campaign_id": campaign_id, "is_test": {"$ne": True}})
                .sort([("created_at", 1), ("_id", 1)]).limit(n))


def current_test_lead(db) -> Optional[dict]:
    return db.leads.find_one({"is_test": True})


def start_test_slot(db, campaign_id, slot: int) -> dict:
    """Queue the test profile standing in for the campaign's slot-th person (messages use the test
    profile's own details). The previous test lead and its events are removed, so start slot 2+ only
    after the test account removed the connection and the recruiter deleted the conversation."""
    from .importer import _split_name, canonical_profile_url, clean_name
    s = get_settings(db)
    key = test_profile_key(db)
    if not key:
        raise ValueError("Settings: the test profile URL must be a linkedin.com/in/... link")
    people = test_slot_people(db, campaign_id)
    if not 1 <= slot <= len(people):
        raise ValueError(f"slot {slot}: the campaign has {len(people)} people to stand in for")
    stand_in = people[slot - 1]
    existing = db.leads.find_one({"url_key": key})
    if existing and not existing.get("is_test"):
        raise ValueError(f"{key} is a real lead in a campaign; choose a different test profile")
    if existing:
        db.leads.delete_one({"_id": existing["_id"]})
        db.events.delete_many({"lead_id": existing["_id"]})
    name = clean_name(s.get("test_profile_name") or "") or key
    first, last = _split_name(name)
    now = utcnow()
    doc = {"url_key": key, "linkedin_url": canonical_profile_url(key), "full_name": name,
           "first_name": first, "last_name": last, "title": "", "company": "", "location": "",
           "is_test": True, "test_slot": slot, "stands_in_for": stand_in["_id"],
           "stands_in_for_name": stand_in.get("full_name") or stand_in["url_key"],
           "campaign_id": campaign_id, "status": S.QUEUED, "attempts": 0, "created_at": now, "updated_at": now}
    doc["_id"] = db.leads.insert_one(doc).inserted_id
    db.campaigns.update_one({"_id": campaign_id}, {"$set": {"test_slot": slot}})
    log_event(db, "test_lead", f"test slot {slot}: {name} stands in for {doc['stands_in_for_name']}", doc)
    return doc


def maybe_start_first_test_slot(db) -> Optional[dict]:
    """Test mode, nothing being tested yet: start slot 1 of the newest active campaign with people."""
    if current_test_lead(db) or not test_profile_key(db):
        return None
    for c in db.campaigns.find({"status": "active", "$or": [{"test_slot": {"$exists": False}}, {"test_slot": 0}]},
                               {"_id": 1}).sort("created_at", -1):
        if test_slot_people(db, c["_id"], 1):
            try:
                return start_test_slot(db, c["_id"], 1)
            except ValueError as e:
                log_event(db, "test_lead", f"test slot not started: {e}")
                return None
    return None


def set_test_mode(db, on: bool) -> None:
    """Switch test mode. Going live skips a test lead that hasn't been contacted yet."""
    update_settings(db, {"test_mode": bool(on)})
    if not on:
        db.leads.update_many({"is_test": True, "status": S.QUEUED},
                             {"$set": {"status": S.SKIPPED, "skip_reason": "test mode turned off",
                                       "updated_at": utcnow()}})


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
