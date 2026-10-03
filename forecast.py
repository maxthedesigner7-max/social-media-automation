"""What the queue will do: a projection of which post goes out when, and the numbers for the Queue's health strip.

Nothing here decides anything or posts anything: it replays the same rules the posting job follows (one post per run,
due scheduled posts first, then queue order, held-back posts skipped) against the times the job actually runs, to show
the days ahead. It is a forecast, not a promise, so the page labels it as one:

- The run times come from this Mac's crontab when it holds a plain daily posting job (`M H1,H2 * * *`); otherwise the
  usual 11:00 and 16:00 are assumed and the page says so.
- A post with its own time is placed at that time (the every-15-minutes job posts it within a few minutes). Posts
  without one take the next run slots in queue order, fewest failed attempts first.
- A post held back by a permit, an approval, or a scheduled time that was missed is listed apart, never placed.

Pure functions of the queue and the clock: no files are read or written.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Any

import analytics
import content_generator
import gates
import schedule
from schedule import UAE

DEFAULT_SLOTS = ((11, 0), (16, 0))
WEEKS = 4
MAX_CHIPS_SHOWN = 3


def slots_from_cron(lines: list[str] | None) -> list[tuple[int, int]] | None:
    """The daily run times ((hour, minute), ...) of the posting job in these crontab lines, or None if there is no
    plain daily one. Only `M H[,H...] * * *` is understood; anything cleverer is ignored rather than guessed at."""
    if not lines:
        return None
    found: set[tuple[int, int]] = set()
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "run_cycle.py" not in text or "--scheduled-only" in text:
            continue
        fields = text.split(None, 5)
        if len(fields) < 6 or fields[2:5] != ["*", "*", "*"]:
            continue
        minute, hours = fields[0], fields[1]
        if not minute.isascii() or not minute.isdigit() or not 0 <= int(minute) <= 59:
            continue
        for hour in hours.split(","):
            if hour.isascii() and hour.isdigit() and 0 <= int(hour) <= 23:
                found.add((int(hour), int(minute)))
    return sorted(found) or None


def _slot_at(day: date, slot: tuple[int, int], tz) -> datetime:
    return datetime.combine(day, time(*slot), tzinfo=tz).astimezone(UAE)


def next_run(slots: list[tuple[int, int]], now: datetime, tz=UAE) -> datetime:
    """The first run time after `now`."""
    for offset in range(0, 3):
        for slot in slots:
            when = _slot_at(now.astimezone(tz).date() + timedelta(days=offset), slot, tz)
            if when > now:
                return when
    return now + timedelta(days=1)                       # unreachable with any slot; keeps the type honest


RUN_GRACE = timedelta(minutes=30)       # a run takes a few minutes; a slot only counts as missed after this long
MISSED_LOOKBACK = timedelta(hours=36)


def missed_runs(slots: list[tuple[int, int]], last_run: datetime | None, now: datetime, tz=UAE) -> list[datetime]:
    """Run times in the last 36 hours that came and went with no run recorded after them (oldest first, in UAE time).
    macOS cron does not make up for a run it slept through, so a missed run is a post that was simply not made.
    `last_run` is when the posting job last finished; with no known last run nothing can be called missed."""
    if last_run is None or not slots:
        return []
    today = now.astimezone(tz).date()
    missed = set()
    for offset in range(-2, 1):
        for slot in slots:
            when = _slot_at(today + timedelta(days=offset), slot, tz)
            if now - MISSED_LOOKBACK <= when <= now - RUN_GRACE and last_run < when:
                missed.add(when)
    return sorted(missed)


def describe_runs(runs: list[datetime], now: datetime) -> str:
    """"11:00 today", "16:00 yesterday and 11:00 today"."""
    today = now.astimezone(UAE).date()
    parts = []
    for when in (w.astimezone(UAE) for w in runs):
        day = "yesterday" if when.date() == today - timedelta(days=1) else _day_word(when, now.astimezone(UAE))
        parts.append(f"{when:%H:%M} {day}")
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _in(when: datetime, now: datetime) -> str:
    minutes = max(int((when - now).total_seconds() // 60), 0)
    if minutes < 60:
        return f"in {minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 24:
        return f"in {hours} h {rest} min" if rest else f"in {hours} h"
    return f"in {hours // 24} days"


def _day_word(when: datetime, now: datetime) -> str:
    if when.date() == now.date():
        return "today"
    return "tomorrow" if when.date() == now.date() + timedelta(days=1) else f"{when:%a} {when.day} {when:%b}"


def _title(item: dict) -> str:
    copy = given if isinstance(given := item.get("copy_override"), dict) else {}
    return str(copy.get("headline") or item.get("title") or item.get("topic") or item.get("id") or "Untitled post")[:80]


def _classify(queue: list[dict]) -> dict:
    """Split the pending posts into: held back, scheduled (waiting or due) and plain (in queue order)."""
    held, scheduled, plain = [], [], []
    pending = [i for i in queue if i.get("status") == "pending"]
    for index, item in enumerate(pending):
        problem, state = gates.problem(item), schedule.state(item)
        if problem is not None and not (problem[0] == "schedule" and state == "waiting"):
            held.append({"item": item, "title": _title(item), "reason": problem[0], "why": problem[1]})
        elif state in ("waiting", "due"):
            scheduled.append(item)
        else:
            plain.append((item.get("attempts", 0), index, item))
    plain.sort(key=lambda entry: entry[:2])              # fewest failed attempts first, then queue order
    return {"pending": pending, "held": held, "scheduled": scheduled, "plain": [entry[2] for entry in plain]}


def summary(queue: list[dict], now: datetime, slots: list[tuple[int, int]] | None, renders: dict[str, str],
            tz=UAE) -> dict:
    """The numbers for the Queue's health strip."""
    assumed = not slots
    slots = slots or list(DEFAULT_SLOTS)
    tz = UAE if assumed else tz          # the assumed 11:00/16:00 are UAE times, not this machine's own hours
    parts = _classify(queue)
    ready = [i for i in parts["plain"] + parts["scheduled"]
             if i.get("type") != "video" and content_generator.usable_override(i) and i.get("id") in renders]
    needs = [i for i in parts["pending"] if i.get("type") != "video"
             and not (content_generator.usable_override(i) and i.get("id") in renders)]
    following = next_run(slots, now, tz)
    reasons = {"permit": 0, "approval": 0, "schedule": 0}
    for entry in parts["held"]:
        reasons[entry["reason"]] += 1
    soonest = min((when for i in parts["scheduled"]
                   if schedule.state(i) == "waiting" and (when := schedule.at(i)) is not None), default=None)
    return {
        "pending": len(parts["pending"]), "ready": len(ready), "runway_days": math.ceil(len(ready) / len(slots)),
        "held": len(parts["held"]), "held_by": reasons, "needs_poster": len(needs),
        "scheduled": len(parts["scheduled"]),
        "next_scheduled": schedule.label(soonest) if soonest else None,
        "failed": sum(1 for i in queue if i.get("status") == "failed"),
        "next_run": f"{_day_word(following, now)} at {following:%H:%M}", "next_run_in": _in(following, now),
        "slots": [f"{h:02d}:{m:02d}" for h, m in slots], "assumed": assumed, "per_day": len(slots),
    }


def project(queue: list[dict], now: datetime, slots: list[tuple[int, int]] | None, renders: dict[str, str],
            weeks: int = WEEKS, tz=UAE) -> dict:
    """The next `weeks` weeks (Monday first, starting with this week) as days holding the posts that went out or are
    expected to. Returns {"weeks": [[day, ...7], ...], "held": [...], "beyond": n, "slots": [...], "assumed": bool}."""
    assumed = not slots
    slots = slots or list(DEFAULT_SLOTS)
    tz = UAE if assumed else tz          # the assumed 11:00/16:00 are UAE times, not this machine's own hours
    today = now.date()
    start = today - timedelta(days=today.weekday())
    span = weeks * 7
    days: list[dict[str, Any]] = [{"date": start + timedelta(days=i), "num": (start + timedelta(days=i)).day,
             "weekday": f"{start + timedelta(days=i):%a}", "month": f"{start + timedelta(days=i):%b}",
             "long": f"{start + timedelta(days=i):%A} {(start + timedelta(days=i)).day} {start + timedelta(days=i):%B}",
             "today": start + timedelta(days=i) == today, "past": start + timedelta(days=i) < today, "posts": [],
             "show_month": i == 0 or (start + timedelta(days=i)).day == 1}
            for i in range(span)]
    by_date = {d["date"]: d for d in days}

    def chip(item: dict, when: datetime, kind: str) -> dict:
        return {"id": item.get("id"), "title": _title(item), "type": item.get("type") or "", "kind": kind,
                "time": f"{when:%H:%M}", "poster": renders.get(item.get("id") or ""), "at": when}

    for item in queue:
        if item.get("status") == "posted" and (when := analytics.local_time(item.get("posted_at"))):
            if when.date() in by_date:
                by_date[when.date()]["posts"].append(chip(item, when, "posted"))
    parts = _classify(queue)
    for item in parts["scheduled"]:
        due = schedule.at(item)
        if due is None:
            continue
        when = max(due, now)
        if when.date() in by_date:
            by_date[when.date()]["posts"].append(chip(item, when, "scheduled"))
    queue_order = list(parts["plain"])
    for day in days:
        if day["date"] < today:
            continue
        for slot in slots:
            when = _slot_at(day["date"], slot, tz)
            if when <= now or not queue_order:
                continue
            day["posts"].append(chip(queue_order.pop(0), when, "queue"))
    for day in days:
        day["posts"].sort(key=lambda c: c["at"])
        day["more"] = max(len(day["posts"]) - MAX_CHIPS_SHOWN, 0)
        day["shown"] = day["posts"][:MAX_CHIPS_SHOWN]
    return {"weeks": [days[i:i + 7] for i in range(0, span, 7)], "held": parts["held"], "beyond": len(queue_order),
            "slots": [f"{h:02d}:{m:02d}" for h, m in slots], "assumed": assumed,
            "first": f"{days[0]['num']} {days[0]['month']}", "last": f"{days[-1]['num']} {days[-1]['month']}"}
