"""Read-only check of every selector against the live site. Sends nothing.

The browser profile can only be open once, so stop the worker first:

  docker compose stop worker
  docker compose run --rm -e HEADLESS=true worker python -m app.bot.selfcheck https://www.linkedin.com/in/<someone>/
  docker compose start worker
"""
import sys

from ..config import Config
from ..importer import profile_key
from . import selectors as SEL
from .driver import LinkedInDriver


def main(argv):
    target = profile_key(argv[1]) if len(argv) > 1 else None
    d = LinkedInDriver(Config.LINKEDIN_BASE_URL, Config.BROWSER_PROFILE_DIR,
                       headless=Config.HEADLESS, executable_path=Config.CHROME_EXECUTABLE).start()
    ok = True

    def report(label, value, good=True):
        nonlocal ok
        ok &= bool(good)
        print(f"[{'OK ' if good else 'BAD'}] {label}: {value}")

    try:
        d.ensure_session()
        report("logged in", True)
        if target:
            opened = d._open_profile(target)
            report("profile top card", bool(opened), bool(opened))
            if opened:
                card, name, key = opened
                text = card.inner_text()
                report("name", name)
                report("canonical key", key)
                report("1st degree", bool(SEL.FIRST_DEGREE.search(text)))
                for label, rx in (("Connect button", SEL.CONNECT_BTN), ("Pending button", SEL.PENDING_BTN),
                                  ("Message button", SEL.MESSAGE_BTN), ("More button", SEL.MORE_BTN)):
                    report(label, bool(d._first_visible(card.get_by_role("button", name=rx),
                                                         card.get_by_role("link", name=rx))))
        keys = d.recent_connections(scrolls=1)
        report("recent connections found", len(keys), len(keys) > 0)
        threads = d.inbox_threads(8)
        report("inbox threads found", len(threads), len(threads) > 0)
        for t in threads[:5]:
            print(f"      - {t.name!r:32} from_me={t.from_me!s:5} unread={t.unread!s:5} {t.snippet[:50]!r}")
    finally:
        d.close()
    print("\nAll checks passed." if ok else "\nSome checks failed; adjust app/bot/selectors.py.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
