"""Playwright driver for LinkedIn: one persistent, logged-in browser profile.

Every action is a plain page visit + clicks, the same as doing it by hand.
Safety contract:
  * dry_run=True never clicks Connect or Send.
  * Any login wall, security checkpoint or restriction notice raises NeedsAttention,
    and the worker pauses itself. Nothing here tries to get past those screens.
"""
import logging
import os
import random
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from ..importer import profile_key
from . import selectors as SEL

log = logging.getLogger("driver")


class NeedsAttention(Exception):
    """LinkedIn wants a human (login, checkpoint, restriction). Worker must pause."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class DriverError(Exception):
    """Page didn't look like we expected (selector drift, slow load, ...)."""


@dataclass
class ActionResult:
    status: str
    display_name: str = ""
    profile_key: str = ""
    detail: str = ""


@dataclass
class Thread:
    name: str
    snippet: str
    thread_url: str
    unread: bool
    from_me: bool
    extra: dict = field(default_factory=dict)


class LinkedInDriver:
    def __init__(self, base_url: str, user_data_dir: str, headless: bool = False,
                 timezone_id: str = "America/Los_Angeles", executable_path: str = "",
                 fast: bool = False):
        self.base = base_url.rstrip("/")
        self.user_data_dir = user_data_dir
        self.headless = headless
        self.timezone_id = timezone_id
        self.executable_path = executable_path or None
        self.fast = fast  # tests: skip human-speed pauses
        self._pw = self._ctx = self.page = None

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        os.makedirs(self.user_data_dir, exist_ok=True)
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            self.user_data_dir,
            headless=self.headless,
            executable_path=self.executable_path,
            viewport={"width": 1360, "height": 880},
            locale="en-US",
            timezone_id=self.timezone_id,
            args=["--no-first-run", "--no-default-browser-check"],
        )
        self._ctx.set_default_timeout(20000)
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self

    def close(self):
        for fn in (lambda: self._ctx and self._ctx.close(), lambda: self._pw and self._pw.stop()):
            try:
                fn()
            except Exception:
                pass

    # ------------------------------------------------------------------ helpers
    def _pause(self, lo_ms=1200, hi_ms=3200):
        self.page.wait_for_timeout(50 if self.fast else random.randint(lo_ms, hi_ms))

    def _goto(self, url: str):
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PWTimeout as e:
            raise DriverError(f"timeout loading {url}") from e
        self._pause(1500, 3500)
        self._check_blockers()

    def _text_visible(self, pattern) -> bool:
        loc = self.page.get_by_text(pattern)
        try:
            return any(loc.nth(i).is_visible() for i in range(min(loc.count(), 3)))
        except Exception:
            return False

    def _check_blockers(self):
        url = self.page.url
        path = urlparse(url).path or ""
        if any(p in path for p in SEL.CHECKPOINT_URL_PARTS) or self._text_visible(SEL.SECURITY_CHECK_TEXT):
            raise NeedsAttention("checkpoint", "LinkedIn is showing a security check. Complete it in the live browser.")
        if any(path.startswith(p) for p in SEL.LOGIN_URL_PARTS):
            raise NeedsAttention("login", "LinkedIn session is logged out. Log in once in the live browser.")
        if self._text_visible(SEL.RESTRICTED_TEXT):
            raise NeedsAttention("restricted", "LinkedIn shows an account restriction notice. Stop and review.")

    @staticmethod
    def _first_visible(*locators):
        for loc in locators:
            try:
                n = loc.count()
            except Exception:
                continue
            for i in range(min(n, 6)):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        return None

    def _wait_dialog(self, timeout_ms=8000):
        d = self.page.locator(SEL.DIALOG).last
        try:
            d.wait_for(state="visible", timeout=timeout_ms)
            return d
        except PWTimeout:
            return None

    def _dismiss_dialogs(self):
        for _ in range(3):
            d = self._first_visible(self.page.locator(SEL.DIALOG))
            if not d:
                return
            btn = self._first_visible(d.get_by_role("button", name=SEL.DISMISS_BTN))
            if btn:
                btn.click()
            else:
                self.page.keyboard.press("Escape")
            self._pause(400, 900)

    def profile_url(self, key: str) -> str:
        return f"{self.base}/in/{key}/"

    def _open_profile(self, key: str):
        self._goto(self.profile_url(key))
        card = self.page.locator(SEL.TOP_CARD).first
        try:
            card.wait_for(state="visible", timeout=20000)
        except PWTimeout:
            if self._text_visible(SEL.PROFILE_UNAVAILABLE_TEXT):
                return None
            raise DriverError("profile top card not found (selector drift?)")
        name = card.locator(SEL.PROFILE_NAME).first.inner_text().strip()
        return card, name, (profile_key(self.page.url) or key)

    def screenshot(self, path: str):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.page.screenshot(path=path)
            return path
        except Exception:
            return None

    # ------------------------------------------------------------------ actions
    def looks_logged_in(self) -> bool:
        """Passive check of the current page (no navigation) — used while paused for login."""
        try:
            path = urlparse(self.page.url).path or ""
            if any(path.startswith(p) for p in SEL.LOGIN_URL_PARTS) or \
                    any(p in path for p in SEL.CHECKPOINT_URL_PARTS):
                return False
            return self.page.locator(SEL.GLOBAL_NAV).count() > 0
        except Exception:
            return False

    def open_home(self):
        """Show LinkedIn in the live browser (login page if logged out). No blocker checks."""
        try:
            self.page.goto(f"{self.base}/feed/", wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass

    def ensure_session(self):
        self._goto(f"{self.base}/feed/")
        if self.page.locator(SEL.GLOBAL_NAV).count() == 0:
            raise NeedsAttention("login", "Not logged in to LinkedIn (no navigation bar on /feed/).")

    def send_invite(self, key: str, note: str, dry_run: bool) -> ActionResult:
        opened = self._open_profile(key)
        if not opened:
            return ActionResult("profile_unavailable", detail="profile not found / not visible")
        card, name, pkey = opened
        res = lambda status, detail="": ActionResult(status, name, pkey, detail)  # noqa: E731

        if SEL.FIRST_DEGREE.search(card.inner_text()):
            return res("already_connected")
        if self._first_visible(card.get_by_role("button", name=SEL.PENDING_BTN),
                               card.get_by_role("link", name=SEL.PENDING_BTN)):
            return res("pending", "invite already pending")

        # LinkedIn renders Connect as a <button> on some profiles and as a link on others
        btn = self._first_visible(card.get_by_role("button", name=SEL.CONNECT_BTN),
                                  card.get_by_role("link", name=SEL.CONNECT_BTN))
        if not btn:
            more = self._first_visible(card.get_by_role("button", name=SEL.MORE_BTN))
            if more:
                more.click()
                self._pause(600, 1200)
                menu = self.page.locator(SEL.OPEN_MENU)
                btn = self._first_visible(
                    card.get_by_role("button", name=SEL.CONNECT_BTN),
                    card.get_by_role("link", name=SEL.CONNECT_BTN),
                    card.get_by_role("menuitem", name=SEL.CONNECT_BTN),
                    menu.get_by_role("button", name=SEL.CONNECT_BTN),
                    menu.get_by_role("menuitem", name=SEL.CONNECT_BTN),
                )
        if not btn:
            self.page.keyboard.press("Escape")
            return res("no_connect_button", "no Connect option (Follow-only or restricted profile)")

        if dry_run:
            self.page.keyboard.press("Escape")
            return res("dry_run", f"found Connect for {name}; note {len(note)} chars; not clicked")

        btn.click()
        self._pause(900, 1800)
        dialog = self._wait_dialog()
        if dialog is None:
            if self._first_visible(card.get_by_role("button", name=SEL.PENDING_BTN)) or \
                    self._text_visible(SEL.INVITE_SENT_TEXT):
                return res("sent", "sent directly by LinkedIn (no note dialog)")
            raise DriverError("clicked Connect but no dialog appeared")

        dtext = dialog.inner_text()
        if SEL.EMAIL_REQUIRED_TEXT.search(dtext):
            self._dismiss_dialogs()
            return res("email_required", "LinkedIn requires their email to connect")
        if SEL.WEEKLY_LIMIT_TEXT.search(dtext):
            self._dismiss_dialogs()
            return res("weekly_limit")

        if note:
            add = self._first_visible(dialog.get_by_role("button", name=SEL.ADD_NOTE_BTN))
            if add:
                add.click()
                self._pause(500, 1100)
            ta = self.page.locator(SEL.NOTE_TEXTAREA).first
            try:
                ta.wait_for(state="visible", timeout=6000)
            except PWTimeout:
                if self._text_visible(SEL.NOTE_LIMIT_TEXT):
                    self._dismiss_dialogs()
                    return res("note_limit", "out of personalised invitation notes")
                self._dismiss_dialogs()
                raise DriverError("note textarea not found in connect dialog")
            ta.click()
            ta.fill("")
            ta.press_sequentially(note, delay=0 if self.fast else random.randint(15, 45))
            self._pause(600, 1400)
            dlg = self.page.locator(SEL.DIALOG)
            send = self._first_visible(dlg.get_by_role("button", name=SEL.SEND_INVITE_BTN))
        else:
            send = self._first_visible(dialog.get_by_role("button", name=SEL.SEND_WITHOUT_NOTE_BTN),
                                       dialog.get_by_role("button", name=SEL.SEND_INVITE_BTN))
        if not send:
            self._dismiss_dialogs()
            raise DriverError("Send button not found in connect dialog")
        send.click()
        self._pause(1500, 3000)

        if self._text_visible(SEL.WEEKLY_LIMIT_TEXT):
            self._dismiss_dialogs()
            return res("weekly_limit")
        confirmed = bool(self._first_visible(card.get_by_role("button", name=SEL.PENDING_BTN))) or \
            self._text_visible(SEL.INVITE_SENT_TEXT)
        self._dismiss_dialogs()
        return res("sent", "" if confirmed else "sent, but Pending state not confirmed")

    def send_message(self, key: str, text: str, dry_run: bool) -> ActionResult:
        opened = self._open_profile(key)
        if not opened:
            return ActionResult("profile_unavailable")
        card, name, pkey = opened
        res = lambda status, detail="": ActionResult(status, name, pkey, detail)  # noqa: E731

        # Only message 1st-degree connections: on Premium/Recruiter the Message button also
        # exists for non-connections and would spend InMail credits.
        if not SEL.FIRST_DEGREE.search(card.inner_text()):
            return res("not_connected")
        btn = self._first_visible(card.get_by_role("button", name=SEL.MESSAGE_BTN),
                                  card.get_by_role("link", name=SEL.MESSAGE_BTN))
        if not btn:
            return res("no_message_button")
        btn.click()
        self._pause(1200, 2500)
        box = self.page.locator(SEL.MSG_TEXTBOX).last
        try:
            box.wait_for(state="visible", timeout=15000)
        except PWTimeout:
            raise DriverError("message box did not open")
        box.click()
        for i, line in enumerate(text.split("\n")):
            if i:
                self.page.keyboard.press("Shift+Enter")
            if line:
                self.page.keyboard.type(line, delay=0 if self.fast else random.randint(12, 35))
        self._pause(800, 1600)

        if dry_run:
            self.page.keyboard.press("Control+A")
            self.page.keyboard.press("Delete")
            self._close_overlay()
            return res("dry_run", f"typed {len(text)} chars into the message box; not sent")

        send = self._first_visible(self.page.locator(SEL.MSG_SEND_BTN_CSS),
                                   self.page.get_by_role("button", name=SEL.MSG_SEND_BTN))
        if not send:
            raise DriverError("message Send button not found")
        send.click()
        self._pause(1500, 2800)
        try:
            leftover = box.inner_text().strip()
        except Exception:
            leftover = ""
        if leftover:
            raise DriverError("message box still has text after Send; message may not have gone out")
        self._close_overlay()
        return res("sent")

    def _close_overlay(self):
        btn = self._first_visible(self.page.get_by_role("button", name=SEL.MSG_CLOSE_BTN))
        if btn:
            try:
                btn.click()
                self._pause(300, 700)
            except Exception:
                pass

    def recent_connections(self, scrolls: int = 3) -> set[str]:
        """Profile keys of the most recently added connections."""
        self._goto(self.base + SEL.CONNECTIONS_PATH)
        try:
            self.page.locator(SEL.CONNECTION_LINKS).first.wait_for(timeout=20000)
        except PWTimeout:
            raise DriverError("connections list not found (selector drift?)")
        for _ in range(scrolls):
            self.page.mouse.wheel(0, 2500)
            self._pause(900, 1800)
        hrefs = self.page.eval_on_selector_all(SEL.CONNECTION_LINKS, "els => els.map(e => e.getAttribute('href'))")
        return {k for k in (profile_key(h or "") for h in hrefs) if k}

    def inbox_threads(self, limit: int = 30) -> list[Thread]:
        """Read the conversation list only. Threads are not opened, so unread stays unread."""
        self._goto(self.base + SEL.MESSAGING_PATH)
        try:
            self.page.locator(SEL.CONVO_ITEM).first.wait_for(timeout=20000)
        except PWTimeout:
            raise DriverError("messaging conversation list not found (selector drift?)")
        rows = self.page.eval_on_selector_all(SEL.CONVO_ITEM, """(els, s) => els.slice(0, s.limit).map(li => {
            const q = sel => li.querySelector(sel);
            const n = q(s.name), sn = q(s.snippet), a = q(s.link);
            return {
              name: (n ? n.innerText : (li.innerText.split('\\n')[0] || '')).trim(),
              snippet: (sn ? sn.innerText : '').trim(),
              href: a ? a.getAttribute('href') : '',
              unread: !!q(s.unread),
            };
        })""", {"limit": limit, "name": SEL.CONVO_NAME, "snippet": SEL.CONVO_SNIPPET,
                "link": SEL.CONVO_LINK, "unread": SEL.CONVO_UNREAD})
        out = []
        for r in rows:
            snippet = r["snippet"]
            from_me = bool(SEL.FROM_ME_PREFIX.match(snippet))
            out.append(Thread(
                name=r["name"],
                snippet=SEL.FROM_ME_PREFIX.sub("", snippet).strip(),
                thread_url=urljoin("https://www.linkedin.com", r["href"]) if r["href"] else "",
                unread=r["unread"],
                from_me=from_me,
            ))
        return out
