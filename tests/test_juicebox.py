"""The real Juicebox reader against the mock Juicebox search page."""
import os
import shutil
import tempfile

import pytest
from playwright.sync_api import sync_playwright

from app.bot.juicebox import JuiceboxError, JuiceboxNeedsHuman, JuiceboxReader, person_from_card
from tests import mock_juicebox

CHROME = os.getenv("CHROME_EXECUTABLE") or shutil.which("google-chrome") or ""


@pytest.fixture(scope="module")
def site():
    srv, base = mock_juicebox.start()
    with sync_playwright() as pw:
        yield pw, base
    srv.shutdown()


@pytest.fixture
def reader(site):
    pw, base = site
    r = JuiceboxReader(pw, tempfile.mkdtemp(), headless=True, executable_path=CHROME,
                       email="maryam@example.com", password="pw", fast=True).start()
    yield r, base
    r.close()


def test_logs_in_and_reads_every_page(reader):
    r, base = reader
    mock_juicebox.LOG.clear()
    seen = []
    res = r.read_search(f"{base}/project/P1/search?search_id=S1", progress=lambda t, n: seen.append((t, n)))
    assert res.total == 37 and res.pages == 3 and len(res.people) == 37
    assert "login" in mock_juicebox.LOG and "google" not in mock_juicebox.LOG  # never "Continue with Google"
    first = res.people[0]
    assert first == {"url_key": "person-0", "linkedin_url": "https://www.linkedin.com/in/person-0/",
                     "full_name": "Person Aa", "first_name": "Person", "last_name": "Aa",
                     "title": "Engineer 0", "company": "Company 0", "location": ""}  # initials avatar skipped
    assert len({p["url_key"] for p in res.people}) == 37
    assert seen[-1] == (37, 37) and [n for _, n in seen] == [15, 30, 37]


def test_max_people_stops_early(reader):
    r, base = reader
    res = r.read_search(f"{base}/project/P1/search?search_id=S1", max_people=20)
    assert len(res.people) == 20 and res.pages == 2


def test_empty_search(reader):
    r, base = reader
    r.read_search(f"{base}/project/P1/search?search_id=S1", max_people=1)  # logs in
    res = r.read_search(f"{base}/project/P1/search?search_id=EMPTY")
    assert res.total == 0 and res.people == []


def test_verification_code_needs_a_human(reader):
    r, base = reader
    with pytest.raises(JuiceboxNeedsHuman, match="verification code"):
        r.read_search(f"{base}/project/P1/search?search_id=CODE")


def test_rejects_non_search_links(reader):
    r, _ = reader
    with pytest.raises(JuiceboxError, match="not a Juicebox search link"):
        r.read_search("https://app.juicebox.ai/project/P1/home")


def test_person_from_card_ignores_non_profile_links():
    assert person_from_card({"href": "https://linkedin.com/company/acme", "name": "Acme"}) is None
    p = person_from_card({"href": "https://www.linkedin.com/in/Jane-Doe/?x=1", "name": "Jane  Doe",
                          "headline": "Staff Engineer, Platform at Acme Corp"})
    assert (p["url_key"], p["first_name"], p["title"], p["company"]) == ("jane-doe", "Jane", "Staff Engineer, Platform", "Acme Corp")


def test_shortlist_reads_every_page(reader):
    r, base = reader
    res = r.read_search(f"{base}/project/P1/shortlist")
    assert res.kind == "shortlist" and res.total == 50 and len(res.people) == 50 and res.pages == 3
    assert res.people[0]["full_name"] == "Short Aa" and res.people[-1]["url_key"] == "short-49"


def test_agent_link_reads_only_approved_profiles(reader):
    r, base = reader
    for link in (f"{base}/project/P1/eren?view=sourcing", f"{base}/project/P1/eren"):  # whatever tab it was copied from
        res = r.read_search(link)
        assert res.kind == "agent" and res.total == 25  # scrolls to load all 25
        assert [p["url_key"] for p in res.people] == [f"approved-{i}" for i in range(25)]  # never "awaiting"
        assert all(p["title"] == "" for p in res.people)


def test_share_link_reads_the_30_shown_and_never_edits(reader):
    r, base = reader
    mock_juicebox.LOG.clear()
    res = r.read_search(f"{base}/search/pfUTXStPJRSWgsehtaOYs6wrAYH7BIsR0ad6CmXk")
    assert res.kind == "share" and res.total is None and len(res.people) == 30 and res.capped
    assert "edit" not in mock_juicebox.LOG  # never "Edit Search" (it duplicates the search)


def test_summary_text_is_not_taken_as_title():
    from app.bot.juicebox import READ_CARDS_JS  # noqa: F401  (logic lives in JS; checked via the agent test)
    p = person_from_card({"href": "https://linkedin.com/in/x", "name": "X Y",
                          "headline": ""})
    assert p["title"] == "" and p["company"] == ""


def test_reopens_on_last_page_viewed_but_reads_from_page_1(reader):
    r, base = reader
    url = f"{base}/project/P1/search?search_id=S1"
    r.read_search(url)  # ends on page 3; Juicebox remembers that
    res = r.read_search(url)
    assert len(res.people) == 37 and res.people[0]["url_key"] == "person-0" and not res.incomplete
