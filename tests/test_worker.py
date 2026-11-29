"""Worker state machine against a scripted fake driver."""
from datetime import timedelta

import pytest

from app.bot.driver import ActionResult, DriverError, NeedsAttention, Thread
from app.bot.worker import Worker
from app.importer import import_csv
from app.store import S, create_campaign, get_settings, get_state, resume_bot, update_settings

CSV = (
    "Name,Title,Company,LinkedIn\n"
    "Jane Doe,Head of Ops,Acme,https://www.linkedin.com/in/jane-doe/\n"
    "Raj Patel,Dentist,SmileCo,https://www.linkedin.com/in/raj-patel/\n"
    "Kim Lee,CTO,Globex,https://www.linkedin.com/in/kim-lee/\n"
).encode()


class FakeDriver:
    def __init__(self):
        self.invites, self.messages, self.connections, self.threads = [], [], set(), []
        self.invite_results = {}
        self.raise_next = None
        self.fail = None  # persistent failure mode
        self.logged_in = True

    def _maybe_raise(self):
        if self.fail:
            raise self.fail
        if self.raise_next:
            e, self.raise_next = self.raise_next, None
            raise e

    def ensure_session(self):
        self._maybe_raise()

    def looks_logged_in(self):
        return self.logged_in

    open_profiles: set = set()

    def send_invite(self, key, note, dry_run, open_profile=None):
        self._maybe_raise()
        if getattr(self, "invite_error", None):
            raise self.invite_error
        if open_profile and key in self.open_profiles:
            self.messages.append((key, open_profile[1], dry_run))
            return ActionResult("open_profile_sent", key.replace("-", " ").title(), key)
        self.invites.append((key, note, dry_run))
        status = self.invite_results.get(key, "dry_run" if dry_run else "sent")
        return ActionResult(status, key.replace("-", " ").title(), key)

    def send_message(self, key, text, dry_run):
        self._maybe_raise()
        self.messages.append((key, text, dry_run))
        return ActionResult("dry_run" if dry_run else "sent", key.replace("-", " ").title(), key)

    def recent_connections(self, scrolls=3):
        self._maybe_raise()
        return set(self.connections)

    def inbox_threads(self, limit=30):
        self._maybe_raise()
        return list(self.threads)

    health_problems: list = []
    health_checks = 0

    def health_check(self):
        self._maybe_raise()
        self.health_checks += 1
        return list(self.health_problems)

    def screenshot(self, path):
        return path


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, subject, text, html=None):
        self.sent.append(subject)

    def reply(self, lead, campaign):
        self.sent.append(f"reply:{lead['url_key']}")

    def accepted(self, lead, campaign):
        self.sent.append(f"accepted:{lead['url_key']}")

    def paused(self, reason):
        self.sent.append(f"paused:{reason}")


def setup(db, clock, test_mode=False):
    cid = create_campaign(db, "Ops leads", "Hi {first_name}, love what {company} is doing.",
                          "Thanks for connecting {first_name}!\nWe're hiring — open to a chat?")
    import_csv(db, cid, CSV)
    update_settings(db, {"test_mode": test_mode, "notify_emails": "team@example.com"})
    drv, notif = FakeDriver(), FakeNotifier()
    w = Worker(db, drv, notif, now=clock, screenshot_dir="/tmp/shots")
    return w, drv, notif


def run_ticks(w, clock, n, minutes=10):
    for _ in range(n):
        w.tick()
        clock.advance(minutes=minutes)


def test_full_pipeline(db, clock):
    w, drv, notif = setup(db, clock)
    run_ticks(w, clock, 40, minutes=15)  # 10 hours of ticks
    assert {k for k, _, _ in drv.invites} == {"jane-doe", "raj-patel", "kim-lee"}
    assert drv.invites[0][1] == "Hi Jane, love what Acme is doing."
    assert db.leads.count_documents({"status": S.INVITED}) == 3

    # Jane accepts; next acceptance scan picks it up and schedules the DM
    drv.connections = {"jane-doe"}
    update_settings(db, {"followup_delay_min_hours": 0, "followup_delay_max_hours": 0})
    db.state.update_one({"_id": "bot"}, {"$set": {"last_accept_check": None}})
    clock.advance(hours=13, minutes=30)  # Wed 09:30 PT
    run_ticks(w, clock, 10)
    jane = db.leads.find_one({"url_key": "jane-doe"})
    assert jane["status"] == S.MESSAGED
    assert drv.messages[0][1] == "Thanks for connecting Jane!\nWe're hiring — open to a chat?"

    # Jane replies -> REPLIED + email
    drv.threads = [Thread("Jane Doe", "Sure, happy to chat", "https://www.linkedin.com/messaging/thread/1/", True, False),
                   Thread("Some Stranger", "hey", "", True, False)]
    db.state.update_one({"_id": "bot"}, {"$set": {"last_reply_check": None}})
    w.tick()
    jane = db.leads.find_one({"url_key": "jane-doe"})
    assert jane["status"] == S.REPLIED and jane["reply_snippet"] == "Sure, happy to chat"
    assert "reply:jane-doe" in notif.sent


def test_test_mode_contacts_only_the_test_profile_slot_by_slot(db, clock):
    from app.store import start_test_slot
    w, drv, _ = setup(db, clock, test_mode=True)
    run_ticks(w, clock, 40, minutes=15)
    # slot 1 started by itself: the test profile stands in for the top person, with its own details
    assert drv.invites == [("saranga", "Hi Avi, love what is doing.", False)]
    t = db.leads.find_one({"is_test": True})
    assert t["test_slot"] == 1 and t["stands_in_for_name"] == "Jane Doe" and t["status"] == S.INVITED
    assert db.leads.count_documents({"is_test": {"$ne": True}, "status": S.QUEUED}) == 3  # nobody real touched

    # Avi accepts -> follow-up DM goes to Avi
    drv.connections = {"saranga"}
    update_settings(db, {"followup_delay_min_hours": 0, "followup_delay_max_hours": 0})
    db.state.update_one({"_id": "bot"}, {"$set": {"last_accept_check": None}})
    clock.advance(hours=13, minutes=30)
    run_ticks(w, clock, 10)
    assert [k for k, _, _ in drv.messages] == ["saranga"]

    # after Avi disconnects, slot 2 runs for the 2nd person; slot 1's lead + events are cleared
    cid = t["campaign_id"]
    start_test_slot(db, cid, 2)
    t2 = db.leads.find_one({"is_test": True})
    assert t2["test_slot"] == 2 and t2["stands_in_for_name"] == "Raj Patel" and t2["status"] == S.QUEUED
    assert db.events.count_documents({"lead_id": t["_id"]}) == 0
    drv.connections = set()
    run_ticks(w, clock, 20)
    assert [k for k, _, _ in drv.invites] == ["saranga", "saranga"]
    assert db.leads.count_documents({"is_test": {"$ne": True}, "status": S.QUEUED}) == 3


def test_caps_and_spacing(db, clock):
    w, drv, _ = setup(db, clock)
    update_settings(db, {"daily_invite_cap": 2})
    run_ticks(w, clock, 84, minutes=5)  # 10:00 -> 17:00
    assert len(drv.invites) == 2
    run_ticks(w, clock, 24, minutes=5)  # evening: nothing more
    assert len(drv.invites) == 2


def test_no_work_outside_hours(db, clock):
    w, drv, _ = setup(db, clock)
    clock.advance(days=4)  # Saturday
    run_ticks(w, clock, 20)
    assert drv.invites == []


def test_login_wall_pauses_and_auto_resumes(db, clock):
    w, drv, notif = setup(db, clock)
    drv.raise_next = NeedsAttention("login", "LinkedIn session is logged out.")
    drv.logged_in = False
    w.tick()
    st = get_state(db)
    assert st["paused"] and st["pause_kind"] == "login"
    assert any(s.startswith("paused:") for s in notif.sent)
    w.tick()
    assert get_state(db)["paused"]  # still paused while logged out
    drv.logged_in = True  # user logs in via the live browser
    w.tick()
    assert not get_state(db)["paused"]


def test_restriction_never_auto_resumes(db, clock):
    w, drv, _ = setup(db, clock)
    drv.raise_next = NeedsAttention("restricted", "restricted")
    w.tick()
    for _ in range(3):
        w.tick()
    assert get_state(db)["paused"]


def test_weekly_limit_blocks_invites_only(db, clock):
    w, drv, notif = setup(db, clock)
    drv.invite_results["jane-doe"] = "weekly_limit"
    run_ticks(w, clock, 10, minutes=15)
    assert len(drv.invites) == 1
    assert get_state(db)["invites_blocked_until"] > clock() - timedelta(hours=1)
    assert db.leads.find_one({"url_key": "jane-doe"})["status"] == S.QUEUED
    assert any("weekly invitation limit" in s for s in notif.sent)


def test_skip_and_errors(db, clock):
    w, drv, notif = setup(db, clock)
    drv.invite_results["jane-doe"] = "email_required"
    run_ticks(w, clock, 6, minutes=5)
    assert db.leads.find_one({"url_key": "jane-doe"})["status"] == S.SKIPPED
    # repeated driver errors -> lead FAILED after 3 attempts, bot paused after 5 in a row
    drv.fail = DriverError("selector drift")
    for _ in range(5):
        db.state.update_one({"_id": "bot"}, {"$set": {"last_reply_check": None}})  # every tick hits the driver
        w.tick()
        clock.advance(minutes=5)
    assert get_state(db)["paused"] and get_state(db)["pause_kind"] == "errors"
    resume_bot(db)
    assert not get_state(db)["paused"]


def test_lead_fails_after_three_attempts(db, clock):
    w, drv, _ = setup(db, clock)
    drv.invite_error = DriverError("connect dialog missing")
    run_ticks(w, clock, 12, minutes=5)
    raj = db.leads.find_one({"url_key": "jane-doe"})
    assert raj["status"] == S.FAILED and raj["attempts"] == 3 and raj["screenshot"]


def test_old_thread_not_counted_as_reply_before_dm(db, clock):
    w, drv, notif = setup(db, clock)
    run_ticks(w, clock, 40, minutes=15)
    # an old, already-read conversation with Raj shows up: not a reply to this outreach
    drv.threads = [Thread("Raj Patel", "see you at the conference", "", False, False)]
    db.state.update_one({"_id": "bot"}, {"$set": {"last_reply_check": None}})
    w.tick()
    assert db.leads.find_one({"url_key": "raj-patel"})["status"] == S.INVITED


def test_layout_drift_pauses_and_never_auto_resumes(db, clock):
    w, drv, notif = setup(db, clock)
    drv.logged_in = True
    w.tick()  # first tick of the day: read-only layout check
    assert drv.health_checks == 1 and not get_state(db).get("paused")
    assert db.events.count_documents({"kind": "health_ok"}) == 1

    # 12h later LinkedIn has changed: the canary pauses the bot before any lead is touched
    clock.advance(hours=12, minutes=1)
    update_settings(db, {"watch_start_hour": 0, "watch_end_hour": 24})
    drv.health_problems = ["profile top card: profile top card not found (selector drift?)"]
    invites_before = len(drv.invites)
    w.tick()
    st = get_state(db)
    assert st["paused"] and st["pause_kind"] == "drift" and "selfcheck" in st["pause_reason"]
    assert any(m.startswith("paused:") for m in notif.sent)
    for _ in range(3):  # stays paused even though LinkedIn is logged in
        clock.advance(minutes=30)
        w.tick()
    assert get_state(db)["paused"] and len(drv.invites) == invites_before

    # after a fix + manual Resume the check runs again first
    drv.health_problems = []
    resume_bot(db)
    w.tick()
    assert drv.health_checks == 3 and not get_state(db)["paused"]


def test_test_mode_guard_refuses_real_leads(db, clock):
    """Even if a real lead were selected in test mode, the worker refuses to contact it."""
    w, drv, _ = setup(db, clock, test_mode=True)
    real = db.leads.find_one({"url_key": "jane-doe"})
    with pytest.raises(RuntimeError, match="refusing"):
        w.do_invite(real, clock(), get_settings(db))
    with pytest.raises(RuntimeError, match="refusing"):
        w.do_followup(real, clock(), get_settings(db))
    assert drv.invites == [] and drv.messages == []


def test_going_live_skips_an_uncontacted_test_lead(db, clock):
    from app.store import set_test_mode, start_test_slot
    w, drv, _ = setup(db, clock, test_mode=True)
    start_test_slot(db, db.campaigns.find_one()["_id"], 1)
    set_test_mode(db, False)
    assert db.leads.find_one({"is_test": True})["status"] == S.SKIPPED
    run_ticks(w, clock, 40, minutes=15)
    assert {k for k, _, _ in drv.invites} == {"jane-doe", "raj-patel", "kim-lee"}  # live: real people, never the test lead


class FakeJuicebox:
    def __init__(self, people=None, error=None):
        self.people, self.error, self.calls, self.closed = people or [], error, [], 0

    def read_search(self, url, max_people=2000, progress=lambda t, n: None):
        from app.bot.juicebox import SearchResult
        self.calls.append(url)
        if self.error:
            raise self.error
        progress(len(self.people), len(self.people))
        return SearchResult(len(self.people), list(self.people), 1)

    def close(self):
        self.closed += 1


JB_PEOPLE = [{"url_key": f"jb-{i}", "linkedin_url": f"https://www.linkedin.com/in/jb-{i}/", "full_name": f"Jb Person{i}",
              "first_name": "Jb", "last_name": f"Person{i}", "title": "", "company": "", "location": ""} for i in range(5)]


def _jb_campaign(db, clock, test_mode):
    update_settings(db, {"test_mode": test_mode})
    cid = create_campaign(db, "From Juicebox", "Hi {first_name}", "Thanks!")
    db.campaigns.update_one({"_id": cid}, {"$set": {"juicebox": {
        "url": "https://app.juicebox.ai/project/P/search?search_id=S", "status": "pending", "requested_at": clock()}}})
    return cid


@pytest.mark.parametrize("test_mode", [True, False])
def test_juicebox_job_adds_people_and_test_mode_stands_in_for_the_top_one(db, clock, test_mode):
    cid = _jb_campaign(db, clock, test_mode)
    jb = FakeJuicebox(JB_PEOPLE)
    w = Worker(db, FakeDriver(), FakeNotifier(), now=clock, screenshot_dir="/tmp/shots", juicebox_factory=lambda: jb)
    for _ in range(3):
        w.tick()
        clock.advance(minutes=1)
    c = db.campaigns.find_one({"_id": cid})
    assert jb.calls == [c["juicebox"]["url"]] and jb.closed == 1  # read once, browser closed
    assert c["juicebox"]["status"] == "done" and c["juicebox"]["found"] == 5 and c["juicebox"]["fetched"] == 5
    assert db.leads.count_documents({"url_key": {"$regex": "^jb-"}}) == 5
    t = db.leads.find_one({"is_test": True})
    if test_mode:
        assert t and t["stands_in_for_name"] == "Jb Person0" and t["campaign_id"] == cid
    else:
        assert t is None


def test_juicebox_needing_a_human_does_not_stop_linkedin_work(db, clock):
    from app.bot.juicebox import JuiceboxNeedsHuman
    cid = _jb_campaign(db, clock, True)
    w, drv, notif = setup(db, clock)
    w.juicebox_factory = lambda: FakeJuicebox(error=JuiceboxNeedsHuman("Juicebox asks for a verification code"))
    run_ticks(w, clock, 12, minutes=15)
    c = db.campaigns.find_one({"_id": cid})
    assert c["juicebox"]["status"] == "error" and c["juicebox"]["needs_human"] is True
    assert not get_state(db).get("paused")
    assert drv.invites  # LinkedIn invites for the other campaign carried on


def test_free_open_profile_gets_a_message_instead_of_an_invite(db, clock):
    w, drv, _ = setup(db, clock)
    drv.open_profiles = {"jane-doe"}
    update_settings(db, {"open_profile_messages": True})
    run_ticks(w, clock, 40, minutes=15)
    jane = db.leads.find_one({"url_key": "jane-doe"})
    assert jane["status"] == S.MESSAGED and jane["via_open_profile"]
    assert [k for k, _, _ in drv.messages] == ["jane-doe"]
    assert drv.messages[0][1] == "Thanks for connecting Jane!\nWe're hiring — open to a chat?"
    assert {k for k, _, _ in drv.invites} == {"raj-patel", "kim-lee"}


def test_open_profile_messages_off_by_default(db, clock):
    w, drv, _ = setup(db, clock)
    drv.open_profiles = {"jane-doe"}
    run_ticks(w, clock, 40, minutes=15)
    assert drv.messages == [] and {k for k, _, _ in drv.invites} == {"jane-doe", "raj-patel", "kim-lee"}


def test_idle_wakes_when_the_dashboard_asks_and_keeps_heartbeat(db, clock):
    from app.store import request_wake
    w, drv, _ = setup(db, clock)
    w._wake_seen = get_state(db).get("wake_requested_at")
    naps = []

    def nap(sec):
        naps.append(sec)
        clock.advance(seconds=sec)

    # nothing asked: sleeps the whole time, refreshing the heartbeat every minute
    assert w.idle(130, nap) is False and sum(naps) == 130
    assert get_state(db)["heartbeat_at"] == clock() - timedelta(seconds=10)  # last beat at 120s

    # the dashboard asks (e.g. working hours saved): wakes within one 5s step, not after 30 min
    naps.clear()

    def nap_then_save(sec):
        nap(sec)
        if len(naps) == 3:
            request_wake(db)

    assert w.idle(1800, nap_then_save) is True and sum(naps) == 15
    assert w.idle(10, nap) is False  # the same request doesn't wake it twice
