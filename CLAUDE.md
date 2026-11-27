# LinkedIn outreach bot — project context for Claude Code

Recruiting outreach for Avi's team: a Juicebox search export becomes paced LinkedIn outreach.
Flow: **Juicebox CSV → campaign → connection invite (+ note) → accepted → follow-up DM → reply → email + dashboard "Needs you"**.
v1 was built in a claude.ai session on 2026-11-27 and handed off here. README.md has the user-facing deploy and run guide.

## Decisions already made (don't relitigate without asking)
- **Browser automation with Playwright** (Avi's choice), not an API service like Unipile or an off-the-shelf tool. He knows that LinkedIn's User Agreement bans automation and that the account could be restricted.
- **Project rule: no detection evasion.** No stealth plugins, fingerprint spoofing, CAPTCHA solving, proxy rotation or `navigator.webdriver` patching. When LinkedIn shows a login wall, a checkpoint or a restriction, the bot **pauses and emails**. It never works around them. Human-paced volume is fine.
- **After acceptance, send a normal DM, not an InMail.** The account is **Recruiter Lite**. Only message 1st-degree profiles. The Message button also appears for non-connections and would spend InMail credits.
- **MongoDB Atlas** (`MONGO_URL=mongodb+srv://…`). Local Mongo exists only as the compose profile `local-mongo`.
- **Deploy:** Docker Compose on an Ubuntu EC2 box (t3.medium, Elastic IP). Ports are bound to 127.0.0.1 and reached through an SSH tunnel. Nothing is public.
- **Notifications:** email over SMTP (SES or similar). The dashboard is the main UI. Avi may want it restyled to match his product, so ask for a screenshot.
- **Dry run is ON by default.** It never clicks Connect or Send. It doesn't even click Connect, because some LinkedIn variants send the invite straight away.

## Layout
```
app/config.py        env config (Mongo, SMTP, admin auth, data dirs, LINKEDIN_BASE_URL)
app/db.py            Mongo client (certifi for Atlas TLS), indexes, utcnow() = naive UTC
app/store.py         lead statuses (class S), DEFAULT_SETTINGS (runtime knobs in Mongo), bot state, events, funnel stats
app/importer.py      Juicebox/LinkedIn CSV → leads. Header aliases + detect the /in/ URL column by value. url_key = lowercased slug (unique index, global dedupe)
app/templating.py    {first_name} {company|fallback} placeholders, 300-char note trim
app/pacing.py        work/watch hours (tz-aware), caps (daily, rolling 7d), invite spacing, follow-up delay
app/notify.py        SMTP EmailNotifier: reply / accepted / paused emails
app/bot/selectors.py EVERY LinkedIn selector and regex. When LinkedIn changes, fix only this file
app/bot/driver.py    Playwright persistent-profile driver: send_invite, send_message, recent_connections, inbox_threads, ensure_session, looks_logged_in
app/bot/worker.py    main loop. One action per tick: replies → acceptances → one follow-up → one invite
app/bot/selfcheck.py read-only live selector check (`python -m app.bot.selfcheck <profile-url>`)
app/web/main.py      FastAPI + Jinja dashboard (HTTP Basic). Templates in app/web/templates, CSS in app/web/static/style.css
worker/start.sh      Xvfb + fluxbox + x11vnc + noVNC (:6080) + worker
tests/               pytest. mongomock DB; FakeDriver tests for the worker state machine; real Playwright driver vs tests/mock_linkedin (local fake pages); web tests via TestClient; seed_demo.py = demo data
```

## Lead state machine (`app/store.py: S`)
`queued → invited → accepted → messaged → replied`, plus `expired` (invite unanswered after N days), `skipped` (email required / no Connect / profile gone / by hand) and `failed` (3 errors on one lead).
- Dry run doesn't change status. It sets `dry_run_invite_at` / `dry_run_message_at`, and selection skips leads with those set while dry run is on.
- Acceptance: the Connections page (most recent first), matched on `url_key` or `profile_key` (the canonical slug after redirects).
- Reply: inbox **list only**, so threads stay unread. A preview without "You:" counts as a reply. Before the follow-up DM, only **unread** threads count, to avoid mistaking an old chat with a connection for a reply. Leads are matched by normalised name (`importer.name_key`), and ambiguous names are ignored.
- Bot pause kinds: `login` / `checkpoint` (auto-resume once the live browser is logged in again), `restricted` (never auto-resumes), `errors` (5 in a row), `acceptance` (below min rate on invites more than 7 days old), `manual`.

## Commands
```bash
python3 -m venv .venv && source .venv/bin/activate          # Python 3.10+
pip install -r requirements.txt mongomock pytest httpx && python -m playwright install chromium
python -m pytest -q                                          # 38 tests, ~30s (driver tests launch Chromium)
MONGO_URL=mongodb://localhost:27017 DATA_DIR=./data uvicorn app.web.main:app --reload   # dashboard (needs a mongod)
MONGO_URL=... DATA_DIR=./data python -m app.bot.worker        # worker, headed browser on your desktop
docker compose up -d --build                                  # full stack (needs .env from .env.example)
```
Tests use `CHROME_EXECUTABLE` if set, then `google-chrome` on PATH, otherwise Playwright's Chromium.

## Status at handoff
Verified: unit, worker and web tests; the real driver against the mock pages; UI screenshots at desktop and mobile widths; `docker compose config`.
**Not verified yet:**
1. `docker compose build` and boot. The image has never been built: check apt packages, the `/usr/share/novnc` path and `x11vnc -storepasswd`.
2. Selectors against **live LinkedIn**. They're modelled on LinkedIn's aria-labels (`Invite X to connect`, `Pending…`, `Message X`, `More actions`, `· 1st`, `msg-conversation-listitem`, `/mynetwork/invite-connect/connections/`). Run `selfcheck` first and expect some drift.
3. SMTP delivery and the Atlas connection from EC2.

## Next steps Avi mentioned or that are natural
- Build and boot the stack, log in through noVNC, dry-run a campaign, then run selfcheck.
- v2: Recruiter Lite InMail for people who don't accept within N days; withdraw stale pending invites; Slack alerts; reply detection from LinkedIn notification emails over IMAP as a second signal.
- Possibly restyle the dashboard to match Avi's product UI.

## Conventions
- Avi pastes whole shell blocks and runs them at once, so give self-contained paste-and-run blocks.
- Keep LinkedIn-specific selectors in `selectors.py`. Any new LinkedIn action needs a mock page in `tests/mock_linkedin/server.py` plus a driver test, and a FakeDriver path in `tests/test_worker.py`.
- Datetimes are naive UTC everywhere (`db.utcnow()`). Convert to local only for display and working-hour checks.
