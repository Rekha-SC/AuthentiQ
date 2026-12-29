"""
clock.py — one way to handle time everywhere: UTC, ISO text in the databases.

UTC avoids confusion when servers and users are in different time zones; the
app converts to local time only for display.

Functions that depend on time (consent expiry, reminders, token lifetimes) take
a `now` argument. Normal runs pass the real time; the checks pass a chosen
time, so "72 hours later" can be tested instantly instead of by waiting.
"""
from datetime import datetime, timezone


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_text(moment: datetime) -> str:
    """e.g. 2026-12-09T12:30:00+00:00"""
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_text(text: str) -> datetime:
    return datetime.fromisoformat(text)


def utc_now() -> str:
    return to_text(now_utc())
