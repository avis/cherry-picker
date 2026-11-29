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
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from ..importer import name_key, profile_key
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

    @property
    def playwright(self):
        """Shared with the Juicebox reader (one sync Playwright per thread)."""
        return self._pw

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
        """The visible connect/invitation dialog (hidden dialogs elsewhere on the page are ignored)."""
        loc = self.page.locator(SEL.DIALOG).filter(has_text=SEL.CONNECT_DIALOG_TEXT)
        for _ in range(max(1, timeout_ms // 250)):
            d = self._first_visible(loc)
            if d:
                return d
            self.page.wait_for_timeout(250)
        return None

    def _note_dialog(self, timeout_ms=6000):
        """The visible dialog holding the invitation-note textarea (hidden dialogs ignored)."""
        loc = self.page.locator(SEL.DIALOG).filter(has=self.page.locator(SEL.NOTE_FIELD))
        for _ in range(max(1, timeout_ms // 250)):
            d = self._first_visible(loc)
            if d:
                return d
            self.page.wait_for_timeout(250)
        return None

    def _dismiss_dialogs(self):
        for _ in range(3):
            d = self._first_visible(self.page.locator(SEL.DIALOG))
            if not d:
                return
            btn = self._first_visible(d.get_by_role("button", name=SEL.DISMISS_BTN))
            if not btn:
                btn = self._first_visible(d.get_by_role("button", name=re.compile(r"^Cancel$", re.I)))
            if btn:
                btn.click()
            else:
                self.page.keyboard.press("Escape")
            self._pause(400, 900)

    def profile_url(self, key: str) -> str:
        return f"{self.base}/in/{key}/"

    def _open_profile(self, key: str):
        """Returns (card, name, canonical key), None if the profile doesn't exist; raises on drift."""
        self._goto(self.profile_url(key))
        try:
            self.page.locator(SEL.PROFILE_HEADINGS).first.wait_for(state="visible", timeout=20000)
        except PWTimeout:
            if self._text_visible(SEL.PROFILE_UNAVAILABLE_TEXT):
                return None
            raise DriverError("profile page has no name heading (selector drift?)")
        found = self._find_top_card()
        if not found:
            if self._text_visible(SEL.PROFILE_UNAVAILABLE_TEXT):
                return None
            raise DriverError("profile top card not found (selector drift?)")
        card, name = found
        return card, name, (profile_key(self.page.url) or key)

    def _title_name(self) -> str:
        m = SEL.TITLE_NAME.match(self.page.title() or "")
        return m.group("name").strip() if m else ""

    def _find_top_card(self):
        """The card is the nearest <section> around the heading that carries the person's name
        (taken from the page title), so sidebar cards and other sections can't be mistaken for it."""
        want = self._title_name()
        if want:
            heads = self.page.locator(SEL.PROFILE_HEADINGS)
            for i in range(min(heads.count(), 20)):
                h = heads.nth(i)
                try:
                    if not h.is_visible():
                        continue
                    text = " ".join(h.inner_text().split())
                except Exception:
                    continue
                if name_key(text) == name_key(want) or text.startswith(want):
                    card = h.locator(SEL.CARD_FROM_HEADING)
                    if card.count() and card.first.is_visible():
                        return card.first, text
        legacy = self.page.locator(SEL.LEGACY_TOP_CARD).first
        try:
            if legacy.count() and legacy.is_visible():
                return legacy, " ".join(legacy.locator("h1").first.inner_text().split())
        except Exception:
            pass
        return None

    def _named_control(self, scopes, label_rx, roles, name: str):
        """First visible control (in any scope/role) whose aria-label matches label_rx.
        Returns (element, ok) where ok=False means a matching control names someone else."""
        wrong = None
        for scope in scopes:
            for role in roles:
                loc = scope.get_by_role(role, name=label_rx)
                for i in range(min(loc.count(), 6)):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible():
                            continue
                        label = (el.get_attribute("aria-label") or el.inner_text() or "").strip()
                    except Exception:
                        continue
                    m = label_rx.match(label)
                    if m and name_key(m.group(1)) == name_key(name):
                        return el, True
                    wrong = wrong or label
        return (wrong, False) if wrong else (None, True)

    def _pending(self, card):
        return self._first_visible(card.get_by_role("button", name=SEL.PENDING_BTN),
                                   card.get_by_role("link", name=SEL.PENDING_BTN))

    def degree(self, card) -> str:
        m = SEL.DEGREE.search(card.inner_text())
        return m.group(1).lower() if m else ""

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

    def _try_open_profile_message(self, card, name: str, subject: str, text: str):
        """Free Open Profile message to a NON-connection. Returns True when sent, False when not free /
        not recognised (the compose is closed and nothing was typed). Never spends an InMail credit:
        it only types after the compose explicitly says the message is free."""
        btn = self._first_visible(card.get_by_role("link", name=SEL.MESSAGE_BTN),
                                  card.get_by_role("button", name=SEL.MESSAGE_BTN))
        if not btn:
            return False
        btn.click()
        self._pause(1500, 2500)
        roots = self.page.locator(SEL.COMPOSE_ROOT).filter(has=self.page.locator(SEL.MSG_TEXTBOX))
        root = None
        for _ in range(12 if not self.fast else 4):
            root = self._first_visible(roots)
            if root:
                break
            self.page.wait_for_timeout(500)
        if not root:
            self.page.keyboard.press("Escape")
            return False
        try:
            ctext = root.inner_text()
        except Exception:
            ctext = ""
        free = bool(SEL.OPEN_PROFILE_FREE_TEXT.search(ctext)) and not SEL.INMAIL_COST_TEXT.search(ctext)
        if not free or name_key(name).split()[0] not in name_key(ctext):
            self._close_overlay(root)
            self.page.keyboard.press("Escape")
            return False
        subj = self._first_visible(root.locator(SEL.MSG_SUBJECT_INPUT))
        if subj:
            subj.fill(subject[:200])
        box = root.locator(SEL.MSG_TEXTBOX).last
        box.click()
        for i, line in enumerate(text.split("\n")):
            if i:
                self.page.keyboard.press("Shift+Enter")
            if line:
                self.page.keyboard.type(line, delay=0 if self.fast else random.randint(12, 35))
        self._pause(800, 1600)
        send = self._first_visible(root.locator(SEL.MSG_SEND_BTN_CSS), root.get_by_role("button", name=SEL.MSG_SEND_BTN))
        if not send:
            raise DriverError("free Open Profile compose has no Send button; message typed but not sent")
        send.click()
        self._pause(1500, 2800)
        try:
            leftover = box.inner_text().strip()
        except Exception:
            leftover = ""
        if leftover:
            raise DriverError("Open Profile message box still has text after Send; it may not have gone out")
        self._close_overlay(root)
        return True

    def send_invite(self, key: str, note: str, dry_run: bool, open_profile: Optional[tuple] = None,
                    rehearse: bool = False) -> ActionResult:
        """open_profile: (subject, text) to send a FREE Open Profile message instead of an invite when
        the profile offers one (never an InMail credit); None = always invite.
        rehearse: do every step for real (Connect, Add a note, type + verify the note) but press Cancel
        instead of Send. Used by selfcheck to prove the path on live LinkedIn without inviting anyone."""
        opened = self._open_profile(key)
        if not opened:
            return ActionResult("profile_unavailable", detail="profile not found / not visible")
        card, name, pkey = opened
        res = lambda status, detail="": ActionResult(status, name, pkey, detail)  # noqa: E731

        if SEL.FIRST_DEGREE.search(card.inner_text()):
            return res("already_connected")
        if self._pending(card):
            return res("pending", "invite already pending")
        if open_profile and not dry_run and not rehearse and self._try_open_profile_message(card, name, *open_profile):
            return res("open_profile_sent", "free Open Profile message sent instead of an invite")

        # Connect is a link (Nov 2026) or a button on the card, or a menu item under More. Only a
        # control whose label names THIS person is ever clicked.
        roles = ("link", "button", "menuitem")
        btn, ok = self._named_control([card], SEL.CONNECT_BTN, roles, name)
        if btn is None:
            more = self._first_visible(card.get_by_role("button", name=SEL.MORE_BTN))
            if more:
                more.click()
                self._pause(600, 1200)
                menu = self.page.locator(SEL.OPEN_MENU)
                # Since Nov 2026 a pending invite shows under More ("Pending, click to withdraw…"), not on the card
                if self._first_visible(menu.get_by_role("menuitem", name=SEL.PENDING_BTN),
                                       menu.get_by_role("link", name=SEL.PENDING_BTN)):
                    self.page.keyboard.press("Escape")
                    return res("pending", "invite already pending (shown under More)")
                btn, ok = self._named_control([card, menu], SEL.CONNECT_BTN, roles, name)
        if not ok:
            self.page.keyboard.press("Escape")
            raise DriverError(f"Connect control is labelled {btn!r}, not for {name!r}; refusing to click")
        if btn is None:
            self.page.keyboard.press("Escape")
            return res("no_connect_button", "no Connect option (Follow-only or restricted profile)")

        if dry_run:
            self.page.keyboard.press("Escape")
            return res("dry_run", f"found Connect for {name}; note {len(note)} chars; not clicked")

        btn.click()
        self._pause(900, 1800)
        dialog = self._wait_dialog()
        if dialog is None:
            if self._pending(card) or \
                    self._text_visible(SEL.INVITE_SENT_TEXT):
                return res("sent", "sent directly by LinkedIn (no note dialog)")
            self.page.keyboard.press("Escape")  # never leave an unrecognised modal open
            raise DriverError("clicked Connect but no invitation dialog appeared")

        dtext = dialog.inner_text()
        if SEL.EMAIL_REQUIRED_TEXT.search(dtext):
            self._dismiss_dialogs()
            return res("email_required", "LinkedIn requires their email to connect")
        if SEL.WEEKLY_LIMIT_TEXT.search(dtext):
            self._dismiss_dialogs()
            return res("weekly_limit")

        if note:
            # "Add a note" is a link since Nov 2026 (it was a button before)
            add = self._first_visible(dialog.get_by_role("button", name=SEL.ADD_NOTE_BTN),
                                      dialog.get_by_role("link", name=SEL.ADD_NOTE_BTN))
            if add:
                add.click()
                self._pause(500, 1100)
            # The note step re-renders the dialog: find the visible dialog that now holds a note field
            # (a rich-text editor since Nov 2026, a textarea before) and keep every lookup inside it.
            note_dialog = self._note_dialog()
            ta = self._first_visible(note_dialog.locator(SEL.NOTE_FIELD)) if note_dialog else None
            if ta is None:
                if self._text_visible(SEL.NOTE_LIMIT_TEXT):
                    self._dismiss_dialogs()
                    return res("note_limit", "out of personalised invitation notes")
                self._dismiss_dialogs()
                raise DriverError("note textarea not found in connect dialog")
            ta.click()
            ta.fill("")
            ta.press_sequentially(note, delay=0 if self.fast else random.randint(15, 45))
            self._pause(600, 1400)
            is_textarea = ta.evaluate("e => e.tagName === 'TEXTAREA'")
            typed = " ".join(((ta.input_value() if is_textarea else ta.inner_text()) or "").split())
            if typed != " ".join(note.split()):  # the invitation must carry exactly the campaign's note
                self._dismiss_dialogs()
                raise DriverError(f"the note box holds {len(typed)} of {len(note)} characters; invite not sent")
            send = self._first_visible(note_dialog.get_by_role("button", name=SEL.SEND_INVITE_BTN))
        else:
            send = self._first_visible(dialog.get_by_role("button", name=SEL.SEND_WITHOUT_NOTE_BTN),
                                       dialog.get_by_role("button", name=SEL.SEND_INVITE_BTN))
        if not send:
            self._dismiss_dialogs()
            raise DriverError("Send button not found in connect dialog")
        if rehearse:
            self._dismiss_dialogs()
            what = f"note typed and verified ({len(note)} chars)" if note else "'Send without a note' found"
            return res("rehearsed", f"{what}; Send NOT clicked")
        send.click()
        self._pause(1500, 3000)

        if self._text_visible(SEL.WEEKLY_LIMIT_TEXT):
            self._dismiss_dialogs()
            return res("weekly_limit")
        confirmed = bool(self._pending(card)) or \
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
        # exists for non-connections and would spend InMail credits. Two independent signals:
        # the "· 1st" badge, and no Connect/Pending control on the card.
        if not SEL.FIRST_DEGREE.search(card.inner_text()):
            return res("not_connected")
        if self._first_visible(*(card.get_by_role(r, name=rx) for r in ("link", "button")
                                 for rx in (SEL.CONNECT_BTN, SEL.PENDING_BTN))):
            return res("not_connected", "card says 1st but still offers Connect/Pending")
        btn = self._first_visible(card.get_by_role("button", name=SEL.MESSAGE_BTN),
                                  card.get_by_role("link", name=SEL.MESSAGE_BTN))
        if not btn:
            return res("no_message_button")
        btn.click()
        self._pause(1200, 2500)
        window = self._message_window(name)
        box = window.locator(SEL.MSG_TEXTBOX).last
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
            self._close_overlay(window)
            return res("dry_run", f"typed {len(text)} chars into the message box; not sent")

        # Send only inside the verified conversation window
        send = self._first_visible(window.locator(SEL.MSG_SEND_BTN_CSS),
                                   window.get_by_role("button", name=SEL.MSG_SEND_BTN))
        if not send:
            raise DriverError("message Send button not found in the conversation window")
        send.click()
        self._pause(1500, 2800)
        try:
            leftover = box.inner_text().strip()
        except Exception:
            leftover = ""
        if leftover:
            raise DriverError("message box still has text after Send; message may not have gone out")
        first_line = next((ln for ln in text.split("\n") if ln.strip()), "")[:40]
        try:
            seen = name_key(first_line) in name_key(window.inner_text())
        except Exception:
            seen = False
        self._close_overlay(window)
        return res("sent", "" if seen else "sent; not yet visible in the conversation")

    def _message_window(self, name: str):
        """The normal conversation window for `name`, or raise. This is a positive identification:
        a classic message window that names this person and has a message box and NO Subject field.
        Anything else (InMail / Recruiter compose, a different person, a changed UI) stops here,
        before a single character is typed."""
        if "/talent/" in (self.page.url or ""):
            raise DriverError("Message opened Recruiter (InMail), not a normal message; nothing typed")
        want = name_key(name)
        windows = self.page.locator(SEL.MSG_WINDOW).filter(has=self.page.locator(SEL.MSG_TEXTBOX))
        deadline = 3 if self.fast else 15
        for _ in range(deadline * 2):
            if self._first_visible(self.page.locator(SEL.MSG_SUBJECT)):
                self._close_overlay()
                raise DriverError("compose window has a Subject field (InMail); nothing typed")
            for i in range(min(windows.count(), 6)):
                w = windows.nth(i)
                try:
                    if w.is_visible() and want and want in name_key(w.inner_text()):
                        return w
                except Exception:
                    pass
            self.page.wait_for_timeout(500)
        self._close_overlay()
        raise DriverError(f"normal message window for {name!r} did not open; nothing typed")

    def _close_overlay(self, window=None):
        scope = window if window is not None else self.page
        btn = self._first_visible(scope.get_by_role("button", name=SEL.MSG_CLOSE_BTN))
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
            self.page.locator(f"{SEL.CONNECTION_CARD_LINKS}, {SEL.CONNECTION_LINKS}").first.wait_for(timeout=20000)
        except PWTimeout:
            raise DriverError("connections list not found (selector drift?)")
        for _ in range(scrolls):
            self.page.mouse.wheel(0, 2500)
            self._pause(900, 1800)
        # Prefer the connection cards; fall back to every profile link in <main>
        sel = SEL.CONNECTION_CARD_LINKS if self.page.locator(SEL.CONNECTION_CARD_LINKS).count() else SEL.CONNECTION_LINKS
        hrefs = self.page.eval_on_selector_all(sel, "els => els.map(e => e.getAttribute('href'))")
        return {k for k in (profile_key(h or "") for h in hrefs) if k}

    def inbox_threads(self, limit: int = 30) -> list[Thread]:
        """Read the messaging overlay's conversation list (Focused, then Other). No conversation is
        opened, so unread stays unread. /messaging/ is avoided: it opens the newest thread."""
        self._goto(self.base + SEL.INBOX_PAGE)
        self._expand_inbox_overlay()
        threads = self._read_overlay_rows(limit)
        other = self._overlay_tab(SEL.OVERLAY_TAB_OTHER)
        if other:
            try:
                other.click()
                self._pause(1200, 2200)
                seen = {(t.name, t.snippet) for t in threads}
                threads += [t for t in self._read_overlay_rows(limit) if (t.name, t.snippet) not in seen]
            finally:
                focused = self._overlay_tab(SEL.OVERLAY_TAB_FOCUSED)
                if focused:
                    focused.click()
                    self._pause(400, 900)
        return threads

    def _expand_inbox_overlay(self):
        header = self.page.locator(SEL.OVERLAY_HEADER).first
        try:
            header.wait_for(state="visible", timeout=20000)
        except PWTimeout:
            raise DriverError("messaging overlay not found (selector drift?)")
        rows = self.page.locator(SEL.CONVO_ITEM).first
        try:  # LinkedIn remembers the expanded state; don't collapse an open list
            rows.wait_for(state="visible", timeout=800 if self.fast else 5000)
            return
        except PWTimeout:
            pass
        header.click()
        try:
            rows.wait_for(state="visible", timeout=15000)
        except PWTimeout:
            raise DriverError("messaging overlay conversation list not found (selector drift?)")

    def _overlay_tab(self, rx):
        root = self.page.locator(SEL.OVERLAY_ROOT)
        return self._first_visible(root.get_by_role("tab", name=rx), root.get_by_role("button", name=rx))

    def _read_overlay_rows(self, limit: int) -> list[Thread]:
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
            snippet = " ".join(r["snippet"].split())
            from_me = bool(SEL.FROM_ME_PREFIX.match(snippet))
            out.append(Thread(
                name=" ".join(r["name"].split()),
                snippet=SEL.FROM_ME_PREFIX.sub("", snippet).strip(),
                thread_url=urljoin("https://www.linkedin.com", r["href"]) if r["href"] else "",
                unread=r["unread"],
                from_me=from_me,
            ))
        return out

    # ------------------------------------------------------------------ drift canary
    def health_check(self) -> list[str]:
        """Read-only check of every page type the bot relies on (no lead is visited, nothing is
        clicked except expanding the messaging list). Returns problems; empty means healthy."""
        def own_profile():
            if not self._open_profile("me"):
                raise DriverError("own profile (/in/me/) not found")

        def connections():
            if not self.recent_connections(scrolls=0):
                raise DriverError("no connections listed")

        problems = []
        for label, fn in (("logged-in navigation", self.ensure_session), ("profile top card", own_profile),
                          ("connections list", connections), ("inbox list", lambda: self.inbox_threads(5))):
            try:
                fn()
            except NeedsAttention:
                raise
            except Exception as e:
                problems.append(f"{label}: {e}")
        return problems
