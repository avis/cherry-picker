# LinkedIn outreach bot — project context for Claude Code

Recruiting outreach for Avi's team: a Juicebox list becomes paced LinkedIn outreach.
Flow: **Juicebox link (or CSV) → campaign → connection invite (+ note) → accepted → follow-up DM → reply → email + dashboard "Needs you"**.
v1 was built in a claude.ai session on 2026-11-27 and handed off here. The 2026-11-27/28 Claude Code session made it run against live LinkedIn and Juicebox. README.md has the user-facing deploy and run guide.

## Decisions already made (don't relitigate without asking)
- **Browser automation with Playwright** (Avi's choice), not an API service like Unipile or an off-the-shelf tool. He knows that LinkedIn's User Agreement bans automation and that the account could be restricted.
- **Project rule: no detection evasion.** No stealth plugins, fingerprint spoofing, CAPTCHA solving, proxy rotation or `navigator.webdriver` patching. When LinkedIn (or Juicebox) shows a login wall, a checkpoint, a CAPTCHA or a restriction, the bot **pauses and emails**. It never works around them. Human-paced volume is fine.
- **The bot never logs itself in.** `LINKEDIN_*` and `JUICEBOX_*` credentials in `.env` are used only by a person-run login step; a verification code is relayed by a person.
- **The account is Recruiter Lite. Message only 1st-degree connections, with a normal DM, never an InMail.** The Message button also appears for non-connections and would spend InMail credits.
  The **one exception** (Avi, 2026-11-28): a **free Open Profile message** to a non-connection instead of an invite. It is sent only when the compose window explicitly says the message is free and nothing mentions credits, and it fails closed (close the compose, send an invite instead). It sits behind the `open_profile_messages` setting, which stays **off until it has been verified on a real Open Profile member**.
- **Test mode (global, ON by default) replaces the old dry run.** Each campaign reads its full list, but every invite and message goes to the **test profile** in Settings (Avi Saranga, linkedin.com/in/saranga). It stands in for the campaign's **top 2 people, one slot at a time**: slot 1 starts by itself, and slot 2 runs after Avi removes the connection, the recruiter deletes the conversation, and someone presses "Run slot 2". Messages use the test profile's own details. Going live means unticking Test mode in Settings and typing `LIVE`.
- **Juicebox: no API for search results**, so the worker reads the web app with the recruiter's Juicebox login, in its own browser profile (`/data/juicebox-profile`). It reads names and LinkedIn URLs only: no export, no credits, and it never clicks "Edit Search" (that duplicates the search). Accepted links are a search (`/project/<id>/search?search_id=`), a shortlist (`/project/<id>/shortlist`), the Agent's **approved** profiles (`/project/<id>/eren`, read as `&leadsTab=contacted`), and a share link (`/search/<token>`, the first 30 only).
- **MongoDB Atlas** (`MONGO_URL=mongodb+srv://…`). Local Mongo exists only as the compose profile `local-mongo`.
- **Deploy:** Docker Compose on an Ubuntu EC2 box (t3.medium, Elastic IP). Ports are bound to 127.0.0.1 and reached through an SSH tunnel. Nothing is public. A Mac build is arm64; for EC2, build there or use `--platform linux/amd64`.
- **Notifications:** email over SMTP (SES or similar). The dashboard is the main UI. Avi may want it restyled to match his product, so ask for a screenshot.

## Layout
```
app/config.py         env config (Mongo, SMTP, admin auth, data dirs, LINKEDIN_BASE_URL, JUICEBOX_*)
app/db.py             Mongo client (certifi for Atlas TLS), indexes, utcnow() = naive UTC
app/store.py          lead statuses (class S), DEFAULT_SETTINGS (runtime knobs in Mongo), campaigns, test slots, contactable_filter, events, stats
app/importer.py       Juicebox/LinkedIn CSV → leads, insert_leads (url_key = lowercased slug; unique index, global dedupe)
app/templating.py     {first_name} {company|fallback} lead placeholders + {hiring_company} {role} {job_url} {pitch} campaign placeholders; 300-char note trim
app/pacing.py         work/watch hours (tz-aware), caps (daily, rolling 7d), invite spacing, follow-up delay
app/notify.py         SMTP EmailNotifier: reply / accepted / paused emails
app/bot/selectors.py  EVERY LinkedIn selector and regex. When LinkedIn changes, fix only this file
app/bot/driver.py     Playwright persistent-profile driver: send_invite (+ free Open Profile), send_message, recent_connections, inbox_threads, health_check
app/bot/juicebox.py   Juicebox reader (search / shortlist / agent / share), its selectors and login
app/bot/worker.py     main loop. One unit per tick: layout check (12h) → Juicebox job → replies → acceptances → one follow-up → one invite
app/bot/selfcheck.py  read-only live selector check (`python -m app.bot.selfcheck <profile-url>`); same checks as health_check
app/web/main.py       FastAPI + Jinja dashboard (HTTP Basic, ADMIN_USER/ADMIN_PASSWORD). Templates in app/web/templates, CSS in app/web/static/style.css
worker/start.sh       Xvfb + fluxbox + x11vnc + noVNC (:6080) + worker
tests/                pytest. mongomock DB; FakeDriver worker tests; real Playwright driver vs tests/mock_linkedin; real Juicebox reader vs tests/mock_juicebox.py; web via TestClient
```

## LinkedIn and Juicebox markup (verified live 2026-11-27/28)
- **LinkedIn's "SDUI" redesign uses hashed classes (`ekf…`), so never select on classes.**
  - The profile card is the nearest `<section>` around the heading (`h2`) that matches the page-title name. Names can be shortened ("Tyler L.").
  - Connect is an `<a aria-label="Invite <name> to connect">`, and the driver only clicks one that names this person.
  - A pending invite can show only under the card's **More** menu, which opens in a floating portal at `<body>` level.
  - Message is a plain "Message" link. The top nav also has a "More" button, so always search the card, not the page.
- **The messaging overlay** is the classic `msg-*` component inside an open shadow root (`div#interop-outlet`). Playwright CSS pierces it. The inbox is read from the overlay on `/feed/` (Focused and Other tabs), **never `/messaging/`**, which would open and mark read the newest thread.
- **Juicebox** uses generated classes, so rows are found structurally (the smallest block with one `linkedin.com/in/` link).
  - The pager reads "X - Y of N". Juicebox reopens a search on the last page viewed, so the reader goes back to page 1 first.
  - Pages are AI-scored on demand and can take ~60s, so the reader waits up to 60s per page with 3 tries, and marks a read `incomplete` rather than silently stopping.

## Lead state machine (`app/store.py: S`)
`queued → invited → accepted → messaged → replied`, plus `expired` (invite unanswered after N days), `skipped` (email required / no Connect / profile gone / by hand) and `failed` (3 errors on one lead).
- **Test mode:** `contactable_filter` lets the worker pick only the test lead (`is_test`, `test_slot`, `stands_in_for`). The worker also refuses any non-test lead (`_guard_test_mode`). Real people are added and counted but never selected.
- A pending invite sent outside the bot (the recruiter invites by hand too) becomes `invited` with a note.
- Acceptance comes from the Connections page (`ConnectionCard` blocks, most recent first), matched on `url_key` or `profile_key`.
- Replies come from the overlay list only, so threads stay unread. A preview without "You:" counts as a reply. Before the follow-up DM, only **unread** threads count. Leads are matched by normalised name (`importer.name_key`), and ambiguous names are ignored.
- Bot pause kinds:
  - `login` / `checkpoint`: auto-resume once the live browser is logged in again.
  - `restricted`: never auto-resumes.
  - `drift`: the 12h read-only layout check failed. Never auto-resumes; fix `selectors.py`, rebuild, then Resume.
  - `errors`: 5 in a row.
  - `acceptance`: below the minimum acceptance rate on invites more than 7 days old.
  - `manual`.

## Commands
```bash
python3 -m venv .venv && source .venv/bin/activate          # Python 3.10+
pip install -r requirements.txt mongomock pytest httpx && python -m playwright install chromium
python -m pytest -q                                          # 76 tests, ~2 min (driver/Juicebox tests launch Chromium)
docker compose up -d --build                                  # full stack (needs .env from .env.example)
docker compose stop worker && docker compose run --rm worker bash -c 'Xvfb :99 -screen 0 1400x940x24 -nolisten tcp & sleep 1; DISPLAY=:99 python -m app.bot.selfcheck https://www.linkedin.com/in/<someone>/'; docker compose start worker
```
Tests use `CHROME_EXECUTABLE` if set, then `google-chrome` on PATH, otherwise Playwright's Chromium. The LinkedIn browser profile can only be open once, so stop the worker before any one-off LinkedIn script.

## Status (2026-11-28)
**Verified:** the Docker image builds and boots on arm64; the stack runs locally against Atlas. Live LinkedIn: login, nav, profile card, Connect name-matching, More menu (including Pending), Connections, inbox overlay, health check. Live Juicebox: login and all four link kinds (a 443-person search read to the end).

**Not verified live yet:**
1. Clicking Send in the connect dialog, and the Pending state after sending. Everything before Send is verified: the native `<dialog>`, the "Add a note" link, and the tiptap/ProseMirror note editor (typed and read back by `selfcheck --rehearse-invite`, which cancels instead of sending).
2. The normal message window for a 1st-degree connection. Both get exercised by the first test-mode round with Avi.
3. The free Open Profile compose (setting off).
4. SMTP delivery, and the amd64 build on EC2.
(The overlay's unread marker was verified live on 2026-11-28.)

## Next steps
- Run the test round (slot 1, then slot 2) and fix whatever the connect dialog and message window turn out to need.
- v2: withdraw stale pending invites; Slack alerts; reply detection from LinkedIn notification emails over IMAP as a second signal.
- Possibly restyle the dashboard to match Avi's product UI.

## Conventions
- Avi pastes whole shell blocks and runs them at once, so give self-contained paste-and-run blocks.
- Keep LinkedIn selectors in `selectors.py` and Juicebox ones in `bot/juicebox.py`. Any new LinkedIn action needs a mock page in `tests/mock_linkedin/server.py` plus a driver test, and a FakeDriver path in `tests/test_worker.py`.
- Live inspection is read-only unless Avi approves the specific action. Clicking Connect or Send on a real profile needs explicit approval.
- Datetimes are naive UTC everywhere (`db.utcnow()`). Convert to local only for display and working-hour checks.
