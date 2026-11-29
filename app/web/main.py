"""Dashboard: campaigns, leads, replies, bot status and settings.
Run: uvicorn app.web.main:app --host 0.0.0.0 --port 8000"""
import os
import re
import secrets
from datetime import datetime
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..config import Config
from ..db import get_db, utcnow
from ..importer import import_csv, insert_leads, parse_csv
from ..pacing import to_local, usage
from ..store import (BOOL_SETTINGS, CAMPAIGN_DETAILS, DEFAULT_SETTINGS, FLOAT_SETTINGS, INT_SETTINGS, S,
                     TEST_SLOTS, acceptance_rate_matured, create_campaign, current_test_lead, funnel,
                     get_settings, get_state, log_event, oid, pause_bot, request_wake, resume_bot, set_lead,
                     set_test_mode,
                     start_test_slot, status_counts, test_profile_key, test_slot_people, update_settings,
                     update_state)
from ..templating import (DEFAULT_MESSAGE, DEFAULT_NOTE, NOTE_LIMIT, empty_campaign_placeholders, fit_note,
                          render, unknown_placeholders)

def juicebox_kind(url: str):
    """search / shortlist / agent / share for an https://app.juicebox.ai link, else None."""
    from urllib.parse import urlparse
    from ..bot.juicebox import link_kind
    u = urlparse(url)
    return link_kind(url) if u.scheme == "https" and u.netloc == "app.juicebox.ai" else None

HERE = os.path.dirname(__file__)
security = HTTPBasic(auto_error=False)


def auth(creds: Optional[HTTPBasicCredentials] = Depends(security)):
    if not Config.ADMIN_PASSWORD:
        return  # no password configured: dashboard is open (bind to localhost only!)
    ok = creds and secrets.compare_digest(creds.username, Config.ADMIN_USER) and \
        secrets.compare_digest(creds.password, Config.ADMIN_PASSWORD)
    if not ok:
        raise HTTPException(401, "Login required", headers={"WWW-Authenticate": "Basic"})


app = FastAPI(title="LinkedIn outreach", dependencies=[Depends(auth)])
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))

STATUS_LABELS = {
    S.QUEUED: "Queued", S.INVITED: "Invited", S.ACCEPTED: "Accepted", S.MESSAGED: "Messaged",
    S.REPLIED: "Replied", S.EXPIRED: "No answer", S.SKIPPED: "Skipped", S.FAILED: "Failed",
}


# ---------------------------------------------------------------- template helpers

def _ago(dt: Optional[datetime]) -> str:
    if not dt:
        return "never"
    secs = int((utcnow() - dt).total_seconds())
    future = secs < 0
    secs = abs(secs)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n:
            v = f"{secs // n}{unit}"
            return f"in {v}" if future else f"{v} ago"
    return "just now" if not future else "in <1m"


_tz_cache = {"tz": None, "at": 0.0}


def _tz() -> str:
    # cached briefly: tables call |local hundreds of times per page and Atlas is a network hop away
    import time
    if not _tz_cache["tz"] or time.monotonic() - _tz_cache["at"] > 30:
        _tz_cache.update(tz=get_settings(get_db())["timezone"], at=time.monotonic())
    return _tz_cache["tz"]


def _local(dt: Optional[datetime], fmt: str = "%b %-d, %-I:%M %p") -> str:
    if not dt:
        return ""
    return to_local(dt, _tz()).strftime(fmt)


def _pct(x) -> str:
    return "–" if x is None else f"{x:.0%}"


templates.env.filters.update(ago=_ago, local=_local, pct=_pct)
templates.env.globals.update(STATUS_LABELS=STATUS_LABELS, S=S, Config=Config, NOTE_LIMIT=NOTE_LIMIT)


def page(request: Request, name: str, **ctx):
    db = get_db()
    ctx.setdefault("bot", bot_summary(db))
    ctx.setdefault("settings", get_settings(db))
    ctx["auth_open"] = not Config.ADMIN_PASSWORD
    return templates.TemplateResponse(request, name, ctx)


def bot_summary(db) -> dict:
    st, s, now = get_state(db), get_settings(db), utcnow()
    hb = st.get("heartbeat_at")
    if not hb or (now - hb).total_seconds() > 300:
        status = "offline"
    elif st.get("paused"):
        status = "paused"
    else:
        status = "running"
    return {
        "status": status,
        "label": {"offline": "Worker offline", "paused": "Paused", "running": "Running"}[status],
        "action": st.get("current_action") or "",
        "pause_reason": st.get("pause_reason") or "",
        "pause_kind": st.get("pause_kind") or "",
        "heartbeat": _ago(hb),
        "test_mode": s["test_mode"],
        "last_error": st.get("last_error") if st.get("consecutive_errors") else "",
        "invites_blocked": st.get("invites_blocked_until") and st["invites_blocked_until"] > now,
        "invites_blocked_reason": st.get("invites_blocked_reason", ""),
        "last_reply_check": _ago(st.get("last_reply_check")),
        "last_accept_check": _ago(st.get("last_accept_check")),
    }


def _get_campaign(db, cid):
    c = db.campaigns.find_one({"_id": oid(cid)})
    if not c:
        raise HTTPException(404, "Campaign not found")
    return c


def _get_lead(db, lid):
    l = db.leads.find_one({"_id": oid(lid)})
    if not l:
        raise HTTPException(404, "Lead not found")
    return l


# ---------------------------------------------------------------- dashboard

@app.get("/")
def dashboard(request: Request):
    db, now = get_db(), utcnow()
    s = get_settings(db)
    camps = []
    for c in db.campaigns.find({"status": {"$ne": "archived"}}).sort("created_at", -1):
        c["funnel"] = funnel(status_counts(db, {"campaign_id": c["_id"]}))
        camps.append(c)
    sample, matured_rate = acceptance_rate_matured(db, now)
    return page(
        request, "dashboard.html",
        funnel=funnel(status_counts(db)),
        usage=usage(db, now, s),
        replies=list(db.leads.find({"status": S.REPLIED}).sort("replied_at", -1).limit(8)),
        campaigns=camps,
        events=list(db.events.find().sort("ts", -1).limit(14)),
        matured=(sample, matured_rate),
        names={c["_id"]: c["name"] for c in db.campaigns.find({}, {"name": 1})},
    )


@app.get("/api/status")
def api_status():
    db = get_db()
    return JSONResponse({"bot": bot_summary(db), "funnel": funnel(status_counts(db))})


@app.post("/bot/{action}")
def bot_action(action: str):
    db = get_db()
    if action == "pause":
        pause_bot(db, "Paused from the dashboard", "manual")
    elif action == "resume":
        resume_bot(db)
    elif action == "check-replies":
        update_state(db, last_reply_check=None)
    elif action == "check-connections":
        update_state(db, last_accept_check=None)
    elif action == "clear-invite-block":
        update_state(db, invites_blocked_until=None, invites_blocked_reason=None)
    else:
        raise HTTPException(404)
    log_event(db, "dashboard", f"bot action: {action}")
    request_wake(db)
    return RedirectResponse("/", 303)


# ---------------------------------------------------------------- campaigns

@app.get("/campaigns")
def campaigns(request: Request):
    db = get_db()
    rows = []
    for c in db.campaigns.find().sort("created_at", -1):
        c["funnel"] = funnel(status_counts(db, {"campaign_id": c["_id"]}))
        rows.append(c)
    return page(request, "campaigns.html", campaigns=rows)


@app.get("/campaigns/new")
def campaign_new(request: Request):
    return page(request, "campaign_new.html", error=None,
                form={"note_template": DEFAULT_NOTE, "message_template": DEFAULT_MESSAGE})


@app.post("/campaigns")
async def campaign_create(request: Request, name: str = Form(...), hiring_company: str = Form(""),
                          role: str = Form(""), job_url: str = Form(""), pitch: str = Form(""),
                          note_template: str = Form(""), message_template: str = Form(""),
                          juicebox_url: str = Form(""), file: Optional[UploadFile] = File(None)):
    db = get_db()
    data = (await file.read()) if file is not None else b""
    juicebox_url = juicebox_url.strip()
    form = {"name": name, "hiring_company": hiring_company, "role": role, "job_url": job_url, "pitch": pitch,
            "note_template": note_template, "message_template": message_template,
            "juicebox_url": juicebox_url}

    def err(msg):
        return page(request, "campaign_new.html", error=msg, form=form)

    if juicebox_url and not juicebox_kind(juicebox_url):
        return err("That isn't a Juicebox link the bot can read. Use one of: a search (…/project/…/search?search_id=…, "
                   "all results), a shortlist (…/project/…/shortlist), the Agent page (…/project/…/eren, approved "
                   "profiles) or a share link (…/search/…, first 30 only).")
    if not juicebox_url and not data.strip():
        return err("Paste a Juicebox search link, or choose a CSV exported from Juicebox.")
    if get_settings(db)["test_mode"] and not test_profile_key(db):
        return err("Test mode is on and needs a test profile. Set its LinkedIn URL in Settings first.")
    parsed = None
    if data.strip():
        parsed = parse_csv(data)
        if not parsed[1]:
            return err("No LinkedIn profile URLs found in that file. Export it from Juicebox with the "
                       "LinkedIn column included, then upload it again.")

    cid = create_campaign(db, name, note_template, message_template,
                          hiring_company=hiring_company, role=role, job_url=job_url, pitch=pitch)
    if juicebox_url:
        db.campaigns.update_one({"_id": cid}, {"$set": {"juicebox": {
            "url": juicebox_url, "kind": juicebox_kind(juicebox_url), "status": "pending", "requested_at": utcnow(),
            "found": None, "fetched": 0}}})
    if parsed:
        mapping, leads, problems = parsed
        insert_leads(db, cid, leads, problems, mapping, source="csv")
    log_event(db, "campaign", f"created '{name}'")
    request_wake(db)
    return RedirectResponse(f"/campaigns/{cid}?imported=1", 303)


@app.get("/campaigns/{cid}")
def campaign_detail(request: Request, cid: str, status: str = "", imported: int = 0, error: str = ""):
    db = get_db()
    c = _get_campaign(db, cid)
    q = {"campaign_id": c["_id"]}
    if status in S.ALL:
        q["status"] = status
    leads = list(db.leads.find(q).sort("updated_at", -1).limit(500))
    st = get_settings(db)
    test_mode = st["test_mode"]
    test_lead = current_test_lead(db)
    here = bool(test_lead and test_lead.get("campaign_id") == c["_id"])
    slots = test_slot_people(db, c["_id"])
    if test_mode:  # messages go to the test profile, with its own details
        sample = test_lead if here else {"first_name": (st["test_profile_name"] or "Test").split()[0],
                                         "full_name": st["test_profile_name"]}
    else:
        sample = db.leads.find_one({"campaign_id": c["_id"], "status": S.QUEUED, "is_test": {"$ne": True}}) or \
            db.leads.find_one({"campaign_id": c["_id"], "is_test": {"$ne": True}}) or {}
    note_raw = render(c.get("note_template", ""), sample, c) if sample else ""
    too_long = sum(1 for l in db.leads.find({"campaign_id": c["_id"], "status": S.QUEUED})
                   if len(render(c.get("note_template", ""), l, c)) > NOTE_LIMIT)
    templates_text = c.get("note_template", "") + c.get("message_template", "")
    return page(
        request, "campaign.html", c=c, leads=leads, status=status, error=error,
        counts=status_counts(db, {"campaign_id": c["_id"]}),
        funnel=funnel(status_counts(db, {"campaign_id": c["_id"]})),
        sample=sample, note_preview=fit_note(note_raw), note_len=len(note_raw), too_long=too_long,
        message_preview=render(c.get("message_template", ""), sample, c) if sample else "",
        unknown=unknown_placeholders(templates_text),
        empty_fields=empty_campaign_placeholders(templates_text, c),
        last_import=(c.get("imports") or [None])[-1] if imported else None,
        jb=c.get("juicebox") or {}, JB_LABELS=_jb_labels(),
        test_mode=test_mode, test_lead=test_lead, test_lead_here=here, slots=slots, TEST_SLOTS=TEST_SLOTS,
        test_lead_campaign=(db.campaigns.find_one({"_id": test_lead["campaign_id"]}, {"name": 1})
                            if test_lead and not here else None),
        settings_test_url=st["test_profile_url"],
    )


def _jb_labels():
    from ..bot.juicebox import KIND_LABELS
    return KIND_LABELS


@app.post("/campaigns/{cid}")
def campaign_update(cid: str, name: str = Form(...), note_template: str = Form(""),
                    message_template: str = Form(""), hiring_company: str = Form(""), role: str = Form(""),
                    job_url: str = Form(""), pitch: str = Form("")):
    db = get_db()
    c = _get_campaign(db, cid)
    details = {"hiring_company": hiring_company, "role": role, "job_url": job_url, "pitch": pitch}
    db.campaigns.update_one({"_id": c["_id"]}, {"$set": {
        "name": name.strip(), "note_template": note_template.strip(),
        "message_template": message_template.strip(), "updated_at": utcnow(),
        **{k: (details[k] or "").strip() for k in CAMPAIGN_DETAILS}}})
    return RedirectResponse(f"/campaigns/{cid}", 303)


@app.post("/campaigns/{cid}/test-slot/{slot}")
def campaign_test_slot(cid: str, slot: int):
    """Start (or restart) test slot N: the test profile stands in for the campaign's N-th person."""
    db = get_db()
    c = _get_campaign(db, cid)
    try:
        start_test_slot(db, c["_id"], slot)
    except ValueError as e:
        return RedirectResponse(f"/campaigns/{cid}?error=" + str(e).replace(" ", "+"), 303)
    request_wake(db)
    return RedirectResponse(f"/campaigns/{cid}", 303)


@app.post("/campaigns/{cid}/juicebox/retry")
def campaign_juicebox_retry(cid: str):
    db = get_db()
    c = _get_campaign(db, cid)
    if (c.get("juicebox") or {}).get("url"):
        db.campaigns.update_one({"_id": c["_id"]}, {"$set": {"juicebox.status": "pending", "juicebox.error": None,
                                                             "juicebox.requested_at": utcnow()}})
        request_wake(db)
    return RedirectResponse(f"/campaigns/{cid}", 303)


@app.post("/campaigns/{cid}/status")
def campaign_status(cid: str, value: str = Form(...)):
    db = get_db()
    c = _get_campaign(db, cid)
    if value not in ("active", "paused", "archived"):
        raise HTTPException(400)
    db.campaigns.update_one({"_id": c["_id"]}, {"$set": {"status": value}})
    log_event(db, "campaign", f"'{c['name']}' set to {value}")
    request_wake(db)
    return RedirectResponse(f"/campaigns/{cid}", 303)


@app.post("/campaigns/{cid}/import")
async def campaign_import(cid: str, file: UploadFile = File(...)):
    db = get_db()
    c = _get_campaign(db, cid)
    summary = import_csv(db, c["_id"], await file.read())
    log_event(db, "campaign", f"added {summary['imported']} leads to '{c['name']}'")
    request_wake(db)
    return RedirectResponse(f"/campaigns/{cid}?imported=1", 303)


# ---------------------------------------------------------------- leads

@app.get("/leads")
def leads(request: Request, status: str = "", q: str = "", campaign: str = ""):
    db = get_db()
    query: dict = {}
    if status in S.ALL:
        query["status"] = status
    if campaign and oid(campaign):
        query["campaign_id"] = oid(campaign)
    if q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        query["$or"] = [{"full_name": rx}, {"display_name": rx}, {"company": rx}, {"title": rx}]
    sort = "replied_at" if status == S.REPLIED else "updated_at"
    rows = list(db.leads.find(query).sort(sort, -1).limit(500))
    return page(request, "leads.html", leads=rows, status=status, q=q, campaign=campaign,
                counts=status_counts(db), names={c["_id"]: c["name"] for c in db.campaigns.find({}, {"name": 1})})


@app.get("/leads/{lid}")
def lead_detail(request: Request, lid: str):
    db = get_db()
    l = _get_lead(db, lid)
    return page(request, "lead.html", l=l, c=db.campaigns.find_one({"_id": l.get("campaign_id")}) or {},
                events=list(db.events.find({"lead_id": l["_id"]}).sort("ts", 1)))


@app.post("/leads/{lid}/action")
def lead_action(lid: str, action: str = Form(...)):
    db = get_db()
    l = _get_lead(db, lid)
    if action == "requeue":
        set_lead(db, l, status=S.QUEUED, attempts=0, last_error=None, skip_reason=None)
    elif action == "skip":
        set_lead(db, l, status=S.SKIPPED, skip_reason="skipped by hand")
    elif action == "mark_replied":
        set_lead(db, l, status=S.REPLIED, replied_at=utcnow(), reply_snippet=l.get("reply_snippet") or "(marked by hand)")
    else:
        raise HTTPException(400)
    log_event(db, "manual", action.replace("_", " "), l)
    return RedirectResponse(f"/leads/{lid}", 303)


@app.get("/screenshots/{name}")
def screenshot(name: str):
    if not re.fullmatch(r"[\w\-.]+\.png", name):
        raise HTTPException(404)
    path = os.path.join(Config.SCREENSHOT_DIR, name)
    if not os.path.isfile(path):
        raise HTTPException(404)
    return FileResponse(path)


# ---------------------------------------------------------------- settings

@app.get("/settings")
def settings_page(request: Request, saved: int = 0, error: str = ""):
    db = get_db()
    live_reach = db.leads.count_documents({"status": S.QUEUED, "is_test": {"$ne": True},
                                           "campaign_id": {"$in": [c["_id"] for c in db.campaigns.find({"status": "active"}, {"_id": 1})]}})
    return page(request, "settings.html", saved=saved, error=error, defaults=DEFAULT_SETTINGS, live_reach=live_reach)


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    db = get_db()
    vals: dict = {}
    for k in INT_SETTINGS:
        if form.get(k, "") != "":
            vals[k] = max(0, int(float(form[k])))
    for k in FLOAT_SETTINGS:
        if form.get(k, "") != "":
            vals[k] = min(100.0, max(0.0, float(form[k]))) / 100  # form shows percent
    for k in BOOL_SETTINGS:
        vals[k] = form.get(k) == "on"
    vals["work_days"] = sorted(int(d) for d in form.getlist("work_days"))
    vals["timezone"] = (form.get("timezone") or DEFAULT_SETTINGS["timezone"]).strip()
    vals["notify_emails"] = (form.get("notify_emails") or "").strip()
    vals["test_profile_url"] = (form.get("test_profile_url") or "").strip()
    vals["test_profile_name"] = " ".join((form.get("test_profile_name") or "").split())
    try:
        to_local(utcnow(), vals["timezone"])
    except Exception:
        vals["timezone"] = DEFAULT_SETTINGS["timezone"]
    before = get_settings(db)
    error = ""
    if before["test_mode"] and not vals["test_mode"] and (form.get("live_confirm") or "").strip() != "LIVE":
        vals["test_mode"] = True
        error = "Test mode is still on. To go live, untick it and type LIVE in the box."
    test_mode = vals.pop("test_mode")
    update_settings(db, vals)
    _tz_cache["tz"] = None
    if before["test_mode"] != test_mode:
        set_test_mode(db, test_mode)
        log_event(db, "settings", "test mode on: only the test profile is contacted" if test_mode
                  else "test mode OFF: LIVE, real people are contacted")
    request_wake(db)
    if error:
        return RedirectResponse("/settings?error=" + error.replace(" ", "+"), 303)
    return RedirectResponse("/settings?saved=1", 303)
