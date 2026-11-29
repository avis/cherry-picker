import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.store import S, get_settings, get_state
from app.web.main import app
from tests.seed_demo import seed

CSV = b"Name,Title,Company,LinkedIn URL\nAna Lopez,CTO,Globex,https://www.linkedin.com/in/ana-lopez/\n"


@pytest.fixture
def client(db):
    Config.ADMIN_PASSWORD = "pw"
    c = TestClient(app)
    c.auth = ("admin", "pw")
    yield c
    Config.ADMIN_PASSWORD = ""


def test_auth_required(db):
    Config.ADMIN_PASSWORD = "pw"
    try:
        assert TestClient(app).get("/").status_code == 401
    finally:
        Config.ADMIN_PASSWORD = ""


def test_pages_render(db, client):
    cid = seed(db)
    lead = db.leads.find_one({"status": S.REPLIED})
    for url in ["/", "/campaigns", "/campaigns/new", f"/campaigns/{cid}", f"/campaigns/{cid}?status=replied",
                "/leads", "/leads?status=replied&q=maya", f"/leads/{lead['_id']}", "/settings", "/api/status"]:
        r = client.get(url)
        assert r.status_code == 200, (url, r.text[:500])
    home = client.get("/").text
    assert "Needs you" in home and "Free Thursday afternoon" in home


def test_create_campaign_and_import(db, client):
    from app.store import update_settings
    update_settings(db, {"test_mode": False})  # live: the preview uses the first real lead
    r = client.post("/campaigns", data={"name": "CTOs", "note_template": "Hi {first_name}", "message_template": "Thanks!"},
                    files={"file": ("export.csv", CSV, "text/csv")}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert "Imported <b>1</b>" in page and "Hi Ana" in page
    bad = client.post("/campaigns", data={"name": "x"}, files={"file": ("e.csv", b"Name\nBob\n", "text/csv")})
    assert "No LinkedIn profile URLs" in bad.text


def test_settings_and_bot_actions(db, client):
    form = {"daily_invite_cap": "10", "weekly_invite_cap": "60", "daily_message_cap": "20", "timezone": "America/Chicago",
            "work_start_hour": "8", "work_end_hour": "16", "work_days": ["0", "2", "4"], "min_acceptance_rate": "25",
            "notify_emails": "a@x.com"}
    client.post("/settings", data=form)
    s = get_settings(db)
    assert s["daily_invite_cap"] == 10 and s["work_days"] == [0, 2, 4] and s["test_mode"] is True
    assert s["min_acceptance_rate"] == 0.25 and s["timezone"] == "America/Chicago"
    # unticking test mode without typing LIVE keeps it on
    off = {k: v for k, v in form.items() if k != "test_mode"}
    r = client.post("/settings", data=off)
    assert get_settings(db)["test_mode"] is True and "Test mode is still on" in r.text
    client.post("/settings", data={**off, "live_confirm": "LIVE"})
    assert get_settings(db)["test_mode"] is False
    client.post("/bot/pause")
    assert get_state(db)["paused"]
    client.post("/bot/resume")
    assert not get_state(db)["paused"]


def test_lead_actions(db, client):
    seed(db)
    lead = db.leads.find_one({"status": S.SKIPPED})
    client.post(f"/leads/{lead['_id']}/action", data={"action": "requeue"})
    assert db.leads.find_one({"_id": lead["_id"]})["status"] == S.QUEUED
    assert client.get("/screenshots/../../etc/passwd").status_code == 404


CSV2 = (b"Name,Title,Company,LinkedIn URL\n"
        b"Ana Lopez,CTO,Globex,https://www.linkedin.com/in/ana-lopez/\n"
        b"Bo Kim,VP Eng,Initech,https://www.linkedin.com/in/bo-kim/\n")
ROLE = {"name": "Backend", "hiring_company": "Nouvaza", "role": "a Senior Backend Engineer",
        "pitch": "Small senior team.", "note_template": "Hi {first_name}, hiring {role} at {hiring_company}.",
        "message_template": "Thanks {first_name}! {pitch}"}


def test_new_campaign_form_is_prefilled_with_role_template(db, client):
    page = client.get("/campaigns/new").text
    assert "{hiring_company}" in page and "{role}" in page and "Test mode is on" in page


def test_test_mode_campaign_shows_slots_and_previews_with_test_profile(db, client):
    r = client.post("/campaigns", data=ROLE, files={"file": ("export.csv", CSV2, "text/csv")}, follow_redirects=False)
    c = db.campaigns.find_one()
    assert c["hiring_company"] == "Nouvaza" and "test_mode" not in c
    assert sorted(l["url_key"] for l in db.leads.find()) == ["ana-lopez", "bo-kim"]  # people added, nobody contacted yet
    page = client.get(r.headers["location"]).text
    assert "Slot 1" in page and "Ana Lopez" in page and "Slot 2" in page and "Bo Kim" in page
    assert "Hi Avi, hiring a Senior Backend Engineer at Nouvaza." in page  # test profile's own details
    client.post(f"/campaigns/{c['_id']}/test-slot/1")
    t = db.leads.find_one({"is_test": True})
    assert t["test_slot"] == 1 and t["stands_in_for_name"] == "Ana Lopez"
    bad = client.post(f"/campaigns/{c['_id']}/test-slot/3", follow_redirects=False)
    assert "error=" in bad.headers["location"]


def test_test_slot_moves_between_campaigns(db, client):
    client.post("/campaigns", data={**ROLE, "name": "A"}, files={"file": ("e.csv", CSV2, "text/csv")})
    csv_b = b"Name,LinkedIn URL\nCy Ng,https://www.linkedin.com/in/cy-ng/\n"
    client.post("/campaigns", data={**ROLE, "name": "B"}, files={"file": ("e.csv", csv_b, "text/csv")})
    a, b = db.campaigns.find_one({"name": "A"}), db.campaigns.find_one({"name": "B"})
    client.post(f"/campaigns/{a['_id']}/test-slot/1")
    assert "is busy with" in client.get(f"/campaigns/{b['_id']}").text
    db.leads.update_one({"is_test": True}, {"$set": {"status": S.REPLIED}})
    client.post(f"/campaigns/{b['_id']}/test-slot/1")
    t = list(db.leads.find({"is_test": True}))
    assert len(t) == 1 and t[0]["campaign_id"] == b["_id"] and t[0]["status"] == S.QUEUED and t[0]["stands_in_for_name"] == "Cy Ng"


def test_campaign_from_juicebox_link(db, client):
    bad = client.post("/campaigns", data={**ROLE, "juicebox_url": "https://example.com/x"})
    home = client.post("/campaigns", data={**ROLE, "juicebox_url": "https://app.juicebox.ai/project/abc/home"})
    assert "a Juicebox link the bot can read" in home.text
    for link, kind in (("https://app.juicebox.ai/project/abc/shortlist", "shortlist"),
                       ("https://app.juicebox.ai/project/abc/eren?view=sourcing", "agent"),
                       ("https://app.juicebox.ai/search/pfUTXStPJRSWgsehtaOYs6wrAYH7BIsR0ad6CmXk", "share")):
        client.post("/campaigns", data={**ROLE, "name": kind, "juicebox_url": link})
        assert db.campaigns.find_one({"name": kind})["juicebox"]["kind"] == kind
    assert "a Juicebox link the bot can read" in bad.text
    none = client.post("/campaigns", data={**ROLE})
    assert "Paste a Juicebox search link" in none.text
    r = client.post("/campaigns", data={**ROLE, "juicebox_url": "https://app.juicebox.ai/project/abc/search?search_id=xyz"}, follow_redirects=False)
    c = db.campaigns.find_one({"name": ROLE["name"]})
    assert c["juicebox"]["status"] == "pending" and c["juicebox"]["url"].endswith("search_id=xyz") and c["juicebox"]["kind"] == "search"
    assert "Waiting for the worker" in client.get(r.headers["location"]).text


def test_test_profile_settings(db, client):
    client.post("/settings", data={"test_profile_url": "https://www.linkedin.com/in/someone-else/",
                                   "test_profile_name": "  Some   One "})
    s = get_settings(db)
    assert s["test_profile_url"].endswith("/someone-else/") and s["test_profile_name"] == "Some One"
