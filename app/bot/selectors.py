"""Every LinkedIn-specific selector and text pattern lives here.

LinkedIn changes its markup regularly. When something breaks, run
    python -m app.bot.selfcheck https://www.linkedin.com/in/<someone>/
which reports what each selector finds, then adjust this file only.
Selectors prefer accessible roles/labels over CSS classes because those change less.
"""
import re

# ---- session / safety -------------------------------------------------------
LOGIN_URL_PARTS = ("/login", "/uas/login", "/authwall", "/signup", "/start/join")
CHECKPOINT_URL_PARTS = ("/checkpoint/",)
GLOBAL_NAV = "#global-nav, header.global-nav, nav.global-nav__nav, [data-test-global-nav]"
RESTRICTED_TEXT = re.compile(
    r"account (has been|is) (temporarily )?restricted|we.ve restricted your account|"
    r"your account is restricted", re.I)
SECURITY_CHECK_TEXT = re.compile(r"let.s do a quick security check|security verification", re.I)
PROFILE_UNAVAILABLE_TEXT = re.compile(
    r"this page doesn.t exist|profile (is )?(not|un)available|page not found", re.I)

# ---- profile page -----------------------------------------------------------
# the top card is the first <section> in <main> that contains the person's <h1>
TOP_CARD = "main section:has(h1)"
PROFILE_NAME = "h1"
FIRST_DEGREE = re.compile(r"(·\s*1st\b|\b1st degree connection\b)", re.I)
CONNECT_BTN = re.compile(r"^Invite .+ to connect$", re.I)        # aria-label
PENDING_BTN = re.compile(r"^Pending\b", re.I)
MESSAGE_BTN = re.compile(r"^Message\b", re.I)
MORE_BTN = re.compile(r"^More( actions)?$", re.I)
OPEN_MENU = ".artdeco-dropdown__content--is-open, [role='menu']"

# ---- connect dialog ---------------------------------------------------------
DIALOG = "[role='dialog']"
ADD_NOTE_BTN = re.compile(r"^Add a (free )?note$", re.I)
SEND_INVITE_BTN = re.compile(r"^Send( invitation| now)?$", re.I)
SEND_WITHOUT_NOTE_BTN = re.compile(r"^Send without a note$", re.I)
DISMISS_BTN = re.compile(r"^(Dismiss|Close|Cancel)$", re.I)
NOTE_TEXTAREA = "[role='dialog'] textarea, textarea[name='message'], textarea#custom-message"
EMAIL_REQUIRED_TEXT = re.compile(r"enter their email|verify this member knows you", re.I)
WEEKLY_LIMIT_TEXT = re.compile(r"weekly invitation limit|reached the weekly limit", re.I)
NOTE_LIMIT_TEXT = re.compile(r"personali[sz]ed invitations? (left|remaining)|out of personali[sz]ed", re.I)
INVITE_SENT_TEXT = re.compile(r"invitation sent", re.I)

# ---- messaging --------------------------------------------------------------
MSG_TEXTBOX = ("div.msg-form__contenteditable[contenteditable='true'], "
               "[role='textbox'][contenteditable='true']")
MSG_SEND_BTN_CSS = "button.msg-form__send-button, button.msg-form__send-btn"
MSG_SEND_BTN = re.compile(r"^Send$", re.I)
MSG_CLOSE_BTN = re.compile(r"^Close your (conversation|draft)", re.I)

# ---- my network: connections (sorted "Recently added") ------------------------
CONNECTIONS_PATH = "/mynetwork/invite-connect/connections/"
CONNECTION_LINKS = "main a[href*='/in/']"

# ---- messaging inbox --------------------------------------------------------
MESSAGING_PATH = "/messaging/"
CONVO_ITEM = "li.msg-conversation-listitem, li.msg-conversations-container__convo-item"
CONVO_NAME = (".msg-conversation-listitem__participant-names, "
              ".msg-conversation-card__participant-names")
CONVO_SNIPPET = ".msg-conversation-card__message-snippet, .msg-conversation-card__message-snippet-body"
CONVO_LINK = "a[href*='/messaging/thread/']"
CONVO_UNREAD = ".msg-conversation-card__convo-item-container--unread, .notification-badge--show"
FROM_ME_PREFIX = re.compile(r"^\s*You:\s*", re.I)
