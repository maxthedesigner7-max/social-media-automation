"""Per-post scheduling: "not before this time".

A post can carry a date and time in UAE time (`scheduled_for`). Until then it is held back; once the time has come it
goes out at the next run and ahead of posts that have no time (earliest first). Three things follow from "at the next
run":

- Nothing here runs by itself. A post goes out when the posting cycle runs after its time, so how exactly it keeps its
  time depends on how often you run the cycle. `run_cycle.py --scheduled-only` is meant for a job every 15 minutes: it
  posts only what is due, and does nothing else.
- A post that missed its time by more than GRACE (the computer was off, the run failed) is not posted late: "Eid
  greetings" on the wrong day is worse than a gap. It waits for you to set a new time, remove the schedule, or use
  Post now.
- "Post now" ignores the schedule, because it is a person's own decision. A post that has gone out, or been undone,
  loses its schedule (the time was used up).

Like the permit and approval rules this is checked when a post is picked to go out (see gates.py), so an edited time
takes effect at once and nothing can go out early.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import store

UAE: tzinfo
try:
    from zoneinfo import ZoneInfo
    UAE = ZoneInfo("Asia/Dubai")
except Exception:  # no tz database on this machine: the UAE has no daylight saving, so a fixed +4 is exact
    UAE = timezone(timedelta(hours=4))

GRACE = timedelta(hours=24)        # a post more than this late is held instead of posted late
MAX_AHEAD = timedelta(days=366)    # catches a mistyped year
TOLERANCE = timedelta(minutes=5)   # a time typed a moment ago is not "in the past"
MAX_EVERY_DAYS = 30
STATUSES = ("draft", "pending")    # a draft keeps its time but can't post until it is set to pending
INPUT_FORMAT = "%Y-%m-%dT%H:%M"    # what <input type="datetime-local"> sends and expects


class ScheduleError(ValueError):
    """A time or batch can't be used (the message says why)."""


def now() -> datetime:
    return datetime.now(UAE)


def local_tz():
    """This machine's own timezone (what a crontab's hours are written in)."""
    return datetime.now().astimezone().tzinfo


# --- reading a time ---------------------------------------------------------------------------------

def parse(value) -> datetime | None:
    """A stored or typed time as an aware UAE datetime, or None if it isn't one. A time without a zone is UAE time."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        when = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return when.replace(tzinfo=UAE) if when.tzinfo is None else when.astimezone(UAE)


def clean(value: str) -> str:
    """Validate what a person typed and return the form we store ("" means: no schedule).
    Raises ScheduleError for something that isn't a time, is in the past or is implausibly far away."""
    if not value.strip():
        return ""
    when = parse(value)
    if when is None:
        raise ScheduleError("The scheduled time isn't a valid date and time.")
    moment = now()
    if when < moment - TOLERANCE:
        raise ScheduleError("The scheduled time has already passed. Choose a later time, or use Post now.")
    if when > moment + MAX_AHEAD:
        raise ScheduleError("The scheduled time is more than a year away. Check the year.")
    return when.isoformat(timespec="minutes")


def at(item: dict) -> datetime | None:
    return parse(item.get("scheduled_for"))


# --- what a schedule means for a post ---------------------------------------------------------------

def state(item: dict) -> str:
    """none | waiting (its time hasn't come) | due (its time has come) | missed (too late to post) | invalid"""
    raw = item.get("scheduled_for")
    if raw is None or raw == "":
        return "none"
    when = parse(raw)
    if when is None:
        return "invalid"      # a hand-edited file: hold it rather than guess when it meant
    moment = now()
    if moment < when:
        return "waiting"
    return "missed" if moment >= when + GRACE else "due"


_INVALID_MESSAGE = "Its scheduled time isn't a valid date and time. Set it again or remove it."


def _missed_message(when: datetime | None) -> str:
    hours = int(GRACE.total_seconds() // 3600)
    return (f"Its scheduled time ({label(when)}) passed more than {hours} hours ago, so it was not posted late. "
            "Set a new time, remove the schedule, or use Post now.")


def problem(item: dict) -> str | None:
    """Why a PENDING post must not go out right now because of its schedule (None if it can)."""
    if item.get("status") != "pending":
        return None
    found = state(item)
    if found == "waiting":
        return f"Scheduled for {label(at(item))}."
    if found == "missed":
        return _missed_message(at(item))
    if found == "invalid":
        return _INVALID_MESSAGE
    return None


def eligible(item: dict) -> bool:
    return problem(item) is None


def is_due(item: dict) -> bool:
    """A pending post whose time has come (and that isn't too late): what `run_cycle.py --scheduled-only` posts."""
    return item.get("status") == "pending" and state(item) == "due"


# --- showing a time ---------------------------------------------------------------------------------

def label(when: datetime | None) -> str:
    """"Today, 18:00", "Tomorrow, 18:00", "Thu 24 Sep, 18:00" (with the year when it isn't this year)."""
    if when is None:
        return "an unknown time"
    today = now().date()
    clock = f"{when:%H:%M}"
    if when.date() == today:
        return f"Today, {clock}"
    if when.date() == today + timedelta(days=1):
        return f"Tomorrow, {clock}"
    year = f" {when.year}" if when.year != today.year else ""
    return f"{when:%a} {when.day} {when:%b}{year}, {clock}"


def day_label(when: datetime) -> str:
    today = now().date()
    if when.date() == today:
        return "Today"
    if when.date() == today + timedelta(days=1):
        return "Tomorrow"
    year = f" {when.year}" if when.year != today.year else ""
    return f"{when:%A} {when.day} {when:%B}{year}"


def flag(item: dict) -> dict | None:
    """What to show on a draft or pending post that has a schedule ({"state", "label", "message", "level", "input"}),
    or None if it has none."""
    if item.get("status") not in STATUSES:
        return None
    found = state(item)
    if found == "none":
        return None
    when = at(item)
    shown = label(when)
    if found == "invalid":
        message, level = _INVALID_MESSAGE, "danger"
    elif found == "missed":
        message, level = _missed_message(when), "danger"
    elif found == "due":
        message, level = f"Scheduled for {shown}. That time has come, so it goes out at the next run.", "info"
    else:
        message, level = f"Scheduled for {shown} (UAE time). It won't go out before then.", "info"
    if item.get("status") == "draft" and found in ("waiting", "due"):
        message += " It is a draft, so it won't post until you set it to pending."
    return {"state": found, "label": shown, "message": message, "level": level,
            "input": when.strftime(INPUT_FORMAT) if when else ""}


# --- lists and counts for the Schedule page and the overview ----------------------------------------

def scheduled(queue: list[dict]) -> list[dict]:
    """Drafts and pending posts that have a time, soonest first (posts with an unreadable time last)."""
    found = [i for i in queue if i.get("status") in STATUSES and state(i) != "none"]
    return sorted(found, key=lambda i: (at(i) is None, at(i) or now()))


def upcoming(queue: list[dict]) -> list[dict]:
    return [i for i in scheduled(queue) if state(i) in ("waiting", "due")]


def stale(queue: list[dict]) -> list[dict]:
    """Posts whose time passed too long ago (or can't be read): they need a decision from a person."""
    return [i for i in scheduled(queue) if state(i) in ("missed", "invalid")]


def unscheduled(queue: list[dict]) -> list[dict]:
    """Pending posts without a time, in queue order."""
    return [i for i in queue if i.get("status") == "pending" and state(i) == "none"]


def days(queue: list[dict]) -> list[dict]:
    """The upcoming posts grouped by UAE calendar day: [{"label": "Tomorrow", "posts": [...]}]."""
    groups: list[dict] = []
    for item in upcoming(queue):
        when = at(item)
        if when is None:
            continue
        if not groups or groups[-1]["date"] != when.date():
            groups.append({"date": when.date(), "label": day_label(when), "posts": []})
        groups[-1]["posts"].append(item)
    return groups


def summary(queue: list[dict]) -> dict:
    """{"waiting", "due", "missed", "next"}: pending posts only (a draft's time changes nothing yet)."""
    pending = [i for i in scheduled(queue) if i.get("status") == "pending"]
    waiting = [i for i in pending if state(i) == "waiting"]
    return {
        "waiting": len(waiting),
        "due": sum(1 for i in pending if state(i) == "due"),
        "missed": sum(1 for i in pending if state(i) in ("missed", "invalid")),
        "next": label(at(waiting[0])) if waiting else None,
    }


# --- changing schedules -----------------------------------------------------------------------------

def spread(item_ids: list[str], start: datetime, every_days: int = 1) -> tuple[list[str], list[tuple[str, str]]]:
    """Give each post its own slot: the first at `start`, the next `every_days` later at the same time of day, and so
    on, in queue order. Returns (scheduled ids, [(id, why not)]). Raises ScheduleError, changing nothing, if a slot
    would be in the past or more than a year away. One save, one lock."""
    if not 1 <= every_days <= MAX_EVERY_DAYS:
        raise ScheduleError(f"Choose between every day and every {MAX_EVERY_DAYS} days.")
    if start < now() - TOLERANCE:
        raise ScheduleError("The first time has already passed. Choose a later time.")
    wanted = set(item_ids)
    skipped: list[tuple[str, str]] = []
    with store.transaction() as queue:
        found = {i.get("id") for i in queue}
        skipped += [(item_id, "not in the queue") for item_id in dict.fromkeys(item_ids) if item_id not in found]
        chosen = []
        for item in queue:
            if item.get("id") not in wanted:
                continue
            if item.get("status") in STATUSES:
                chosen.append(item)
            else:
                skipped.append((item["id"], f"it is {item.get('status')}, and only drafts and pending posts can be "
                                            "scheduled"))
        if chosen and start + timedelta(days=every_days * (len(chosen) - 1)) > now() + MAX_AHEAD:
            raise ScheduleError("That would run more than a year ahead. Choose fewer posts or a shorter gap.")
        for number, item in enumerate(chosen):
            item["scheduled_for"] = (start + timedelta(days=every_days * number)).isoformat(timespec="minutes")
        return [i["id"] for i in chosen], skipped


def set_time(item_id: str, value: str) -> dict:
    """Give one post its own time (moved to another day on the Calendar or Home, by dragging or with Move). `value`
    is a typed time, checked the way clean() checks one. Returns the post as saved. Raises ScheduleError, changing
    nothing, if the time is not usable or the post can't wait for a time (only drafts and pending posts can)."""
    stored = clean(value)
    if not stored:
        raise ScheduleError("Choose a day and a time.")
    with store.transaction() as queue:
        item = store.find_item(queue, item_id)
        if item is None:
            raise ScheduleError("That post isn't in the queue any more.")
        if item.get("status") not in STATUSES:
            raise ScheduleError(f"It is {item.get('status')}, and only drafts and pending posts can be moved.")
        item["scheduled_for"] = stored
        return dict(item)


def clear_many(item_ids: list[str]) -> list[str]:
    """Remove the schedule from these posts. Returns the ids that had one."""
    cleared = []
    with store.transaction() as queue:
        wanted = set(item_ids)
        for item in queue:
            if item.get("id") in wanted and "scheduled_for" in item:
                del item["scheduled_for"]
                cleared.append(item["id"])
    return cleared
