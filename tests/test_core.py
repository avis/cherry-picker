from datetime import datetime

from app.importer import import_csv, name_key, parse_csv, profile_key
from app.pacing import in_work_hours, invite_block_reason, seconds_until_work
from app.store import DEFAULT_SETTINGS, create_campaign, funnel, status_counts
from app.templating import fit_note, render, unknown_placeholders

JUICEBOX_CSV = (
    "﻿Full Name,Current Title,Current Company,Location,LinkedIn URL,Email\n"
    "\"Jane Doe, MBA\",Head of Ops,Acme Dental,\"Austin, TX\",https://www.linkedin.com/in/Jane-Doe-12ab/?trk=x,jane@x.com\n"
    "Dr. Raj Patel,Dentist,SmileCo,Houston,linkedin.com/in/rajpatel,\n"
    "No Url Person,PM,Foo,,,\n"
    "Sales Nav,AE,Bar,,https://www.linkedin.com/sales/lead/ACwAAA,\n"
    "Dup Jane,Head of Ops,Acme,,https://linkedin.com/in/jane-doe-12ab,\n"
).encode()

LINKEDIN_CONNECTIONS_CSV = (
    "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
    "Ana,Lopez,https://www.linkedin.com/in/ana-lopez,,Globex,CTO,01 Jan 2026\n"
).encode()


def test_profile_key_variants():
    assert profile_key("https://www.linkedin.com/in/Jane-Doe-12ab/?trk=x") == "jane-doe-12ab"
    assert profile_key("linkedin.com/in/rajpatel") == "rajpatel"
    assert profile_key("https://uk.linkedin.com/in/j%C3%B6rg-m/") == "jörg-m"
    assert profile_key("/in/someone/") == "someone"
    assert profile_key("https://www.linkedin.com/sales/lead/ACwAAA") is None


def test_parse_juicebox_csv():
    mapping, leads, problems = parse_csv(JUICEBOX_CSV)
    assert mapping["linkedin_url"] == "LinkedIn URL"
    assert mapping["full_name"] == "Full Name" and mapping["company"] == "Current Company"
    assert [l["url_key"] for l in leads] == ["jane-doe-12ab", "rajpatel"]
    jane, raj = leads
    assert jane["full_name"] == "Jane Doe" and jane["first_name"] == "Jane"
    assert raj["first_name"] == "Raj" and raj["last_name"] == "Patel"
    assert problems == {"missing_url": 1, "invalid_url": 1, "dupe_in_file": 1}


def test_parse_linkedin_connections_format():
    mapping, leads, _ = parse_csv(LINKEDIN_CONNECTIONS_CSV)
    assert leads[0]["first_name"] == "Ana" and leads[0]["full_name"] == "Ana Lopez"
    assert leads[0]["title"] == "CTO" and leads[0]["company"] == "Globex"


def test_import_dedupes_across_campaigns(db):
    c1 = create_campaign(db, "A", "", "")
    c2 = create_campaign(db, "B", "", "")
    s1 = import_csv(db, c1, JUICEBOX_CSV)
    s2 = import_csv(db, c2, JUICEBOX_CSV)
    assert s1["imported"] == 2
    assert s2["imported"] == 0 and s2["already_in_system"] == 2
    assert funnel(status_counts(db))["queued"] == 2


def test_templates():
    lead = {"first_name": "Jane", "company": "", "title": "Head of Ops"}
    t = "Hi {first_name}, saw your work as {title} at {company|your company}. {unknown}"
    assert render(t, lead) == "Hi Jane, saw your work as Head of Ops at your company."
    assert unknown_placeholders(t) == ["unknown"]
    long = "word " * 100
    assert len(fit_note(long)) <= 300 and fit_note(long).endswith("…")


def test_name_key_matching():
    assert name_key("Jane Doe, MBA 🚀") == name_key("jane doe") == "jane doe"
    assert name_key("José Núñez") == "jose nunez"


def test_work_hours_and_caps(db, clock):
    s = dict(DEFAULT_SETTINGS)
    assert in_work_hours(clock(), s)  # Tue 10:00 PT
    sat = datetime(2026, 12, 5, 18, 0)  # Sat 10:00 PT
    assert not in_work_hours(sat, s)
    # Saturday 10:00 -> Monday 09:00 = 47h
    assert seconds_until_work(sat, s) == 47 * 3600
    assert invite_block_reason(db, clock(), s, {}) is None
    s["daily_invite_cap"] = 0
    assert invite_block_reason(db, clock(), s, {}) == "daily invite cap reached"
