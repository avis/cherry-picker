"""The outreach worker: one loop, one action at a time.

Order of work on each tick:
  1. inbox scan for replies (every reply_check_minutes, during watch hours, any day)
  2. new-connection scan (every accept_check_minutes, working hours)
  3. follow-up DM to one accepted lead whose delay has passed
  4. one connection invite, if caps/spacing allow
Run:  python -m app.bot.worker
"""
import logging
import os
import random
import signal
import sys
import time
from collections import defaultdict
from datetime import timedelta

from ..config import Config
from ..db import get_db, utcnow
from ..importer import insert_leads, name_key
from ..notify import EmailNotifier
from ..pacing import (followup_due, in_watch_hours, in_work_hours, invite_block_reason,
                      invite_spacing_seconds, message_block_reason, seconds_until_work)
from ..store import (S, acceptance_rate_matured, contactable_filter, get_settings, get_state, maybe_start_first_test_slot,
                     log_event, pause_bot, resume_bot, set_lead, update_state)
from ..templating import fit_note, render
from .driver import DriverError, NeedsAttention

log = logging.getLogger("worker")

MAX_LEAD_ATTEMPTS = 3
MAX_CONSECUTIVE_ERRORS = 5
SESSION_CHECK_MINUTES = 60
HEALTH_CHECK_HOURS = 12  # read-only selector check (drift canary)


class Worker:
    def __init__(self, db, driver, notifier, now=utcnow, screenshot_dir=Config.SCREENSHOT_DIR,
                 juicebox_factory=None):
        self.db, self.driver, self.notifier, self.now = db, driver, notifier, now
        self.screenshot_dir = screenshot_dir
        self.juicebox_factory = juicebox_factory  # () -> started JuiceboxReader

    # ------------------------------------------------------------------ loop
    def run_forever(self, sleep=time.sleep):
        log.info("worker started")
        self._wake_seen = get_state(self.db).get("wake_requested_at")
        while True:
            wait = self.tick()
            self.idle(max(5.0, wait), sleep)

    def idle(self, seconds: float, sleep=time.sleep, step: float = 5.0) -> bool:
        """Sleep up to `seconds`, but wake as soon as the dashboard asks (settings saved, Resume,
        campaign activated, …) and keep the heartbeat fresh so the dashboard shows the bot alive.
        Returns True when woken early."""
        waited, since_beat = 0.0, 0.0
        while waited < seconds:
            chunk = min(step, seconds - waited)
            sleep(chunk)
            waited += chunk
            since_beat += chunk
            st = get_state(self.db)
            wake = st.get("wake_requested_at")
            if wake and wake != getattr(self, "_wake_seen", None):
                self._wake_seen = wake
                return True
            if since_beat >= 60:
                update_state(self.db, heartbeat_at=self.now())
                since_beat = 0.0
        return False

    def tick(self) -> float:
        """Do at most one unit of work. Returns seconds to sleep."""
        s, st, now = get_settings(self.db), get_state(self.db), self.now()
        update_state(self.db, heartbeat_at=now, test_mode=s["test_mode"])
        if st.get("paused"):
            if st.get("pause_kind") in ("login", "checkpoint") and self.driver.looks_logged_in():
                resume_bot(self.db)
                log_event(self.db, "resumed", "LinkedIn session is back; resumed automatically")
                return 5
            self._status("Paused: " + (st.get("pause_reason") or ""))
            return 30
        try:
            wait = self._step(now, s, st)
            if st.get("consecutive_errors"):
                update_state(self.db, consecutive_errors=0)
            return wait
        except NeedsAttention as e:
            shot = self._screenshot("bot", now)
            self._pause(str(e), e.kind, screenshot=shot)
            return 30
        except Exception as e:  # DriverError, Playwright errors, network blips
            log.exception("tick failed")
            n = int(st.get("consecutive_errors") or 0) + 1
            update_state(self.db, consecutive_errors=n, last_error=str(e)[:500], last_error_at=now)
            log_event(self.db, "error", str(e)[:300], screenshot=self._screenshot("bot", now))
            if n >= MAX_CONSECUTIVE_ERRORS:
                self._pause(f"{n} errors in a row (LinkedIn page layout may have changed). Last: {e}", "errors")
            return 120

    def _step(self, now, s, st) -> float:
        if in_watch_hours(now, s) and self._due(st.get("last_health_check"), HEALTH_CHECK_HOURS * 60, now):
            self.health_check(now)
            return self._gap()

        if self.juicebox_factory:
            job = self.db.campaigns.find_one({"juicebox.status": "pending", "status": {"$ne": "archived"}},
                                             sort=[("juicebox.requested_at", 1)])
            if job:
                self.fetch_juicebox(job, s)
                return self._gap()

        if in_watch_hours(now, s) and self._due(st.get("last_reply_check"), s["reply_check_minutes"], now):
            self._ensure_session(st, now)
            self._status("Checking the inbox for replies")
            self.check_replies(now)
            update_state(self.db, last_reply_check=now)
            return self._gap()

        if not in_work_hours(now, s):
            self._status("Idle: outside working hours (still checking replies)" if in_watch_hours(now, s) else "Idle: outside working hours")
            until_work = seconds_until_work(now, s)
            until_reply = s["reply_check_minutes"] * 60 if in_watch_hours(now, s) else 900
            return float(min(until_work, until_reply))

        if self._due(st.get("last_accept_check"), s["accept_check_minutes"], now) and \
                self.db.leads.count_documents({"status": S.INVITED}, limit=1):
            self._ensure_session(st, now)
            self._status("Checking for accepted invitations")
            self.check_acceptances(now, s)
            update_state(self.db, last_accept_check=now)
            return self._gap()

        self.expire_invites(now, s)
        if s["test_mode"]:
            maybe_start_first_test_slot(self.db)
        if self.acceptance_guard(now, s, st):
            return 30

        if message_block_reason(self.db, now, s) is None and \
                not (st.get("next_message_at") and st["next_message_at"] > now):
            lead = self._next_followup(now, s)
            if lead:
                self._ensure_session(st, now)
                self.do_followup(lead, now, s)
                update_state(self.db, next_message_at=now + timedelta(minutes=random.uniform(4, 12)))
                return self._gap()

        reason = invite_block_reason(self.db, now, s, st)
        if reason is None:
            lead = self._next_invite(s)
            if lead:
                self._ensure_session(st, now)
                self.do_invite(lead, now, s)
                return self._gap()
            reason = "nothing queued"
        self._status(f"Waiting: {reason}")
        return 60.0

    # ------------------------------------------------------------------ actions
    def do_invite(self, lead, now, s):
        camp = self.db.campaigns.find_one({"_id": lead["campaign_id"]}) or {}
        tmpl = camp.get("note_template") or ""
        note = fit_note(render(tmpl, lead, camp)) if tmpl else ""
        who = lead.get("full_name") or lead["url_key"]
        self._guard_test_mode(lead, s)
        self._status(self._who_label(lead, f"Inviting {who}"))
        op = None
        if s.get("open_profile_messages") and (camp.get("message_template") or "").strip():
            op = (render("{role|A role} at {hiring_company|our team}", lead, camp),
                  render(camp["message_template"], lead, camp))
        r = self._lead_action(lead, now, lambda: self.driver.send_invite(lead["url_key"], note, False, open_profile=op))

        upd = {"last_action_at": now}
        if r.display_name:
            upd["display_name"] = r.display_name
        if r.profile_key:
            upd["profile_key"] = r.profile_key
        spacing = timedelta(minutes=random.uniform(2, 5))
        if r.status == "sent":
            upd.update(status=S.INVITED, invited_at=now, note_sent=note)
            spacing = timedelta(seconds=invite_spacing_seconds(s))
            log_event(self.db, "invited", (f"note: {note}" if note else "no note") + (f" ({r.detail})" if r.detail else ""), lead)
        elif r.status == "open_profile_sent":
            upd.update(status=S.MESSAGED, messaged_at=now, message_sent=op[1], via_open_profile=True)
            spacing = timedelta(seconds=invite_spacing_seconds(s))
            log_event(self.db, "messaged", "free Open Profile message (no invite needed)", lead)
        elif r.status == "already_connected":
            upd.update(status=S.ACCEPTED, accepted_at=now, already_connected=True,
                       followup_due_at=followup_due(now, s))
            log_event(self.db, "accepted", "already a 1st-degree connection", lead)
        elif r.status == "pending":
            upd.update(status=S.INVITED, invited_at=now)
            log_event(self.db, "invited", "an invite was already pending (sent outside this system)", lead)
        elif r.status in ("weekly_limit", "note_limit"):
            why = "LinkedIn weekly invitation limit" if r.status == "weekly_limit" else "out of invitation notes"
            update_state(self.db, invites_blocked_until=now + timedelta(hours=24), invites_blocked_reason=why)
            log_event(self.db, "invites_blocked", f"{why}; invites paused 24h", lead)
            self.notifier.send(f"LinkedIn outreach: invites paused 24h ({why})",
                               f"{why}. Follow-ups and reply checks continue. Invites resume automatically.")
            set_lead(self.db, lead, **upd)
            return
        elif r.status in ("email_required", "no_connect_button", "profile_unavailable"):
            upd.update(status=S.SKIPPED, skip_reason=r.status.replace("_", " "))
            log_event(self.db, "skipped", r.detail or r.status, lead)
        else:
            raise DriverError(f"unexpected invite result: {r.status}")
        set_lead(self.db, lead, **upd)
        update_state(self.db, next_invite_at=now + spacing)

    def do_followup(self, lead, now, s):
        camp = self.db.campaigns.find_one({"_id": lead["campaign_id"]}) or {}
        tmpl = camp.get("message_template") or ""
        if not tmpl.strip():
            set_lead(self.db, lead, followup_due_at=None)
            log_event(self.db, "followup_skipped", "campaign has no follow-up message", lead)
            return
        text = render(tmpl, lead, camp)
        who = lead.get("display_name") or lead.get("full_name")
        self._guard_test_mode(lead, s)
        self._status(self._who_label(lead, f"Messaging {who}"))
        r = self._lead_action(lead, now, lambda: self.driver.send_message(
            lead.get("profile_key") or lead["url_key"], text, False))
        if r.status == "sent":
            set_lead(self.db, lead, status=S.MESSAGED, messaged_at=now, message_sent=text)
            log_event(self.db, "messaged", text[:300], lead)
        elif r.status == "not_connected":
            # connection list said accepted but profile isn't 1st degree: back to waiting
            set_lead(self.db, lead, status=S.INVITED, accepted_at=None, followup_due_at=None)
            log_event(self.db, "not_connected", "profile is not 1st degree yet; back to invited", lead)
        else:
            set_lead(self.db, lead, status=S.SKIPPED, skip_reason=r.status.replace("_", " "))
            log_event(self.db, "skipped", r.detail or r.status, lead)

    def check_acceptances(self, now, s):
        keys = self.driver.recent_connections()
        n = 0
        for lead in self.db.leads.find({"status": S.INVITED}):
            if lead["url_key"] in keys or lead.get("profile_key") in keys:
                set_lead(self.db, lead, status=S.ACCEPTED, accepted_at=now, followup_due_at=followup_due(now, s))
                log_event(self.db, "accepted", "accepted the connection request", lead)
                n += 1
                if s["notify_on_accept"]:
                    self.notifier.accepted(lead, self.db.campaigns.find_one({"_id": lead["campaign_id"]}))
        log.info("acceptance scan: %d recent connections, %d leads accepted", len(keys), n)

    def check_replies(self, now):
        threads = self.driver.inbox_threads(40)
        by_name = defaultdict(list)
        for lead in self.db.leads.find({"status": {"$in": S.REPLY_WATCH}}):
            for nm in {lead.get("display_name"), lead.get("full_name")}:
                k = name_key(nm or "")
                if k:
                    by_name[k].append(lead)
        for t in threads:
            cands = {l["_id"]: l for l in by_name.get(name_key(t.name), [])}
            if len(cands) != 1:
                continue  # unknown person or ambiguous name: leave it alone
            lead = next(iter(cands.values()))
            if t.from_me:
                if t.thread_url and not lead.get("thread_url"):
                    set_lead(self.db, lead, thread_url=t.thread_url)
                continue
            # Before our DM, only trust *unread* threads so an old conversation with an
            # existing connection isn't mistaken for a reply.
            if lead["status"] != S.MESSAGED and not t.unread:
                continue
            upd = {"status": S.REPLIED, "replied_at": now, "reply_snippet": t.snippet[:500],
                   "thread_url": t.thread_url or lead.get("thread_url")}
            if not lead.get("accepted_at"):
                upd["accepted_at"] = now
            set_lead(self.db, lead, **upd)
            log_event(self.db, "replied", t.snippet[:300], lead)
            self.notifier.reply(lead, self.db.campaigns.find_one({"_id": lead["campaign_id"]}))

    @staticmethod
    def _guard_test_mode(lead, s):
        """Defence in depth: in test mode only the test lead may ever be contacted."""
        if s["test_mode"] and not lead.get("is_test"):
            raise RuntimeError(f"test mode is on but a real lead ({lead.get('url_key')}) was selected; refusing")

    @staticmethod
    def _who_label(lead, text):
        if lead.get("is_test"):
            return f"Test slot {lead.get('test_slot', 1)} (for {lead.get('stands_in_for_name', '?')}): {text}"
        return text

    def fetch_juicebox(self, camp, s):
        """Read every person in the campaign's Juicebox search. Test mode: hold them on the campaign;
        live: queue them as leads. Juicebox problems never pause the LinkedIn work."""
        from .juicebox import JuiceboxNeedsHuman  # local: keeps Playwright out of worker imports in tests
        cid, url = camp["_id"], camp["juicebox"]["url"]
        self._status(f"Reading the Juicebox search for '{camp['name']}'")
        self.db.campaigns.update_one({"_id": cid}, {"$set": {"juicebox.status": "fetching", "juicebox.error": None,
                                                             "juicebox.started_at": self.now()}})

        def progress(total, n):
            self.db.campaigns.update_one({"_id": cid}, {"$set": {"juicebox.found": total, "juicebox.fetched": n}})
            update_state(self.db, heartbeat_at=self.now())

        reader = None
        try:
            reader = self.juicebox_factory()
            res = reader.read_search(url, max_people=int(s.get("juicebox_max_people") or 2000), progress=progress)
        except Exception as e:
            human = isinstance(e, JuiceboxNeedsHuman)
            log.warning("Juicebox read failed for %s: %s", camp["name"], e)
            self.db.campaigns.update_one({"_id": cid}, {"$set": {"juicebox.status": "error", "juicebox.error": str(e)[:300],
                                                                 "juicebox.needs_human": human}})
            log_event(self.db, "juicebox_error", f"'{camp['name']}': {e}"[:300])
            if human:
                self.notifier.send(f"Juicebox needs you: '{camp['name']}'",
                                   f"Reading the Juicebox search stopped: {e}\n\nLinkedIn outreach continues. "
                                   f"Fix it, then press Retry on the campaign page.")
            return
        finally:
            if reader is not None:
                reader.close()
        summary = insert_leads(self.db, cid, res.people, source="juicebox")
        what = f"{summary['imported']} added" + (f", {summary['already_in_system']} already in another campaign"
                                                  if summary["already_in_system"] else "")
        if s["test_mode"]:
            what += " (test mode: none of them is contacted)"
            maybe_start_first_test_slot(self.db)  # the test profile stands in for the top person right away
        self.db.campaigns.update_one({"_id": cid}, {"$set": {
            "juicebox.status": "done", "juicebox.found": res.total, "juicebox.fetched": len(res.people),
            "juicebox.pages": res.pages, "juicebox.kind": res.kind, "juicebox.capped": res.capped,
            "juicebox.finished_at": self.now()}})
        log_event(self.db, "juicebox", f"read {len(res.people)} of {res.total if res.total is not None else '?'} people "
                                       f"from Juicebox for '{camp['name']}': {what}")

    def health_check(self, now):
        """Drift canary: read-only check of the pages the bot relies on, at startup and every
        HEALTH_CHECK_HOURS. A failure pauses the bot (kind 'drift', never auto-resumes) before a
        changed layout can cause a wrong click."""
        self._status("Checking LinkedIn's page layout (read-only)")
        problems = self.driver.health_check()
        update_state(self.db, last_health_check=now, health_problems=problems)
        if problems:
            raise NeedsAttention("drift", "LinkedIn's pages no longer match the bot's selectors: "
                                 + "; ".join(problems)
                                 + ". Run selfcheck, fix app/bot/selectors.py, rebuild the worker, then Resume.")
        log_event(self.db, "health_ok", "LinkedIn page layout check passed")

    def expire_invites(self, now, s):
        cutoff = now - timedelta(days=s["invite_expire_days"])
        res = self.db.leads.update_many({"status": S.INVITED, "invited_at": {"$lte": cutoff}},
                                        {"$set": {"status": S.EXPIRED, "expired_at": now, "updated_at": now}})
        if res.modified_count:
            log_event(self.db, "expired", f"{res.modified_count} invites unanswered after {s['invite_expire_days']} days")

    def acceptance_guard(self, now, s, st) -> bool:
        sample, rate = acceptance_rate_matured(self.db, now)
        tripped_at = int(st.get("guard_tripped_sample") or 0)
        if rate is None or sample < s["acceptance_rate_min_sample"] or sample < tripped_at + 20:
            return False
        if rate >= s["min_acceptance_rate"]:
            return False
        update_state(self.db, guard_tripped_sample=sample)
        self._pause(f"Acceptance rate is {rate:.0%} over {sample} invites (threshold "
                    f"{s['min_acceptance_rate']:.0%}). Low acceptance is a top restriction trigger; "
                    f"tighten the search or the note, then resume.", "acceptance")
        return True

    # ------------------------------------------------------------------ helpers
    def _next_invite(self, s):
        q = {"status": S.QUEUED, **contactable_filter(self.db)}
        return self.db.leads.find_one(q, sort=[("created_at", 1), ("_id", 1)])

    def _next_followup(self, now, s):
        q = {"status": S.ACCEPTED, "followup_due_at": {"$lte": now}, **contactable_filter(self.db)}
        return self.db.leads.find_one(q, sort=[("followup_due_at", 1)])

    def _lead_action(self, lead, now, fn):
        try:
            return fn()
        except NeedsAttention:
            raise
        except Exception as e:
            attempts = int(lead.get("attempts") or 0) + 1
            shot = self._screenshot(str(lead["_id"]), now)
            upd = {"attempts": attempts, "last_error": str(e)[:500], "last_error_at": now}
            if shot:
                upd["screenshot"] = shot
            if attempts >= MAX_LEAD_ATTEMPTS:
                upd.update(status=S.FAILED)
            set_lead(self.db, lead, **upd)
            log_event(self.db, "lead_error", str(e)[:300], lead, screenshot=shot)
            raise

    def _ensure_session(self, st, now):
        last = st.get("last_session_check")
        if not last or (now - last) > timedelta(minutes=SESSION_CHECK_MINUTES):
            self.driver.ensure_session()
            update_state(self.db, last_session_check=now, logged_in=True)

    def _screenshot(self, prefix, now):
        name = f"{prefix}-{now:%Y%m%d-%H%M%S}.png"
        path = self.driver.screenshot(os.path.join(self.screenshot_dir, name))
        return name if path else None

    def _pause(self, reason, kind, screenshot=None):
        pause_bot(self.db, reason, kind)
        update_state(self.db, logged_in=kind not in ("login", "checkpoint"))
        log_event(self.db, "paused", reason, screenshot=screenshot)
        self.notifier.paused(reason)

    def _status(self, text):
        update_state(self.db, current_action=text, status_at=self.now())

    @staticmethod
    def _due(last, minutes, now) -> bool:
        return not last or (now - last) >= timedelta(minutes=minutes)

    @staticmethod
    def _gap() -> float:
        return random.uniform(20, 60)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .driver import LinkedInDriver

    db = get_db()
    s = get_settings(db)
    driver = LinkedInDriver(Config.LINKEDIN_BASE_URL, Config.BROWSER_PROFILE_DIR, headless=Config.HEADLESS,
                            timezone_id=s["timezone"], executable_path=Config.CHROME_EXECUTABLE).start()
    driver.open_home()

    def recipients():
        raw = get_settings(db).get("notify_emails") or os.getenv("NOTIFY_EMAILS", "")
        return [e.strip() for e in raw.replace(";", ",").split(",") if e.strip()]

    def juicebox_reader():
        from .juicebox import JuiceboxReader
        return JuiceboxReader(driver.playwright, Config.JUICEBOX_PROFILE_DIR, headless=Config.HEADLESS,
                              executable_path=Config.CHROME_EXECUTABLE, email=Config.JUICEBOX_EMAIL,
                              password=Config.JUICEBOX_PASSWORD).start()

    worker = Worker(db, driver, EmailNotifier(recipients), juicebox_factory=juicebox_reader)
    update_state(db, last_health_check=None)  # always re-check the layout after a (re)start or rebuild

    def stop(*_):
        driver.close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    worker.run_forever()


if __name__ == "__main__":
    main()
