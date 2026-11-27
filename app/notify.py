"""Email notifications (SMTP). If SMTP isn't configured, messages are only logged."""
import html
import logging
import smtplib
from email.message import EmailMessage

from .config import Config

log = logging.getLogger("notify")


class EmailNotifier:
    def __init__(self, get_recipients):
        # get_recipients: callable -> list[str] (read from dashboard settings each time)
        self.get_recipients = get_recipients
        self.sent: list[dict] = []  # kept for tests / debugging

    def send(self, subject: str, text: str, html_body: str | None = None) -> bool:
        to = [r for r in self.get_recipients() if r]
        self.sent.append({"to": to, "subject": subject, "text": text})
        if not (Config.SMTP_HOST and Config.SMTP_FROM and to):
            log.warning("email not sent (SMTP or recipients not configured): %s", subject)
            return False
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = Config.SMTP_FROM
        msg["To"] = ", ".join(to)
        msg.set_content(text)
        if html_body:
            msg.add_alternative(html_body, subtype="html")
        try:
            if Config.SMTP_SSL:
                server = smtplib.SMTP_SSL(Config.SMTP_HOST, Config.SMTP_PORT, timeout=30)
            else:
                server = smtplib.SMTP(Config.SMTP_HOST, Config.SMTP_PORT, timeout=30)
                if Config.SMTP_STARTTLS:
                    server.starttls()
            with server:
                if Config.SMTP_USER:
                    server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
                server.send_message(msg)
            return True
        except Exception:
            log.exception("email send failed: %s", subject)
            return False

    # ------------------------------------------------------------------ templates

    def reply(self, lead: dict, campaign: dict | None):
        name = lead.get("display_name") or lead.get("full_name") or "A lead"
        camp = (campaign or {}).get("name", "")
        lead_url = f"{Config.APP_BASE_URL}/leads/{lead['_id']}"
        thread = lead.get("thread_url") or "https://www.linkedin.com/messaging/"
        snippet = lead.get("reply_snippet") or ""
        sub = f"💬 {name} replied on LinkedIn" + (f" — {camp}" if camp else "")
        text = (f"{name} ({lead.get('title', '')} @ {lead.get('company', '')}) replied:\n\n"
                f"  \"{snippet}\"\n\nOpen the conversation: {thread}\nLead in dashboard: {lead_url}\n")
        body = (f"<p><b>{html.escape(name)}</b> ({html.escape(lead.get('title', ''))} @ "
                f"{html.escape(lead.get('company', ''))}) replied"
                + (f" to <i>{html.escape(camp)}</i>" if camp else "") + ":</p>"
                f"<blockquote>{html.escape(snippet)}</blockquote>"
                f"<p><a href='{html.escape(thread)}'>Open the conversation on LinkedIn</a> · "
                f"<a href='{html.escape(lead_url)}'>Lead in dashboard</a></p>")
        return self.send(sub, text, body)

    def accepted(self, lead: dict, campaign: dict | None):
        name = lead.get("display_name") or lead.get("full_name") or "A lead"
        sub = f"✅ {name} accepted your connection request"
        return self.send(sub, f"{name} accepted. Follow-up DM is scheduled.\n"
                              f"{Config.APP_BASE_URL}/leads/{lead['_id']}\n")

    def paused(self, reason: str):
        sub = "⚠️ LinkedIn outreach bot paused — needs attention"
        text = (f"The bot paused itself:\n\n  {reason}\n\n"
                f"1. Open the live browser: {Config.LIVE_BROWSER_URL}\n"
                f"2. Fix whatever LinkedIn is showing (log in, security check, ...)\n"
                f"3. Resume from the dashboard: {Config.APP_BASE_URL}/\n")
        return self.send(sub, text)
