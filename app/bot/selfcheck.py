"""Read-only check of every selector against the live site. Sends nothing, clicks nothing
(except expanding the messaging list, which opens no conversation).

The browser profile can only be open once, so stop the worker first:

  docker compose stop worker
  docker compose run --rm worker bash -c 'Xvfb :99 -screen 0 1400x940x24 -nolisten tcp & sleep 1; \
      DISPLAY=:99 python -m app.bot.selfcheck https://www.linkedin.com/in/<someone>/'
  docker compose start worker

Give a profile you are NOT connected to (checks Connect), and optionally a 1st-degree one
(checks the 1st badge and Message). The same checks minus the profile run inside the worker
every 12 hours and pause it (kind "drift") when LinkedIn changes.
"""
import sys

from ..config import Config
from ..importer import name_key, profile_key
from . import selectors as SEL
from .driver import LinkedInDriver


def main(argv):
    # --rehearse-invite "<note>": on the FIRST target, do Connect + Add a note + type/verify the note,
    # then Cancel (never Send). Use only on the test profile.
    rehearse_note = None
    if "--rehearse-invite" in argv:
        i = argv.index("--rehearse-invite")
        rehearse_note = argv[i + 1] if i + 1 < len(argv) else ""
        argv = argv[:i] + argv[i + 2:]
    targets = [profile_key(a) for a in argv[1:] if profile_key(a)]
    d = LinkedInDriver(Config.LINKEDIN_BASE_URL, Config.BROWSER_PROFILE_DIR,
                       headless=Config.HEADLESS, executable_path=Config.CHROME_EXECUTABLE).start()
    ok = True

    def report(label, value, good=True):
        nonlocal ok
        ok &= bool(good)
        print(f"[{'OK ' if good else 'BAD'}] {label}: {value}")

    try:
        problems = d.health_check()
        for area in ("logged-in navigation", "profile top card", "connections list", "inbox list"):
            bad = [p for p in problems if p.startswith(area)]
            report(area, bad[0] if bad else "found", not bad)

        for key in targets:
            print(f"\n--- {key}")
            opened = d._open_profile(key)
            report("profile top card", bool(opened), bool(opened))
            if not opened:
                continue
            card, name, canon = opened
            report("name (from page title + heading)", name, bool(name))
            report("canonical key", canon)
            degree = d.degree(card)
            report("degree badge", degree or "(none found)", bool(degree))
            first = degree == "1st"
            connect, named_ok = d._named_control([card], SEL.CONNECT_BTN, ("link", "button", "menuitem"), name)
            if not named_ok:
                report("Connect control", f"labelled {connect!r}, which is NOT {name!r}", False)
            pending = bool(d._pending(card))
            message = bool(d._first_visible(card.get_by_role("button", name=SEL.MESSAGE_BTN),
                                            card.get_by_role("link", name=SEL.MESSAGE_BTN)))
            more = bool(d._first_visible(card.get_by_role("button", name=SEL.MORE_BTN)))
            if first:
                report("1st degree: Message on card", message, message)
                report("1st degree: no Connect/Pending on card", not (connect or pending), not (connect or pending))
            else:
                where = "on card" if connect is not None and named_ok else ("under More" if more else "none")
                report("not connected: Connect / Pending / More", f"connect={where} pending={pending} more={more}",
                       (connect is not None and named_ok) or pending or more)
            print(f"      card text: {' | '.join(card.inner_text().split(chr(10)))[:160]!r}")

        if rehearse_note is not None and targets:
            r = d.send_invite(targets[0], rehearse_note, dry_run=False, rehearse=True)
            report(f"rehearsed invite to {targets[0]}", f"{r.status}: {r.detail}", r.status == "rehearsed")

        threads = d.inbox_threads(8)
        report("inbox threads read (Focused + Other)", len(threads), len(threads) > 0)
        for t in threads[:6]:
            print(f"      - {name_key(t.name)[:28]!r:30} from_me={t.from_me!s:5} unread={t.unread!s:5}")
    finally:
        d.close()
    print("\nAll checks passed." if ok else "\nSome checks failed; adjust app/bot/selectors.py.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
