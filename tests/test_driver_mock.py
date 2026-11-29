"""Runs the real Playwright driver against the mock LinkedIn pages (Nov 2026 markup + traps)."""
import os
import shutil
import tempfile
import time

import pytest

from app.bot.driver import DriverError, LinkedInDriver, NeedsAttention
from tests.mock_linkedin import server

CHROME = os.getenv("CHROME_EXECUTABLE") or shutil.which("google-chrome") or ""


@pytest.fixture(scope="module")
def drv():
    srv, base = server.start()
    profile = tempfile.mkdtemp()
    d = LinkedInDriver(base, profile, headless=True, executable_path=CHROME, fast=True).start()
    yield d
    d.close()
    srv.shutdown()


def recorded(kind):
    time.sleep(0.3)
    return [r for r in server.RECORDED if r.get("kind") == kind]


@pytest.fixture(autouse=True)
def no_forbidden_clicks():
    """Whatever a test does, the driver never clicks a sidebar control, the InMail menu item,
    or opens a conversation from the inbox list."""
    before = {k: len(recorded(k)) for k in ("wrong_click", "inmail_click", "thread_opened", "withdraw_click")}
    yield
    after = {k: len(recorded(k)) for k in before}
    assert after == before, f"forbidden click happened: {before} -> {after}"


def test_session_ok(drv):
    drv.ensure_session()
    assert drv.looks_logged_in()


def test_invite_with_note(drv):
    r = drv.send_invite("jane-doe", "Hi Jane, love what Acme is doing.", dry_run=False)
    assert r.status == "sent", r
    assert r.display_name == "Jane Doe" and r.detail == ""
    assert recorded("invite")[-1] == {"kind": "invite", "name": "Jane Doe", "note": "Hi Jane, love what Acme is doing."}
    # the open conversation bubble's own Send button was never pressed
    assert not [m for m in recorded("message") if m["name"] == "Somebody Else"]


def test_invite_via_more_menu_portal_without_note(drv):
    r = drv.send_invite("menu-person", "", dry_run=False)
    assert r.status == "sent", r
    assert recorded("invite")[-1]["name"] == "Menu Person" and recorded("invite")[-1]["note"] == ""


def test_invite_legacy_layout(drv):
    r = drv.send_invite("legacy-person", "Hello", dry_run=False)
    assert r.status == "sent" and r.display_name == "Legacy Person", r


def test_connect_for_someone_else_is_never_clicked(drv):
    before = len(recorded("invite"))
    with pytest.raises(DriverError, match="refusing to click"):
        drv.send_invite("mismatch-person", "hi", dry_run=False)
    assert len(recorded("invite")) == before


def test_dry_run_never_clicks_connect(drv):
    before = len(recorded("invite"))
    for key in ("jane-doe", "menu-person"):
        r = drv.send_invite(key, "note", dry_run=True)
        assert r.status == "dry_run", r
    assert len(recorded("invite")) == before


@pytest.mark.parametrize("key,status", [
    ("friend", "already_connected"),
    ("pending-person", "pending"),
    ("menu-pending", "pending"),  # pending invite shown only under More
    ("email-person", "email_required"),
    ("limit-person", "weekly_limit"),
    ("follow-only", "no_connect_button"),
    ("does-not-exist", "profile_unavailable"),
])
def test_invite_edge_cases(drv, key, status):
    r = drv.send_invite(key, "hello", dry_run=False)
    assert r.status == status, r


def test_message_connected(drv):
    r = drv.send_message("friend", "Thanks for connecting!\nOpen to a chat?", dry_run=False)
    assert r.status == "sent" and r.detail == "", r
    assert recorded("message")[-1]["name"] == "Old Friend"
    assert recorded("message")[-1]["text"].replace("\r", "") == "Thanks for connecting!\nOpen to a chat?"


def test_message_dry_run_and_not_connected(drv):
    before = len(recorded("message"))
    assert drv.send_message("friend", "hi", dry_run=True).status == "dry_run"
    assert drv.send_message("jane-doe", "hi", dry_run=False).status == "not_connected"
    # "· 1st" badge but the card still offers Connect: second signal says not connected
    assert drv.send_message("fake-first", "hi", dry_run=False).status == "not_connected"
    assert len(recorded("message")) == before


@pytest.mark.parametrize("key,why", [("subject-person", "Subject field"), ("wrong-window", "did not open")])
def test_message_refuses_unrecognised_compose_window(drv, key, why):
    """InMail-style compose or another person's window: stop before typing a single character."""
    typed, sent = len(recorded("typed")), len(recorded("message"))
    with pytest.raises(DriverError, match=why):
        drv.send_message(key, "hello there", dry_run=False)
    assert len(recorded("typed")) == typed and len(recorded("message")) == sent


def test_connections_scoped_to_connection_cards(drv):
    assert drv.recent_connections(scrolls=1) == {"friend", "jane-doe"}  # not the "People you may know" link


def test_inbox_reads_overlay_focused_and_other_without_opening_threads(drv):
    toggles = len(recorded("overlay_toggle"))
    threads = drv.inbox_threads()
    assert [(t.name, t.from_me, t.unread) for t in threads] == [
        ("Old Friend", False, True), ("Jane Doe", True, False), ("Recruiter Spam", False, True)]
    assert threads[0].snippet == "Sounds great, let's talk Tuesday"
    assert threads[1].snippet == "Hi Jane, love what Acme is doing."
    assert threads[0].thread_url == ""  # overlay rows carry no thread link
    after_first = len(recorded("overlay_toggle"))
    assert after_first - toggles <= 1
    # LinkedIn remembers the open list: a second read must not collapse it
    assert [t.name for t in drv.inbox_threads()] == ["Old Friend", "Jane Doe", "Recruiter Spam"]
    assert len(recorded("overlay_toggle")) == after_first
    selected = drv.page.locator("#msg-overlay [role=tab][aria-selected=true]").inner_text()
    assert selected == "Focused"  # left the way the recruiter had it


def test_health_check_passes_on_current_layout(drv):
    assert drv.health_check() == []


@pytest.mark.parametrize("key,kind", [("logged-out", "login"), ("challenged", "checkpoint"), ("restricted-me", "restricted")])
def test_blockers_raise(drv, key, kind):
    with pytest.raises(NeedsAttention) as e:
        drv.send_invite(key, "", dry_run=False)
    assert e.value.kind == kind


def test_free_open_profile_message_instead_of_invite(drv):
    invites = len(recorded("invite"))
    r = drv.send_invite("open-person", "note", dry_run=False, open_profile=("A role at Acme", "Hello Open\nChat?"))
    assert r.status == "open_profile_sent", r
    m = recorded("message")[-1]
    assert m["name"] == "Open Person" and m["subject"] == "A role at Acme" and m["text"].replace("\r", "") == "Hello Open\nChat?"
    assert len(recorded("invite")) == invites


def test_inmail_credit_compose_is_never_used(drv):
    """Message would cost a credit: nothing is typed, and the normal invite goes out instead."""
    typed, msgs = len(recorded("typed")), len(recorded("message"))
    r = drv.send_invite("credit-person", "Hi", dry_run=False, open_profile=("A role", "Hello"))
    assert r.status == "sent", r
    assert recorded("invite")[-1]["name"] == "Credit Person"
    assert len(recorded("typed")) == typed and len(recorded("message")) == msgs


def test_open_profile_not_tried_unless_asked(drv):
    msgs = len(recorded("message"))
    assert drv.send_invite("open-person", "Hi", dry_run=False).status == "sent"
    assert len(recorded("message")) == msgs


def test_rehearse_does_everything_but_send(drv):
    before = len(recorded("invite"))
    r = drv.send_invite("jane-doe", "Hi Jane, a rehearsal note.", dry_run=False, rehearse=True)
    assert r.status == "rehearsed" and "Send NOT clicked" in r.detail, r
    assert len(recorded("invite")) == before
    assert drv.page.locator("dialog[open]").count() == 0  # nothing left open
