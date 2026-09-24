"""The Planner home page ("Your week"): the next seven days with each post at the time it is expected to go out, how
long the ready posts last, whether anything stops posting, and what is waiting for you.

Pure: everything comes from the queue forecast (forecast.py replays the posting job's own rules against the real run
times), the setup check's rows and the Overview's numbers. Nothing is read from or written to disk here.
"""
from __future__ import annotations

from datetime import datetime

import forecast
import setup_check

WEEK = 7
LATER_SHOWN = 10
TODO_SHOWN = 5


def _greeting(now: datetime) -> str:
    return "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 17 else "Good evening"


def _state(setup_rows: list[dict], strip: dict) -> dict:
    """The one line at the top: posting normally, or what is stopping it."""
    blocking = [r for r in setup_rows if r["key"] in setup_check.BLOCKING and r["state"] in ("todo", "attention")]
    if blocking:
        row = blocking[0]
        more = len(blocking) - 1
        return {"tone": "paused", "title": "Posting is paused",
                "detail": row["detail"] + (f" ({more} more thing{'' if more == 1 else 's'} to fix.)" if more else ""),
                "fix": row["fix"]}
    cron = next((r for r in setup_rows if r["key"] == "cron"), None)
    if cron is None or cron["state"] != "done":
        return {"tone": "paused", "title": "Nothing posts by itself yet",
                "detail": cron["detail"] if cron else "No posting schedule was found.",
                "fix": cron["fix"] if cron else ""}
    missed = next((r for r in setup_rows if r["key"] == "cron_missed" and r["state"] == "attention"), None)
    if missed:                      # set up correctly, but a run was slept through: don't say "On schedule"
        return {"tone": "paused", "title": "A scheduled run was missed", "detail": missed["detail"],
                "fix": missed["fix"]}
    return {"tone": "ok", "title": "On schedule",
            "detail": f"The next post goes out {strip['next_run']} ({strip['next_run_in']}).", "fix": ""}


# The setup check names each item by how it should end up ("The Facebook Page is connected"); a to-do list reads
# better as what to do. Anything not listed keeps the setup check's own title.
TODO_TITLES = {
    "facebook_page": "Connect the Facebook Page", "anthropic_key": "Add the Claude key",
    "claude_connection": "Check the Claude key works", "facebook_connection": "Check the Facebook token works",
    "instagram_connection": "Link Instagram to the Page", "env_private": "Make the .env file private",
    "fonts": "Install the poster fonts", "queue_file": "Repair the queue file", "content_next": "Add something to post",
    "content_permits": "Add the missing ad permit", "content_schedule": "Fix the post times that were missed",
    "arabic_reviewed": "Have the Arabic captions checked", "cron": "Turn on the posting schedule",
    "cron_scheduled": "Add the every-15-minutes job", "cron_missed": "Keep the Mac awake at the posting times",
    "whatsapp": "Link WhatsApp",
    "alerts": "Choose a group for alerts",
    "lead_capture": "Finish Facebook lead capture", "pms": "Fix the listing sync",
}


def _todo(setup_rows: list[dict]) -> dict:
    open_rows = [r for r in setup_rows if r["state"] in ("todo", "attention")]
    open_rows.sort(key=lambda r: (r["key"] not in setup_check.BLOCKING, r["state"] != "todo"))
    items = [{"key": r["key"], "title": TODO_TITLES.get(r["key"], r["title"]), "detail": r["detail"],
              "blocking": r["key"] in setup_check.BLOCKING} for r in open_rows]
    return {"rows": items[:TODO_SHOWN], "more": max(len(items) - TODO_SHOWN, 0), "total": len(items)}


def build(queue: list[dict], now: datetime, slots: list[tuple[int, int]] | None, renders: dict[str, str],
          setup_rows: list[dict], tz=None) -> dict:
    """Everything the Plan page shows, apart from the Overview's lead and engagement numbers."""
    kwargs = {"tz": tz} if tz is not None else {}
    strip = forecast.summary(queue, now, slots, renders, **kwargs)
    projection = forecast.project(queue, now, slots, renders, weeks=3, **kwargs)
    ahead = [day for week in projection["weeks"] for day in week if day["date"] >= now.date()]
    week = ahead[:WEEK]
    later_chips = [chip for day in ahead[WEEK:] for chip in day["posts"] if chip["kind"] != "posted"]
    upcoming = [chip for day in ahead for chip in day["posts"] if chip["kind"] != "posted"]
    last = upcoming[-1]["at"] if upcoming and not projection["beyond"] else None
    held = [{"id": h["item"].get("id"), "title": h["title"], "why": h["why"]} for h in projection["held"]]
    return {
        "greeting": _greeting(now), "today": f"{now:%A} {now.day} {now:%B}",
        "state": _state(setup_rows, strip), "strip": strip,
        "week": week, "week_first": week[0], "week_last": week[-1],
        "next_id": upcoming[0]["id"] if upcoming else None,
        "later": later_chips[:LATER_SHOWN], "later_more": max(len(later_chips) - LATER_SHOWN, 0) + projection["beyond"],
        "runway_days": strip["runway_days"], "runway_until": f"{last:%a} {last.day} {last:%b}" if last else None,
        "runway_pct": min(100, round(100 * strip["runway_days"] / 14)),     # a full bar is two weeks of posts
        "held": held, "todo": _todo(setup_rows), "assumed": projection["assumed"], "slots": projection["slots"],
    }
