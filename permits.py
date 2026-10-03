"""Advertising permits for property ads (listings and promotions).

Ajman has a Real Estate Advertising Permit service for real estate professionals (fees by type, valid for 3 months,
applied for through UAE Pass): https://www.ajman.ae/en/servicecatalog/services/3221 . That page doesn't say whether the
permit number must appear in the ad, and only you can confirm which of your posts need one, so what happens with a
post that has no valid permit is a setting, not an assumption:

    require   property ads without a valid permit are never posted (the default: it fails safe)
    warn      they are flagged in the dashboard but still go out
    off       permits are ignored

A permit is valid when it has a number and its expiry date (if one is recorded) has not passed. Expiry is judged in
UAE time, so a permit is not used a few hours past its last day just because a server runs on another clock. The check
happens when a post is picked to go out, not only when it is saved, because a permit can lapse in between.
Tips, awareness posts and videos are not property ads and are never affected.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone, tzinfo

import store

_UAE: tzinfo
try:
    from zoneinfo import ZoneInfo
    _UAE = ZoneInfo("Asia/Dubai")
except Exception:  # no tz database on this machine: the UAE has no daylight saving, so a fixed +4 is exact
    _UAE = timezone(timedelta(hours=4))

AD_TYPES = ("listing", "promotion")
RULES = {
    "require": "Don't post property ads without a valid permit",
    "warn": "Warn me, but post anyway",
    "off": "Ignore permits",
}
DEFAULT_RULE = "require"
WARN_DAYS = 7          # "expires soon" starts this many days out
NUMBER_MAX = 40
_NUMBER = re.compile(rf"^[A-Za-z0-9][A-Za-z0-9 ./_-]{{1,{NUMBER_MAX - 1}}}$")


# --- settings --------------------------------------------------------------------------------------

def rule() -> str:
    value = store.get_setting("permit_rule", DEFAULT_RULE)
    # A hand-edited settings file can hold anything (a list, a number): fall back rather than crash a page.
    return value if isinstance(value, str) and value in RULES else DEFAULT_RULE


def print_on_ads() -> bool:
    """Whether a permit number is printed on the poster and caption (on unless switched off)."""
    return store.get_setting("permit_print", True) is not False


def today() -> date:
    return datetime.now(_UAE).date()


# --- input ----------------------------------------------------------------------------------------

def clean_number(text) -> str:
    """"" for none, else the permit number tidied up. Raises ValueError with a message for the person typing."""
    number = " ".join(str(text or "").split())
    if not number:
        return ""
    if not _NUMBER.match(number):
        raise ValueError(f"The permit number can use letters, numbers, spaces and - / . _ "
                         f"(2 to {NUMBER_MAX} characters).")
    return number


def clean_expiry(text) -> str:
    """"" for none, else YYYY-MM-DD."""
    text = str(text or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError("Use a real date for when the permit expires.") from None


# --- what a post's permit says ---------------------------------------------------------------------

def status(item: dict, on: date | None = None) -> dict:
    """{"applies", "state", "message", "days_left"} for one post.

    state: not_needed (not a property ad), missing, expired, expiring (valid, ends within WARN_DAYS),
           valid, no_expiry (a number but no end date recorded).
    """
    if item.get("type") not in AD_TYPES:
        return {"applies": False, "state": "not_needed", "message": "", "days_left": None}
    number = str(item.get("permit_number") or "").strip()
    if not number:
        return {"applies": True, "state": "missing", "message": "No ad permit number.", "days_left": None}
    try:
        expires = date.fromisoformat(str(item.get("permit_expires") or ""))
    except ValueError:
        return {"applies": True, "state": "no_expiry", "message": "The permit has no expiry date recorded.",
                "days_left": None}
    left = (expires - (on or today())).days
    if left < 0:
        return {"applies": True, "state": "expired", "message": f"The permit expired on {expires.isoformat()}.",
                "days_left": left}
    if left <= WARN_DAYS:
        when = "today" if left == 0 else f"in {left} day{'' if left == 1 else 's'}"
        return {"applies": True, "state": "expiring", "message": f"The permit expires {when} ({expires.isoformat()}).",
                "days_left": left}
    return {"applies": True, "state": "valid", "message": f"The permit is valid until {expires.isoformat()}.",
            "days_left": left}


def problem(item: dict, on: date | None = None) -> str | None:
    """Why this post must not go out right now (None if it can). Only under the "require" rule."""
    if rule() != "require":
        return None
    found = status(item, on)
    return found["message"] if found["state"] in ("missing", "expired") else None


def eligible(item: dict) -> bool:
    return problem(item) is None


def blocked(queue: list[dict], on: date | None = None) -> list[dict]:
    """Pending posts that are waiting for a valid permit."""
    return [i for i in queue if i.get("status") == "pending" and problem(i, on) is not None]


def flag(item: dict, on: date | None = None) -> dict | None:
    """What to show on the post in the dashboard, or None when there's nothing to say:
    {"state", "message", "blocked", "level": "danger" | "warning"}."""
    if rule() == "off":
        return None
    found = status(item, on)
    if found["state"] in ("not_needed", "valid"):
        return None
    stops = rule() == "require" and found["state"] in ("missing", "expired")
    level = "danger" if found["state"] in ("missing", "expired") else "warning"
    return {"state": found["state"], "message": found["message"], "blocked": stops, "level": level}


# --- printing it -----------------------------------------------------------------------------------

def number_to_print(item: dict) -> str:
    """The permit number to put on the poster and in the caption ("" when there is none or printing is off)."""
    if item.get("type") not in AD_TYPES or not print_on_ads():
        return ""
    return str(item.get("permit_number") or "").strip()


def poster_line(item: dict, language: str = "en") -> str:
    """The permit line for the poster footer, in the poster's language."""
    return caption_lines(number_to_print(item), "ar" if language == "ar" else "en")


def caption_lines(number: str, language: str) -> str:
    """The permit line(s) for a caption: language is "en", "ar" or "both"."""
    if not number:
        return ""
    english, arabic = f"Ad permit no. {number}", f"رقم تصريح الإعلان: {number}"
    return {"en": english, "ar": arabic, "both": f"{english}\n{arabic}"}.get(language, english)
