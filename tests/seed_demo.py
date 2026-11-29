"""Fills a database with realistic demo data (used by the web tests and for screenshots)."""
import random
from datetime import timedelta

from app.db import utcnow
from app.store import S, create_campaign, log_event, update_settings, update_state

PEOPLE = [
    ("Maya Chen", "Implementation Lead", "Brightsmile Dental", "Austin, TX"),
    ("Jordan Alvarez", "Customer Success Manager", "Dentrix Partners", "Dallas, TX"),
    ("Priya Raman", "Onboarding Specialist", "Toothio", "San Jose, CA"),
    ("Sam O'Neill", "Practice Operations Manager", "Pacific Smiles", "Portland, OR"),
    ("Lena Fischer", "Client Onboarding Manager", "Overjet", "Boston, MA"),
    ("Marcus Webb", "Implementation Consultant", "Curve Dental", "Denver, CO"),
    ("Aisha Bello", "Customer Onboarding Lead", "Weave", "Lehi, UT"),
    ("Diego Torres", "Account Onboarding Specialist", "Dental Intelligence", "Phoenix, AZ"),
    ("Hannah Kim", "Practice Success Manager", "Pearl", "Los Angeles, CA"),
    ("Tom Becker", "Onboarding Manager", "NexHealth", "San Francisco, CA"),
    ("Rachel Green", "Implementation Specialist", "Denticon", "Irvine, CA"),
    ("Kofi Mensah", "Customer Success Lead", "CareStack", "Orlando, FL"),
]
REPLIES = ["Hi! Yes, I'd be open to hearing more. Free Thursday afternoon?",
           "Thanks for reaching out. What does the role look like day to day?",
           "Appreciate it, happy where I am right now but keep me in mind."]


def seed(db, now=None):
    now = now or utcnow()
    random.seed(4)
    cid = create_campaign(db, "Customer onboarding specialist",
                          "Hi {first_name}, I'm hiring an onboarding specialist at our dental AI startup and your work at {company|your company} stood out. Would love to connect.",
                          "Thanks for connecting, {first_name}!\n\nWe're a small dental AI team hiring someone to get new practices set up: shipping phones, training front-desk staff, being their first call. Your background at {company} looks like a great fit. Open to a 20-minute chat this week?")
    cid2 = create_campaign(db, "Implementation leads, Texas", "Hi {first_name}, quick hello from a dental AI startup in Austin.", "")
    statuses = [S.REPLIED, S.REPLIED, S.REPLIED, S.MESSAGED, S.MESSAGED, S.ACCEPTED, S.INVITED, S.INVITED,
                S.INVITED, S.SKIPPED, S.QUEUED, S.QUEUED]
    for i, ((name, title, company, loc), st) in enumerate(zip(PEOPLE, statuses)):
        first, last = name.split(" ", 1)
        t0 = now - timedelta(days=9 - i * 0.6, hours=i)
        doc = {"campaign_id": cid if i < 10 else cid2, "url_key": name.lower().replace(" ", "-").replace("'", ""),
               "linkedin_url": f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}/",
               "full_name": name, "display_name": name, "first_name": first, "last_name": last,
               "title": title, "company": company, "location": loc, "status": st, "attempts": 0,
               "created_at": t0 - timedelta(days=1), "updated_at": t0}
        if st != S.QUEUED and st != S.SKIPPED:
            doc["invited_at"] = t0
        if st in (S.ACCEPTED, S.MESSAGED, S.REPLIED):
            doc["accepted_at"] = t0 + timedelta(hours=20)
            doc["followup_due_at"] = t0 + timedelta(hours=26)
        if st in (S.MESSAGED, S.REPLIED):
            doc["messaged_at"] = t0 + timedelta(hours=26)
        if st == S.REPLIED:
            doc["replied_at"] = now - timedelta(hours=1 + i * 5)
            doc["reply_snippet"] = REPLIES[i]
            doc["thread_url"] = "https://www.linkedin.com/messaging/thread/2-demo/"
            doc["updated_at"] = doc["replied_at"]
        if st == S.SKIPPED:
            doc["skip_reason"] = "email required"
        lid = db.leads.insert_one(doc).inserted_id
        doc["_id"] = lid
        for kind, field in (("invited", "invited_at"), ("accepted", "accepted_at"), ("messaged", "messaged_at"), ("replied", "replied_at")):
            if doc.get(field):
                db.events.insert_one({"ts": doc[field], "kind": kind, "lead_id": lid, "campaign_id": doc["campaign_id"],
                                      "lead_name": name, "detail": doc.get("reply_snippet", "") if kind == "replied" else ""})
    update_settings(db, {"test_mode": False, "notify_emails": "avi@example.com"})
    update_state(db, heartbeat_at=now - timedelta(seconds=20), paused=False, current_action="Waiting: next invite after 1:42 PM (spacing them out)",
                 last_reply_check=now - timedelta(minutes=12), last_accept_check=now - timedelta(minutes=47))
    log_event(db, "campaign", "created 'Customer onboarding specialist' with 10 leads")
    return cid
