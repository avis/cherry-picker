import os
import sys
from datetime import datetime

import mongomock
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db as dbmod  # noqa: E402


@pytest.fixture
def db():
    d = mongomock.MongoClient()["test"]
    dbmod.set_db(d)
    yield d
    dbmod._db = None


class Clock:
    def __init__(self, start: datetime):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        from datetime import timedelta
        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    # Tuesday 2026-12-01 10:00 Pacific == 18:00 UTC
    return Clock(datetime(2026, 12, 1, 18, 0, 0))
