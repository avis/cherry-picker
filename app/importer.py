"""Import a Juicebox CSV export into a campaign.

Juicebox's export columns vary by export type, so columns are detected by header
aliases, and the LinkedIn column is also detected by its values (linkedin.com/in/...).
LinkedIn's own Connections.csv format (First Name, Last Name, URL, Company, Position) works too.
"""
import csv
import io
import re
import unicodedata
from typing import Optional
from urllib.parse import unquote, urlparse

from pymongo.errors import BulkWriteError

from .db import utcnow
from .store import S

ALIASES = {
    "linkedin_url": ["linkedin url", "linkedin", "linkedin profile", "linkedin profile url",
                     "profile url", "linkedin link", "li url", "url", "linkedin_url"],
    "first_name": ["first name", "firstname", "given name"],
    "last_name": ["last name", "lastname", "surname", "family name"],
    "full_name": ["full name", "name", "candidate name", "candidate", "person"],
    "title": ["title", "job title", "current title", "position", "current position",
              "current role", "role", "headline"],
    "company": ["company", "current company", "company name", "current company name",
                "organization", "employer", "current employer"],
    "location": ["location", "city", "locality", "region", "geo"],
    "email": ["email", "email address", "work email", "personal email", "emails"],
}

_IN_URL = re.compile(r"linkedin\.com/in/([^/?#\s]+)", re.I)


def _norm_header(h: str) -> str:
    h = (h or "").replace("﻿", "").strip().lower()
    h = re.sub(r"[_\-]+", " ", h)
    return re.sub(r"\s+", " ", h)


def profile_key(url: str) -> Optional[str]:
    """'https://www.linkedin.com/in/Jane-Doe-12ab/?x=1' -> 'jane-doe-12ab'. None if not a /in/ URL."""
    if not url:
        return None
    m = _IN_URL.search(url.strip())
    if not m:
        # bare path like /in/jane-doe/
        p = urlparse(url.strip())
        m2 = re.match(r"^/in/([^/?#]+)", p.path or "")
        if not m2:
            return None
        slug = m2.group(1)
    else:
        slug = m.group(1)
    slug = unquote(slug).strip().strip("/").lower()
    return slug or None


def canonical_profile_url(key: str) -> str:
    return f"https://www.linkedin.com/in/{key}/"


def clean_name(name: str) -> str:
    """Strip credentials/emoji: 'Jane Doe, MBA 🚀' -> 'Jane Doe'."""
    if not name:
        return ""
    name = name.split(",")[0]
    name = re.sub(r"\(.*?\)|\[.*?\]", " ", name)
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] in ("L", "M", "Z", "P") or ch in "-'.")
    return re.sub(r"\s+", " ", name).strip(" -.'")


def name_key(name: str) -> str:
    """Normalised name for matching inbox participants to leads."""
    n = clean_name(name)
    n = unicodedata.normalize("NFKD", n)
    n = "".join(ch for ch in n if not unicodedata.combining(ch))
    n = re.sub(r"[^a-z\s\-']", " ", n.lower())
    return re.sub(r"\s+", " ", n).strip()


def _split_name(full: str) -> tuple[str, str]:
    parts = clean_name(full).split()
    if parts and parts[0].lower().rstrip(".") in ("dr", "mr", "mrs", "ms", "prof"):
        parts = parts[1:]
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


def _read_rows(data: bytes) -> tuple[list[str], list[dict]]:
    text = data.decode("utf-8-sig", errors="replace")
    sample = text[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows = [r for r in reader if any((v or "").strip() for v in r.values() if isinstance(v, str))]
    return list(reader.fieldnames or []), rows


def detect_mapping(headers: list[str], rows: list[dict]) -> dict:
    normed = {h: _norm_header(h) for h in headers}
    mapping: dict[str, Optional[str]] = {}
    for field, aliases in ALIASES.items():
        found = None
        for alias in aliases:  # alias order = priority
            for h, n in normed.items():
                if n == alias:
                    found = h
                    break
            if found:
                break
        mapping[field] = found
    # LinkedIn column: prefer the column whose values actually look like /in/ URLs
    best, best_hits = None, 0
    for h in headers:
        hits = sum(1 for r in rows[:200] if _IN_URL.search(str(r.get(h) or "")))
        if hits > best_hits:
            best, best_hits = h, hits
    if best:
        mapping["linkedin_url"] = best
    elif mapping["linkedin_url"] is None:
        for h, n in normed.items():
            if "linkedin" in n:
                mapping["linkedin_url"] = h
                break
    return mapping


def parse_csv(data: bytes) -> tuple[dict, list[dict], dict]:
    """Returns (mapping, parsed_leads, problems) without touching the database."""
    headers, rows = _read_rows(data)
    mapping = detect_mapping(headers, rows)
    leads, problems = [], {"missing_url": 0, "invalid_url": 0, "dupe_in_file": 0}
    seen = set()
    for r in rows:
        def g(field):
            col = mapping.get(field)
            return (r.get(col) or "").strip() if col else ""

        url = g("linkedin_url")
        if not url:
            problems["missing_url"] += 1
            continue
        key = profile_key(url)
        if not key:
            problems["invalid_url"] += 1  # e.g. Sales Navigator / Recruiter-only URLs
            continue
        if key in seen:
            problems["dupe_in_file"] += 1
            continue
        seen.add(key)
        first, last, full = g("first_name"), g("last_name"), g("full_name")
        if not full:
            full = " ".join(x for x in (first, last) if x)
        if not first and full:
            first, last2 = _split_name(full)
            last = last or last2
        leads.append({
            "url_key": key,
            "linkedin_url": canonical_profile_url(key),
            "input_url": url,
            "full_name": clean_name(full) or full,
            "first_name": clean_name(first) or first,
            "last_name": last,
            "title": g("title"),
            "company": g("company"),
            "location": g("location"),
            "email": g("email"),
            "raw": {k: v for k, v in r.items() if k},
        })
    return mapping, leads, problems


def import_csv(db, campaign_id, data: bytes) -> dict:
    """Parse a Juicebox/LinkedIn CSV into the campaign as queued leads (test mode keeps the worker
    from contacting them; see store.contactable_filter)."""
    mapping, leads, problems = parse_csv(data)
    return insert_leads(db, campaign_id, leads, problems, mapping, source="csv")


def insert_leads(db, campaign_id, leads: list[dict], problems: dict | None = None,
                 mapping: dict | None = None, source: str = "csv") -> dict:
    """Insert parsed people as QUEUED leads. Anyone already in the system (any campaign) is skipped."""
    problems = problems or {}
    keys = [l["url_key"] for l in leads]
    existing = {d["url_key"] for d in db.leads.find({"url_key": {"$in": keys}}, {"url_key": 1})}
    now = utcnow()
    docs = []
    for l in leads:
        if l["url_key"] in existing:
            continue
        l = dict(l)
        l.update({
            "campaign_id": campaign_id, "status": S.QUEUED, "created_at": now, "updated_at": now,
            "attempts": 0,
        })
        docs.append(l)
    inserted = 0
    if docs:
        try:
            inserted = len(db.leads.insert_many(docs, ordered=False).inserted_ids)
        except BulkWriteError as e:  # race with another import; count what made it
            inserted = e.details.get("nInserted", 0)
    summary = {
        "source": source,
        "rows": len(leads) + sum(problems.values()),
        "imported": inserted,
        "already_in_system": len(leads) - len(docs),
        **problems,
        "mapping": {k: v for k, v in (mapping or {}).items() if v},
        "at": now,
    }
    db.campaigns.update_one({"_id": campaign_id}, {"$push": {"imports": summary}})
    return summary
