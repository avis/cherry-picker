"""Runs the real Playwright driver against the mock LinkedIn pages."""
import os
import shutil
import tempfile
import time

import pytest

from app.bot.driver import LinkedInDriver, NeedsAttention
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


def test_session_ok(drv):
    drv.ensure_session()
    assert drv.looks_logged_in()


def test_invite_with_note(drv):
    r = drv.send_invite("jane-doe", "Hi Jane, love what Acme is doing.", dry_run=False)
    assert r.status == "sent", r
    assert r.display_name == "Jane Doe" and r.detail == ""
    assert recorded("invite")[-1] == {"kind": "invite", "name": "Jane Doe", "note": "Hi Jane, love what Acme is doing."}
    assert not recorded("wrong_click")


def test_invite_via_more_menu_without_note(drv):
    r = drv.send_invite("menu-person", "", dry_run=False)
    assert r.status == "sent", r
    assert recorded("invite")[-1]["name"] == "Menu Person" and recorded("invite")[-1]["note"] == ""
    assert not recorded("wrong_click")


def test_dry_run_never_clicks_connect(drv):
    before = len(recorded("invite"))
    r = drv.send_invite("jane-doe", "note", dry_run=True)
    assert r.status == "dry_run"
    assert len(recorded("invite")) == before


@pytest.mark.parametrize("key,status", [
    ("friend", "already_connected"),
    ("pending-person", "pending"),
    ("email-person", "email_required"),
    ("limit-person", "weekly_limit"),
    ("follow-only", "no_connect_button"),
    ("does-not-exist", "profile_unavailable"),
])
def test_invite_edge_cases(drv, key, status):
    r = drv.send_invite(key, "hello", dry_run=False)
    assert r.status == status, r
    assert not recorded("wrong_click")


def test_message_connected(drv):
    r = drv.send_message("friend", "Thanks for connecting!\nOpen to a chat?", dry_run=False)
    assert r.status == "sent", r
    assert recorded("message")[-1]["text"].replace("\r", "") == "Thanks for connecting!\nOpen to a chat?"


def test_message_dry_run_and_not_connected(drv):
    before = len(recorded("message"))
    assert drv.send_message("friend", "hi", dry_run=True).status == "dry_run"
    assert drv.send_message("jane-doe", "hi", dry_run=False).status == "not_connected"
    assert len(recorded("message")) == before


def test_connections_and_inbox(drv):
    assert {"friend", "jane-doe"} <= drv.recent_connections(scrolls=1)
    threads = drv.inbox_threads()
    assert [(t.name, t.from_me, t.unread) for t in threads] == [("Old Friend", False, True), ("Jane Doe", True, False)]
    assert threads[0].snippet == "Sounds great, let's talk Tuesday"
    assert threads[0].thread_url == "https://www.linkedin.com/messaging/thread/2-AAA/"


@pytest.mark.parametrize("key,kind", [("logged-out", "login"), ("challenged", "checkpoint"), ("restricted-me", "restricted")])
def test_blockers_raise(drv, key, kind):
    with pytest.raises(NeedsAttention) as e:
        drv.send_invite(key, "", dry_run=False)
    assert e.value.kind == kind
