"""Worker state machine against a scripted fake driver."""
from datetime import timedelta

from app.bot.driver import ActionResult, DriverError, NeedsAttention, Thread
from app.bot.worker import Worker
from app.importer import import_csv
from app.store import S, create_campaign, get_state, resume_bot, update_settings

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

    def send_invite(self, key, note, dry_run):
        self._maybe_raise()
        if getattr(self, "invite_error", None):
            raise self.invite_error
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


def setup(db, clock, dry_run=False):
    cid = create_campaign(db, "Ops leads", "Hi {first_name}, love what {company} is doing.",
                          "Thanks for connecting {first_name}!\nWe're hiring — open to a chat?")
    import_csv(db, cid, CSV)
    update_settings(db, {"dry_run": dry_run, "notify_emails": "team@example.com"})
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


def test_dry_run_never_sends_and_does_not_advance(db, clock):
    w, drv, _ = setup(db, clock, dry_run=True)
    run_ticks(w, clock, 40, minutes=15)
    assert all(dry for _, _, dry in drv.invites)
    assert len(drv.invites) == 3  # each lead checked once
    assert db.leads.count_documents({"status": S.QUEUED}) == 3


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
