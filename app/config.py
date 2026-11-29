"""Environment configuration. Runtime-tunable knobs (caps, hours, dry run) live in Mongo
(see app.store.DEFAULT_SETTINGS) so they can be changed from the dashboard."""
import os


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Config:
    # MongoDB Atlas: mongodb+srv://user:pass@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority
    MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017")
    MONGO_DB = os.getenv("MONGO_DB", "li_outreach")

    # Dashboard login (HTTP Basic)
    ADMIN_USER = os.getenv("ADMIN_USER", "admin")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

    # Links used in emails / UI
    APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")
    LIVE_BROWSER_URL = os.getenv(
        "LIVE_BROWSER_URL", "http://localhost:6080/vnc.html?autoconnect=1&resize=scale"
    )

    # Email (works with Amazon SES SMTP, Google Workspace SMTP relay, SendGrid, etc.)
    SMTP_HOST = os.getenv("SMTP_HOST", "")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "")
    SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)
    SMTP_SSL = _bool("SMTP_SSL", False)

    # Worker / browser
    DATA_DIR = os.getenv("DATA_DIR", "/data")
    BROWSER_PROFILE_DIR = os.getenv("BROWSER_PROFILE_DIR", os.path.join(DATA_DIR, "browser-profile"))
    SCREENSHOT_DIR = os.getenv("SCREENSHOT_DIR", os.path.join(DATA_DIR, "screenshots"))
    LINKEDIN_BASE_URL = os.getenv("LINKEDIN_BASE_URL", "https://www.linkedin.com").rstrip("/")
    HEADLESS = _bool("HEADLESS", False)  # worker runs headed inside Xvfb so you can watch it
    CHROME_EXECUTABLE = os.getenv("CHROME_EXECUTABLE", "")  # blank = Playwright's Chromium

    # Juicebox (people search): the worker opens a campaign's search link and reads the results
    JUICEBOX_EMAIL = os.getenv("JUICEBOX_EMAIL", "")
    JUICEBOX_PASSWORD = os.getenv("JUICEBOX_PASSWORD", "")
    JUICEBOX_PROFILE_DIR = os.getenv("JUICEBOX_PROFILE_DIR", os.path.join(DATA_DIR, "juicebox-profile"))
