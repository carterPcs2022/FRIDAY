"""core/clock.py -- the boss's wall clock, not the server's.

FRIDAY runs on a host whose clock is UTC. Anything that decides "is it
night?", "is it 8am?" or says the time out loud has to use the boss's
timezone, or quiet hours land at 7pm, the morning brief fires at 3am and
"what time is it" is hours off.

now_local() returns a *naive* datetime holding the boss's wall-clock
time. Naive on purpose: the rest of the codebase stores and compares
naive datetime.now() values, and mixing in aware ones raises TypeError.
Use it for time-of-day decisions and spoken times; leave data timestamps
(stored ISO strings, durations, expiry math) on datetime.now().

Set USER_TIMEZONE to an IANA name (e.g. "America/New_York").
"""
from __future__ import annotations

import os
from datetime import datetime

DEFAULT_TIMEZONE = "America/New_York"


def get_timezone_name() -> str:
    # `or`, not getenv's default arg: a blank env var must still fall back.
    return os.getenv("USER_TIMEZONE") or DEFAULT_TIMEZONE


def now_local() -> datetime:
    """Boss's current wall-clock time as a naive datetime. Falls back to
    server-local time if the tz database is unavailable (e.g. a minimal
    container without tzdata) rather than breaking time-of-day logic."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(get_timezone_name())).replace(tzinfo=None)
    except Exception:
        return datetime.now()
