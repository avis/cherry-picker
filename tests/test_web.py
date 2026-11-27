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
            "notify_emails": "a@x.com"}  # dry_run unchecked -> live
    client.post("/settings", data=form)
    s = get_settings(db)
    assert s["daily_invite_cap"] == 10 and s["work_days"] == [0, 2, 4] and s["dry_run"] is False
    assert s["min_acceptance_rate"] == 0.25 and s["timezone"] == "America/Chicago"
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
