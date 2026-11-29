"""Message templates.

Lead placeholders:     {first_name} {last_name} {full_name} {title} {company} {location}
Campaign placeholders: {hiring_company} {role} {job_url} {pitch}   (set per campaign in the UI)
Fallbacks:             {company|your team}  -> uses "your team" when the lead has no company.

{company} is always the LEAD's current company; {hiring_company} is the company you hire for.
"""
import re

FIELDS = ["first_name", "last_name", "full_name", "title", "company", "location"]
CAMPAIGN_FIELDS = ["hiring_company", "role", "job_url", "pitch"]
NOTE_LIMIT = 300  # LinkedIn connection-note limit on Premium / Recruiter Lite
_PLACEHOLDER = re.compile(r"\{(\w+)(?:\|([^{}]*))?\}")

DEFAULT_NOTE = ("Hi {first_name}, I'm hiring for {role} at {hiring_company} and your work at "
                "{company|your company} stood out. Would love to connect!")
DEFAULT_MESSAGE = ("Thanks for connecting, {first_name}!\n\n"
                   "{hiring_company} is hiring for {role}. {pitch}\n\n"
                   "Would you be open to a quick 15-minute chat this week?")


def render(template: str, lead: dict, campaign: dict | None = None) -> str:
    campaign = campaign or {}

    def sub(m):
        field, fallback = m.group(1), m.group(2)
        src = lead if field in FIELDS else campaign if field in CAMPAIGN_FIELDS else {}
        val = (src.get(field) or "").strip()
        return val or (fallback or "").strip()

    out = _PLACEHOLDER.sub(sub, template or "")
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" +([,.!?])", r"\1", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return "\n".join(line.strip() for line in out.strip().splitlines())


def fit_note(text: str, limit: int = NOTE_LIMIT) -> str:
    """Trim to the note limit at a word boundary."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "…"


def unknown_placeholders(template: str) -> list[str]:
    known = set(FIELDS) | set(CAMPAIGN_FIELDS)
    return sorted({m.group(1) for m in _PLACEHOLDER.finditer(template or "") if m.group(1) not in known})


def empty_campaign_placeholders(template: str, campaign: dict) -> list[str]:
    """Campaign placeholders used in the template but left blank on the campaign (no fallback)."""
    return sorted({m.group(1) for m in _PLACEHOLDER.finditer(template or "")
                   if m.group(1) in CAMPAIGN_FIELDS and not m.group(2) and not (campaign.get(m.group(1)) or "").strip()})
