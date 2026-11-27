# LinkedIn outreach bot (Juicebox → connect → follow-up → reply alerts)

Turns a Juicebox search export into paced LinkedIn outreach:

```
Juicebox CSV ─▶ campaign ─▶ connection invite (+ note) ─▶ accepted? ─▶ follow-up DM ─▶ reply? ─▶ email + "Needs you"
```

* **worker**: a real Chromium (Playwright), logged in to your LinkedIn, doing one action at a time inside working hours.
* **web**: a dashboard with bot status, replies, the pipeline, campaigns, a per-person timeline and settings.
* **MongoDB Atlas** stores campaigns, leads and events. The browser login lives on a Docker volume on the box.

> **Read this first.** LinkedIn's User Agreement prohibits software that automates activity on the site, and
> accounts that get caught are restricted. This bot keeps human-like volume, stops itself when LinkedIn shows a
> login wall, security check or restriction notice, and never tries to hide or get around those. It still
> carries that risk, so use an account you're prepared to have restricted.

---

## 1. Deploy on EC2

**Instance:** Ubuntu 24.04, t3.medium (4 GB), 20 GB disk. Attach an **Elastic IP**. In the security group, open only port 22, and only from your IP.
**Atlas:** create a database user and add the Elastic IP under *Network Access*.

From your laptop (copies the project up and runs the setup):

```bash
EC2=ubuntu@YOUR_ELASTIC_IP
scp li-outreach.zip $EC2:~ && ssh $EC2 'sudo apt-get update -qq && sudo apt-get install -y -qq unzip && unzip -oq li-outreach.zip && cd li-outreach && bash deploy/ec2-setup.sh'
```

On the box, fill in `.env` (`MONGO_URL`, `ADMIN_PASSWORD`, `VNC_PASSWORD`, `SMTP_*`), then start everything:

```bash
ssh $EC2 'cd li-outreach && nano .env && sudo docker compose up -d --build && sudo docker compose ps'
```

Open the tunnel from your laptop and leave it running. Nothing is exposed to the internet:

```bash
ssh -N -L 8000:localhost:8000 -L 6080:localhost:6080 ubuntu@YOUR_ELASTIC_IP
```

* Dashboard: <http://localhost:8000>
* Live browser (watch the bot, log in): <http://localhost:6080/vnc.html?autoconnect=1&resize=scale>

## 2. First run checklist

1. **Log in to LinkedIn in the live browser.** The bot starts paused ("LinkedIn session is logged out") and resumes by itself once you're logged in. LinkedIn may ask for a security check the first time it sees the EC2 address. Complete it there. The login is stored in the `app-data` volume.
2. **Settings:** add the notification emails, check the time zone and working hours, and keep the low default caps (15 invites/day, 80/week).
3. **Create a campaign:** in Juicebox, export the search as CSV, then go to *Campaigns → New campaign*, upload it, and write the note and follow-up.
4. **Dry run (on by default).** Let it go through a few people. Each one shows *Dry-run invite* in Activity: it opened the profile, found Connect and built the note, but didn't click anything.
5. **Check the live selectors** (read-only, recommended before going live):
   ```bash
   cd li-outreach && sudo docker compose stop worker && sudo docker compose run --rm -e HEADLESS=true worker python -m app.bot.selfcheck https://www.linkedin.com/in/SOMEONE/ ; sudo docker compose start worker
   ```
6. **Go live:** turn off *Dry run* in Settings and watch the first two or three invites in the live browser.

## 3. How it decides things

| Step | How |
|---|---|
| Invite | Opens the profile and finds *Connect* in the top card, or under *More*. Adds the note (300-char limit, trimmed at a word), then Send. Skips people where LinkedIn asks for their email or where there's no Connect option. |
| Pace | Daily and rolling-7-day caps, spread evenly over working hours with jitter. If LinkedIn shows the weekly-limit dialog, invites pause for 24h while follow-ups and reply checks keep going. |
| Accepted | Every 2h it reads *My Network → Connections* (most recent first) and matches profile URLs. |
| Follow-up | A normal DM (no InMail credits), sent 2–20h after acceptance inside working hours. It's only sent if the profile shows **1st degree**. On Premium and Recruiter Lite the Message button also exists for non-connections, and using it would spend InMail credits. |
| Reply | Every 30 min (7:00–22:00, any day) it reads the conversation **list** without opening threads, so they stay unread for you. A conversation counts as a reply when its preview doesn't start with "You:". Before the follow-up has gone out, only **unread** conversations count, so an old chat with an existing connection isn't mistaken for a reply. |
| Give up | Invites still unanswered after 21 days are marked *No answer*. |
| Safety stops | It pauses and emails you on a login wall, security check, restriction notice, 5 errors in a row, or acceptance below 20% (counted on invites more than a week old). Login and security-check pauses resume by themselves once you've dealt with them. A restriction never auto-resumes. |

Nobody is contacted twice. A LinkedIn profile can exist in only one campaign, and re-imports skip people already in the system.

## 4. When LinkedIn changes its pages

Every selector is in `app/bot/selectors.py`. If errors start showing up (each one comes with a screenshot on the lead page and in Activity), run the selfcheck above, fix the selector it reports as `BAD`, and rebuild with `sudo docker compose up -d --build worker`.

## 5. Local development

```bash
pip install -r requirements.txt mongomock pytest httpx && python -m playwright install chromium
python -m pytest -q          # unit tests, worker state machine, real Playwright driver against mock LinkedIn pages, web UI
```

The driver tests run Chromium against `tests/mock_linkedin/`, a small fake of LinkedIn's markup. They prove the driver's logic, not that LinkedIn's live markup still matches. That's what `selfcheck` is for.

## 6. Not in v1 (good next steps)

* InMail via Recruiter Lite for people who don't accept within N days
* Withdrawing invites that are still pending after the expiry window, which keeps the pending count low
* Slack alerts alongside email
* Reply detection from LinkedIn's notification emails (IMAP) as a second signal
