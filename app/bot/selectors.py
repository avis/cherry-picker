"""Every LinkedIn-specific selector and text pattern lives here.

LinkedIn changes its markup regularly. When something breaks, run
    python -m app.bot.selfcheck https://www.linkedin.com/in/<someone>/
which reports what each selector finds, then adjust this file only.
Selectors prefer accessible roles/labels, page titles and URLs over CSS classes, because
those change less. Since the Nov 2026 "SDUI" redesign most classes are hashed (ekf...)
and must never be used here.

Last verified against live LinkedIn: 2026-11-27 (profile, More menu, Connections, inbox overlay).
Not yet verified live: connect dialog, Pending state, normal-message window (see docs in driver).
"""
import re

# ---- session / safety -------------------------------------------------------
LOGIN_URL_PARTS = ("/login", "/uas/login", "/authwall", "/signup", "/start/join")
CHECKPOINT_URL_PARTS = ("/checkpoint/",)
# Logged-in signal: the top nav's Messaging/Notifications links. Since Nov 2026 the nav has only
# hashed classes (no #global-nav), so match the links; logged-out pages have neither.
GLOBAL_NAV = ("#global-nav, header.global-nav, nav.global-nav__nav, [data-test-global-nav], "
              'nav a[href*="/messaging/"][aria-label^="Messaging"], '
              'nav a[href*="/notifications/"][aria-label^="Notifications"]')
RESTRICTED_TEXT = re.compile(
    r"account (has been|is) (temporarily )?restricted|we.ve restricted your account|"
    r"your account is restricted", re.I)
SECURITY_CHECK_TEXT = re.compile(r"let.s do a quick security check|security verification", re.I)
PROFILE_UNAVAILABLE_TEXT = re.compile(
    r"this page doesn.t exist|profile (is )?(not|un)available|page not found", re.I)

# ---- profile page -----------------------------------------------------------
# The page title is "(3) Full Name | LinkedIn" (the "(3) " notification count is optional).
TITLE_NAME = re.compile(r"^\s*(?:\(\d+\+?\)\s*)?(?P<name>.+?)\s*\|\s*LinkedIn\s*$")
# The person's name is a heading in <main>: <h2> since Nov 2026, <h1> before. The top card is the
# name heading's nearest <section> ancestor (true in both layouts).
PROFILE_HEADINGS = "main h1, main h2"
CARD_FROM_HEADING = "xpath=ancestor::section[1]"
LEGACY_TOP_CARD = "main section:has(h1)"
FIRST_DEGREE = re.compile(r"(·\s*1st\b|\b1st degree connection\b)", re.I)
DEGREE = re.compile(r"·\s*(1st|2nd|3rd\+?)\b", re.I)
# Connect is an <a> (Nov 2026) or <button>, labelled with the person's name (group 1; regexes passed
# to Playwright run in JS, so no Python-only syntax like (?P<...>)). The name is checked
# against the profile's name before clicking, so a sidebar suggestion can never be invited.
CONNECT_BTN = re.compile(r"^Invite (.+) to connect$", re.I)        # aria-label
PENDING_BTN = re.compile(r"^Pending\b", re.I)
MESSAGE_BTN = re.compile(r"^Message\b", re.I)
MORE_BTN = re.compile(r"^More( actions)?$", re.I)
# The More menu renders in a floating portal at <body> level, outside the card.
OPEN_MENU = ".artdeco-dropdown__content--is-open, [role='menu']"

# ---- connect dialog -----------------------------------------------------------------
# Verified live 2026-11-28: a native <dialog> "Add a note to your invitation?" with "Add a note" (an <a>,
# not a button) and "Send without a note" (button), + Dismiss. After "Add a note": "Add a note to your
# invitation", a tiptap/ProseMirror rich-text editor (div[role=textbox][contenteditable]) with a "0/300"
# counter, and Cancel / Send buttons. The page also holds HIDDEN dialogs (messaging), so always take the VISIBLE dialog whose
# text is about an invitation, and scope every textarea/button lookup to it (the messaging overlay
# has its own "Send" button).
DIALOG = "[role='dialog'], [role='alertdialog'], [aria-modal='true'], dialog[open], .artdeco-modal"
CONNECT_DIALOG_TEXT = re.compile(
    r"invitation|add a note|send without a note|to connect|weekly (invitation )?limit|personali[sz]ed", re.I)
ADD_NOTE_BTN = re.compile(r"^Add a (free )?note$", re.I)
SEND_INVITE_BTN = re.compile(r"^Send( invitation| now)?$", re.I)
SEND_WITHOUT_NOTE_BTN = re.compile(r"^Send without a note$", re.I)
DISMISS_BTN = re.compile(r"^(Dismiss|Close|Cancel)$", re.I)
NOTE_FIELD = ("textarea, [role='textbox'][contenteditable='true'], .ProseMirror[contenteditable='true'], "
              "[contenteditable='true']")
EMAIL_REQUIRED_TEXT = re.compile(r"enter their email|verify this member knows you", re.I)
WEEKLY_LIMIT_TEXT = re.compile(r"weekly invitation limit|reached the weekly limit", re.I)
NOTE_LIMIT_TEXT = re.compile(r"personali[sz]ed invitations? (left|remaining)|out of personali[sz]ed", re.I)
INVITE_SENT_TEXT = re.compile(r"invitation sent", re.I)

# ---- messaging: conversation window (classic overlay "bubble") ---------------------
# Since Nov 2026 the classic messaging overlay lives in an OPEN shadow root (div#interop-outlet);
# Playwright CSS selectors pierce open shadow roots, so these still work.
MSG_WINDOW = ".msg-overlay-conversation-bubble, .msg-convo-wrapper"
MSG_TEXTBOX = ("div.msg-form__contenteditable[contenteditable='true'], "
               "[role='textbox'][contenteditable='true']")
# A Subject field means an InMail / Recruiter compose: never type into it.
MSG_SUBJECT = ("input[name='subject'], input[placeholder*='Subject' i], "
               "input[aria-label*='Subject' i], [data-test-subject-input]")
MSG_SEND_BTN_CSS = "button.msg-form__send-button, button.msg-form__send-btn"
MSG_SEND_BTN = re.compile(r"^Send$", re.I)
MSG_CLOSE_BTN = re.compile(r"^Close your (conversation|draft)", re.I)

# ---- my network: connections (most recently added first) --------------------------
CONNECTIONS_PATH = "/mynetwork/invite-connect/connections/"
CONNECTION_CARD_LINKS = "[componentkey^='ConnectionCard'] a[href*='/in/']"   # Nov 2026
CONNECTION_LINKS = "main a[href*='/in/']"                                    # fallback

# ---- messaging inbox: the overlay list on /feed/ ----------------------------------
# Read the overlay list instead of /messaging/, which opens (and marks read) the newest thread.
# Expanding the list opens no conversation, so unread stays unread.
INBOX_PAGE = "/feed/"
OVERLAY_ROOT = "#msg-overlay, aside.msg-overlay-container"
OVERLAY_HEADER = "#msg-overlay-list-bubble-header__button, .msg-overlay-bubble-header__button"
OVERLAY_TAB_FOCUSED = re.compile(r"^Focused\b", re.I)
OVERLAY_TAB_OTHER = re.compile(r"^Other\b", re.I)
# The Nov 2026 row is a <div> carrying both classes; legacy rows were <li>. Don't list the inner
# a.msg-conversation-listitem__link of legacy rows or each row would be read twice.
CONVO_ITEM = ".msg-overlay-list-bubble__convo-item--v2, li.msg-conversation-listitem"
CONVO_NAME = (".msg-conversation-listitem__participant-names, "
              ".msg-conversation-card__participant-names")
CONVO_SNIPPET = (".msg-overlay-list-bubble__message-snippet--v2, .msg-overlay-list-bubble__message-snippet, "
                 ".msg-conversation-card__message-snippet, .msg-conversation-card__message-snippet-body")
CONVO_LINK = "a[href*='/messaging/thread/']"
# Not yet seen live (no unread thread at verification time): any "--unread" modifier or badge.
CONVO_UNREAD = (".msg-conversation-card__convo-item-container--unread, [class*='--unread'], "
                ".notification-badge--show, .msg-conversation-card__unread-count")
FROM_ME_PREFIX = re.compile(r"^\s*You:\s*", re.I)

# ---- free Open Profile messages (NOT yet verified live; fail closed) -------------------------
# Clicking Message on a non-connection opens an InMail-style compose. It is sent ONLY when the
# compose explicitly says the message is free (Open Profile) and nothing mentions a credit cost.
COMPOSE_ROOT = ".msg-overlay-conversation-bubble, .msg-convo-wrapper, [role='dialog']"
OPEN_PROFILE_FREE_TEXT = re.compile(
    r"\bOpen Profile\b|\bfree message\b|(won.t|doesn.t|will not|does not) (use|cost) (an |any )?InMail credits?", re.I)
INMAIL_COST_TEXT = re.compile(
    r"\b(uses?|costs?|spend[s]?) (1|one|an) InMail credits?\b|InMail credits? (left|remaining|available)\b"
    r"|\d+ InMail credits?\b|\bbuy (more )?InMail\b", re.I)
MSG_SUBJECT_INPUT = "input[name='subject'], input[placeholder*='Subject' i], input[aria-label*='Subject' i]"
