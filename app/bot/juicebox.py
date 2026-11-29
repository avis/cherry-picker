"""Reads the people behind a Juicebox link (app.juicebox.ai) with the recruiter's Juicebox login.

Juicebox has no public API for search results (its MCP server covers shortlists/analytics only and
needs interactive OAuth), so this opens the link in its own persistent browser profile and reads the
list: name + LinkedIn URL (+ "Role at Company" when shown). It never exports (no export credits),
never reveals contact details, never clicks "Edit Search" (that duplicates a search) and never
contacts anyone.

Link kinds (markup verified live 2026-11-27; classes are generated, so rows are found structurally):
  search     /project/<id>/search?search_id=<id>   "Matches (443)", 15 cards/page, Prev 1 2 … Next
  shortlist  /project/<id>/shortlist               "Shortlist (157)", 40 rows/page, "1–40 of 157", icon "Next page"
  agent      /project/<id>/eren?view=sourcing      Agent "Profiles approved (19)" tab only
                                                    (= &leadsTab=contacted; never "awaiting approval")
  share      /search/<token>                       public snapshot: first 30 results only, no total
"""
import logging
import os
import random
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from playwright.sync_api import TimeoutError as PWTimeout

from ..importer import _split_name, canonical_profile_url, clean_name, profile_key

log = logging.getLogger("juicebox")

# The web form insists on https://app.juicebox.ai; here only the path shape is checked (tests use a mock host).
LINK_KINDS = {
    "search": re.compile(r"^https?://[^/]+/project/[^/]+/search\?(?:.*&)?search_id=[\w-]+", re.I),
    "shortlist": re.compile(r"^https?://[^/]+/project/[^/?#]+/shortlist/?(?:[?#].*)?$", re.I),
    "agent": re.compile(r"^https?://[^/]+/project/[^/?#]+/eren/?(?:[?#].*)?$", re.I),
    "share": re.compile(r"^https?://[^/]+/search/[A-Za-z0-9_-]{12,}/?(?:[?#].*)?$", re.I),
}
KIND_LABELS = {"search": "Search", "shortlist": "Shortlist", "agent": "Agent: approved profiles",
               "share": "Shared search (first 30 only)"}
TOTALS = {
    "search": re.compile(r"Matches\s*\(\s*([\d,]+)\s*\)", re.I),
    "shortlist": re.compile(r"Shortlist\s*\(\s*([\d,]+)\s*\)", re.I),
    "agent": re.compile(r"Profiles approved\s*\(\s*([\d,]+)\s*\)", re.I),
}
SHARE_LIMIT = 30
RANGE_TEXT = re.compile(r"(\d[\d,]*)\s*[-–]\s*(\d[\d,]*)\s+of\s+(\d[\d,]*)")  # pager: "406 - 420 of 443"
APPROVED_TAB = re.compile(r"^Profiles approved", re.I)
LINKEDIN_LINK = 'a[href*="linkedin.com/in/"]'
SEARCH_URL = LINK_KINDS["search"]  # kept for callers/tests
AUTH_TEXT = re.compile(r"Log in to Juicebox|Sign up for Juicebox", re.I)
NEXT_BTN = re.compile(r"^Next( page)?$", re.I)   # search: "Next"; shortlist: icon "Next page"
LOGIN_LINK = re.compile(r"^Log ?in$", re.I)
CONTINUE_BTN = re.compile(r"^(Continue|Log ?in|Sign in)$", re.I)   # never "Continue with Google/SSO"
CODE_INPUT = "input[autocomplete=one-time-code], input[name*=code i], input[inputmode=numeric]"

# One result card = the largest ancestor of a LinkedIn link that still holds only that one link
# (stopping before the results header). Name = its first text line that isn't avatar initials.
READ_CARDS_JS = r"""() => {
  const out = [];
  for (const a of document.querySelectorAll('a[href*="linkedin.com/in/"]')) {
    let card = a;
    while (card.parentElement && card.parentElement !== document.body &&
           card.parentElement.querySelectorAll('a[href*="linkedin.com/in/"]').length === 1 &&
           !/Matches\s*\(/.test(card.parentElement.querySelector('h1,h2,h3')?.textContent || '')) card = card.parentElement;
    const lines = [...card.querySelectorAll('*')].filter(e => e.children.length === 0)
      .map(e => (e.textContent || '').trim().replace(/\s+/g, ' ')).filter(Boolean);
    const name = lines.find(t => t.length > 1 && !/^[A-Z]{1,3}$/.test(t) && !/\d/.test(t)) || '';
    const headline = lines.find(t => t !== name && / at /.test(t) && t.length <= 90 && !/[.!?]$/.test(t) && !/\bcandidate\b/i.test(t)) || '';
    out.push({href: a.getAttribute('href') || '', name, headline});
  }
  return out;
}"""


# Scroll the list that holds the LinkedIn links (or the page) to the bottom, to load more rows.
SCROLL_LIST_JS = r"""() => {
  const links = document.querySelectorAll('a[href*="linkedin.com/in/"]');
  const a = links[links.length - 1];
  if (!a) return false;
  let e = a.parentElement;
  while (e && !(e.scrollHeight > e.clientHeight + 20 && /auto|scroll/.test(getComputedStyle(e).overflowY))) e = e.parentElement;
  if (e) { e.scrollTop = e.scrollHeight; return true; }   // the list's own scroll box
  a.scrollIntoView({block: 'end'});                       // or the page itself
  window.scrollTo(0, document.body.scrollHeight);
  return true;
}"""


def link_kind(url: str) -> Optional[str]:
    for kind, rx in LINK_KINDS.items():
        if rx.match((url or "").strip()):
            return kind
    return None


class JuiceboxError(Exception):
    """The search couldn't be read (layout drift, bad link, timeout)."""


class JuiceboxNeedsHuman(JuiceboxError):
    """Juicebox wants a person: verification code, CAPTCHA, unknown login step. Never worked around."""


@dataclass
class SearchResult:
    total: Optional[int]
    people: list = field(default_factory=list)
    pages: int = 0
    kind: str = "search"
    capped: bool = False  # share links: Juicebox shows only the first SHARE_LIMIT people
    incomplete: bool = False  # paging stopped before the end (the campaign page says so)


def person_from_card(card: dict) -> Optional[dict]:
    key = profile_key(card.get("href") or "")
    if not key:
        return None
    name = clean_name(card.get("name") or "")
    first, last = _split_name(name) if name else ("", "")
    title, company = "", ""
    m = re.match(r"^(.*?)\s+at\s+(.+)$", card.get("headline") or "")
    if m:
        title, company = m.group(1).strip(), m.group(2).strip()
    return {"url_key": key, "linkedin_url": canonical_profile_url(key), "full_name": name,
            "first_name": first, "last_name": last, "title": title, "company": company, "location": ""}


class JuiceboxReader:
    def __init__(self, playwright, profile_dir: str, headless: bool = False, executable_path: str = "",
                 email: str = "", password: str = "", fast: bool = False):
        self.pw, self.profile_dir, self.headless = playwright, profile_dir, headless
        self.executable_path = executable_path or None
        self.email, self.password, self.fast = email, password, fast
        self.ctx = self.page = None

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        os.makedirs(self.profile_dir, exist_ok=True)
        self.ctx = self.pw.chromium.launch_persistent_context(
            self.profile_dir, headless=self.headless, executable_path=self.executable_path,
            viewport={"width": 1440, "height": 900}, locale="en-US",
            args=["--no-first-run", "--no-default-browser-check"])
        self.ctx.set_default_timeout(20000)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        return self

    def close(self):
        try:
            self.ctx and self.ctx.close()
        except Exception:
            pass

    def _pause(self, lo=1200, hi=2800):
        self.page.wait_for_timeout(50 if self.fast else random.randint(lo, hi))

    def _visible_text(self, rx) -> bool:
        loc = self.page.get_by_text(rx)
        try:
            return any(loc.nth(i).is_visible() for i in range(min(loc.count(), 3)))
        except Exception:
            return False

    # ------------------------------------------------------------------ login
    def _login(self):
        """Email -> Continue -> password -> Continue. Codes and CAPTCHAs are left to a human."""
        if not (self.email and self.password):
            raise JuiceboxNeedsHuman("Juicebox is logged out and JUICEBOX_EMAIL / JUICEBOX_PASSWORD aren't set")
        p = self.page
        if not p.locator("input[type=email]").filter(visible=True).count():
            link = p.get_by_role("button", name=LOGIN_LINK).or_(p.get_by_role("link", name=LOGIN_LINK)).filter(visible=True)
            if link.count():
                link.first.click()
                self._pause(1500, 2500)
        email = p.locator("input[type=email]").filter(visible=True)
        if not email.count():
            raise JuiceboxNeedsHuman("Juicebox login form not found")
        email.first.fill(self.email)
        p.get_by_role("button", name=CONTINUE_BTN).filter(visible=True).first.click()
        pw = p.locator("input[type=password]").filter(visible=True)
        try:
            pw.first.wait_for(state="visible", timeout=10000)
        except PWTimeout:
            raise JuiceboxNeedsHuman("Juicebox didn't ask for a password (code, link or CAPTCHA step?)")
        pw.first.fill(self.password)
        p.get_by_role("button", name=CONTINUE_BTN).filter(visible=True).first.click()
        for _ in range(30):
            p.wait_for_timeout(500)
            if p.locator(CODE_INPUT).filter(visible=True).count():
                raise JuiceboxNeedsHuman("Juicebox asks for a verification code; log in once in the live browser")
            if not self._visible_text(AUTH_TEXT) and not p.locator("input[type=password]").filter(visible=True).count():
                log.info("logged in to Juicebox")
                return
            err = p.get_by_text(re.compile(r"(incorrect|invalid|wrong).{0,20}(email|password|credentials)", re.I))
            if err.count() and err.first.is_visible():
                raise JuiceboxNeedsHuman("Juicebox rejected the email/password in .env")
        raise JuiceboxNeedsHuman("Juicebox login didn't complete (CAPTCHA?); log in once in the live browser")

    # ------------------------------------------------------------------ reading
    def _wait_results(self, timeout_s: float = 30) -> bool:
        for _ in range(int(timeout_s * 2)):
            if self.page.locator(LINKEDIN_LINK).count():
                return True
            if self._visible_text(AUTH_TEXT):
                return False
            self.page.wait_for_timeout(500)
        return False

    def total(self, kind: str = "search") -> Optional[int]:
        rx = TOTALS.get(kind)
        m = rx.search(self.page.locator("body").inner_text()) if rx else None
        return int(m.group(1).replace(",", "")) if m else None

    def _range(self):
        """(first, last, total) from the pager text, or None."""
        try:
            m = RANGE_TEXT.search(self.page.locator("body").inner_text())
        except Exception:
            return None
        return tuple(int(g.replace(",", "")) for g in m.groups()) if m else None

    def _hrefs(self) -> list:
        return self.page.eval_on_selector_all(LINKEDIN_LINK, "els => els.map(e => e.getAttribute('href'))")

    def _next_page(self) -> bool:
        """Click Next and wait until the NEXT page is fully shown: the pager range starts right after the
        previous one (when there is a pager text) and the rows changed and stopped changing.
        Juicebox scores each candidate with AI as pages are opened, so a page can take a while: up to
        60s per try, 3 tries, and never a second click once the page has started to advance."""
        p = self.page
        before_range, before = self._range(), self._hrefs()
        wait_ms, polls = (250, 240) if not self.fast else (50, 40)

        def advanced(rng, hrefs):
            if before_range and rng:
                return rng[0] == before_range[1] + 1
            return bool(hrefs) and hrefs != before

        for attempt in range(3):
            rng = self._range()
            if before_range and rng and rng[0] > before_range[1] + 1:
                log.warning("Juicebox jumped from %s to %s; stopping", before_range, rng)
                return False
            if not advanced(rng, self._hrefs()):  # only click if the page hasn't started moving yet
                nxt = p.get_by_role("button", name=NEXT_BTN).filter(visible=True)
                if not nxt.count() or nxt.first.is_disabled():
                    return False
                clicked = False
                for i in range(min(nxt.count(), 3)):  # top and bottom pagers; a floating bar can cover one
                    try:
                        nxt.nth(i).click(timeout=4000 if not self.fast else 1500)
                        clicked = True
                        break
                    except PWTimeout:
                        continue
                if not clicked:
                    log.warning("no Juicebox Next button could be clicked")
                    return False
            stable, last = 0, None
            for _ in range(polls):
                p.wait_for_timeout(wait_ms)
                rng, hrefs = self._range(), self._hrefs()
                if before_range and rng and rng[0] > before_range[1] + 1:
                    log.warning("Juicebox jumped from %s to %s; stopping", before_range, rng)
                    return False
                if advanced(rng, hrefs) and hrefs and hrefs != before:
                    stable = stable + 1 if hrefs == last else 0
                    last = hrefs
                    if stable >= 2:  # same rows for 3 polls in a row: fully rendered
                        return True
            log.warning("Juicebox page didn't advance after Next (try %d of 3)", attempt + 1)
        return False

    def _to_first_page(self):
        """Juicebox reopens a search on the last page viewed; go back to page 1 before reading."""
        p = self.page
        for _ in range(40):
            rng = self._range()
            if not rng or rng[0] == 1:
                return
            per_page = max(1, rng[1] - rng[0] + 1)
            current = (rng[0] - 1) // per_page + 1
            nums = [b for b in p.get_by_role("button", name=re.compile(r"^\d{1,4}$")).filter(visible=True).all()]
            lowest = min(nums, key=lambda b: int(b.inner_text().strip())) if nums else None
            target = lowest if lowest is not None and int(lowest.inner_text().strip()) < current else \
                p.get_by_role("button", name=re.compile(r"^Prev(ious)?( page)?$", re.I)).filter(visible=True).first
            before = rng
            try:
                target.click(timeout=4000)
            except Exception:
                log.warning("couldn't go back to page 1 of the Juicebox list")
                return
            for _ in range(60):
                p.wait_for_timeout(250 if not self.fast else 50)
                now = self._range()
                if now and now != before:
                    break
        log.warning("Juicebox list didn't get back to page 1")

    def _collect(self, res: SearchResult, seen: set):
        for card in self.page.evaluate(READ_CARDS_JS):
            person = person_from_card(card)
            if person and person["url_key"] not in seen:
                seen.add(person["url_key"])
                res.people.append(person)

    def _open(self, url: str):
        p = self.page
        p.goto(url, wait_until="domcontentloaded", timeout=45000)
        if self._wait_results(60 if not self.fast else 5):  # AI-scored pages can be slow
            return True
        if self._visible_text(AUTH_TEXT) or p.locator("input[type=email]").filter(visible=True).count():
            self._login()
            p.goto(url, wait_until="domcontentloaded", timeout=45000)
            return self._wait_results(60 if not self.fast else 5)
        return False

    def _select_approved_tab(self):
        """Agent page: make sure the 'Profiles approved' tab is the one shown, never 'awaiting approval'."""
        p = self.page
        tab = p.get_by_role("tab", name=APPROVED_TAB).or_(p.get_by_role("button", name=APPROVED_TAB)).filter(visible=True)
        for _ in range(20 if not self.fast else 10):
            if tab.count():
                break
            p.wait_for_timeout(500)
        if not tab.count():
            raise JuiceboxError("the Agent's 'Profiles approved' tab wasn't found (layout drift?)")
        if tab.first.get_attribute("aria-selected") != "true":
            tab.first.click()
            p.wait_for_timeout(2500 if not self.fast else 300)
        if tab.first.get_attribute("aria-selected") != "true":
            raise JuiceboxError("couldn't switch the Agent panel to 'Profiles approved'")

    def read_search(self, url: str, max_people: int = 2000,
                    progress: Callable[[Optional[int], int], None] = lambda total, n: None) -> SearchResult:
        """Read every person behind a Juicebox search / shortlist / agent / share link."""
        url = (url or "").strip()
        kind = link_kind(url)
        if not kind:
            raise JuiceboxError("not a Juicebox search link (expected a search, shortlist, Agent or share link)")
        if kind == "agent":  # always the approved tab, whatever tab the link was copied from
            url = re.sub(r"/eren/?(?:[?#].*)?$", "/eren?view=sourcing&leadsTab=contacted", url)
        p = self.page
        found = self._open(url)
        if kind == "agent":
            self._select_approved_tab()
            found = self._wait_results(10 if not self.fast else 3)
        res = SearchResult(self.total(kind), kind=kind)
        if not found and res.total and kind in ("search", "shortlist"):
            self._to_first_page()  # reopened on a page that is still loading: start over at page 1
            found = self._wait_results(60 if not self.fast else 5)
        if not found:
            if res.total == 0 or (kind == "agent" and res.total is None and not p.locator(LINKEDIN_LINK).count()
                                  and self._visible_text(APPROVED_TAB)):
                res.total = res.total or 0
                return res
            raise JuiceboxError(f"no people found on the Juicebox {KIND_LABELS[kind].lower()} page (layout drift?)")
        if kind in ("search", "shortlist"):
            self._to_first_page()
        seen: set = set()
        stale = 0
        while True:
            res.pages += 1
            before = len(res.people)
            self._collect(res, seen)
            progress(res.total, len(res.people))
            if kind == "share" or len(res.people) >= max_people or \
                    (res.total is not None and len(res.people) >= res.total):
                break
            nxt = p.get_by_role("button", name=NEXT_BTN).filter(visible=True)
            if nxt.count():  # numbered pages (search, shortlist)
                if nxt.first.is_disabled():
                    break
                if not self._next_page():
                    res.incomplete = True
                    break
                self._pause()
            else:  # one list that loads more rows as it scrolls (agent)
                stale = stale + 1 if len(res.people) == before else 0
                if stale >= 3:
                    break
                p.evaluate(SCROLL_LIST_JS)
                p.wait_for_timeout(1500 if not self.fast else 150)
        res.capped = kind == "share" and len(res.people) >= SHARE_LIMIT
        rng = self._range()
        if rng and rng[1] < rng[2] and len(res.people) < max_people:
            res.incomplete = True  # stopped before the last page
        res.people = res.people[:max_people]
        return res
