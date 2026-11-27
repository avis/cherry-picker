"""Message templates.

Placeholders: {first_name} {last_name} {full_name} {title} {company} {location}
Fallbacks:    {company|your team}  -> uses "your team" when the lead has no company.
"""
import re

FIELDS = ["first_name", "last_name", "full_name", "title", "company", "location"]
NOTE_LIMIT = 300  # LinkedIn connection-note limit on Premium / Recruiter Lite
_PLACEHOLDER = re.compile(r"\{(\w+)(?:\|([^{}]*))?\}")


def render(template: str, lead: dict) -> str:
    def sub(m):
        field, fallback = m.group(1), m.group(2)
        val = (lead.get(field) or "").strip() if field in FIELDS else ""
        return val or (fallback or "").strip()

    out = _PLACEHOLDER.sub(sub, template or "")
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" +([,.!?])", r"\1", out)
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
    return sorted({m.group(1) for m in _PLACEHOLDER.finditer(template or "") if m.group(1) not in FIELDS})
