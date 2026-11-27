"""MongoDB access (Atlas in production, any mongod for local testing)."""
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, MongoClient

from .config import Config

_db = None


def utcnow() -> datetime:
    """Naive UTC datetime — what pymongo stores and returns by default."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _client_kwargs(url: str) -> dict:
    kw = {"serverSelectionTimeoutMS": 15000, "appname": "li-outreach"}
    if url.startswith("mongodb+srv://") or "tls=true" in url.lower():
        try:
            import certifi

            kw["tlsCAFile"] = certifi.where()
        except ImportError:  # system CA bundle is fine too
            pass
    return kw


def get_db():
    global _db
    if _db is None:
        client = MongoClient(Config.MONGO_URL, **_client_kwargs(Config.MONGO_URL))
        _db = client[Config.MONGO_DB]
        ensure_indexes(_db)
    return _db


def set_db(db) -> None:
    """Used by tests to inject a mongomock database."""
    global _db
    _db = db
    ensure_indexes(db)


def ensure_indexes(db) -> None:
    # One LinkedIn person = one lead, across all campaigns (never contact someone twice)
    db.leads.create_index("url_key", unique=True)
    db.leads.create_index([("campaign_id", ASCENDING), ("status", ASCENDING)])
    db.leads.create_index([("status", ASCENDING), ("created_at", ASCENDING)])
    db.leads.create_index("profile_key")
    db.events.create_index([("ts", DESCENDING)])
    db.events.create_index([("lead_id", ASCENDING), ("ts", ASCENDING)])
