"""The numbers on the Home page ("Your week"), worked out from plain data.

`build()` takes an `Inputs` (the queue, the posting log, the leads, the Facebook inbox and the setup check's rows) and
returns the key numbers for the last `days` days with a change against the period before, the "needs your attention"
list and the lead pipeline. It never reads or writes a file itself. The week ahead comes from plan.py.

Honesty rules, as on the Performance page: a post whose engagement hasn't been fetched is "not measured", never zero;
a change against the previous period is only shown as a percentage when that period had something to compare with;
and every number says what period it covers.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import analytics
import fb_inbox
import gates
import leads as leads_module
import schedule
import setup_check
import store

PERIOD_DAYS = 30             # the Home page's numbers cover the last 30 days
FOLLOW_UPS_LIMIT = 4
TONE_RANK = {"danger": 0, "warning": 1, "info": 2}


@dataclass
class Inputs:
    now: datetime                                   # aware, UAE time
    days: int
    queue: list[dict]
    log_rows: list[dict]
    leads: list[dict]
    inbox: list[dict]
    setup: list[dict]                               # setup_check rows


# --- small helpers ----------------------------------------------------------------------------------

def _day(value) -> date | None:
    when = analytics.local_time(value)
    return when.date() if when else None


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _total(events: list[tuple[date, float]], first: date, last: date) -> float:
    return sum(value for day, value in events if first <= day <= last)


def delta(current: float, previous: float, days: int) -> dict:
    """How this period compares with the one before: {"text", "tone", "title"}. A percentage is only given when the
    previous period had something to compare with ("New" when it had nothing and this one has)."""
    span = f"the previous {days} days"
    if not previous and not current:
        return {"text": "\u2013", "tone": "flat", "title": f"Nothing in this period or in {span}"}
    if not previous:
        return {"text": "New", "tone": "up", "title": f"Nothing in {span}"}
    percent = round((current - previous) / previous * 100)
    if percent == 0:
        return {"text": "0%", "tone": "flat", "title": f"{previous:g} in {span}"}
    sign = "+" if percent > 0 else "−"
    return {"text": f"{sign}{abs(percent)}%", "tone": "up" if percent > 0 else "down",
            "title": f"{previous:g} in {span}"}


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 1)


# --- the parts of the page --------------------------------------------------------------------------

def _kpis(inp: Inputs, posts: list[dict], first: date, last: date, prev_first: date,
          prev_last: date) -> tuple[list, dict]:
    days = inp.days
    posted = [(p["at"].date(), 1.0) for p in posts]
    measured = [p for p in posts if p["measured"]]
    engagement = [(p["at"].date(), float(p["engagement"])) for p in measured]
    created = [(d, 1.0) for lead in inp.leads if (d := _day(lead.get("created_at")))]
    won = [(d, 1.0) for lead in inp.leads if (d := _day(leads_module.won_at(lead)))]

    def card(key, label, glyph, events, endpoint, args, hint):
        current, previous = _total(events, first, last), _total(events, prev_first, prev_last)
        return {"key": key, "label": label, "glyph": glyph, "value": _number(current),
                "delta": delta(current, previous, days), "hint": hint, "endpoint": endpoint, "args": args}
    in_period = [p for p in measured if first <= p["at"].date() <= last]
    total_engagement = sum(p["engagement"] for p in in_period)
    unmeasured = sum(1 for p in posts if first <= p["at"].date() <= last and not p["measured"])
    avg = f"{total_engagement / len(in_period):.1f}".rstrip("0").rstrip(".") if in_period else None
    hint_engagement = (f"{avg} per post" if avg else "No numbers yet") + (
        f" · {unmeasured} not measured yet" if unmeasured and avg else "")
    closed_won = sum(1 for lead in inp.leads if leads_module.stage_of(lead) == "won")
    closed_lost = sum(1 for lead in inp.leads if leads_module.stage_of(lead) == "lost")
    closed = closed_won + closed_lost
    rate = round(100 * closed_won / closed) if closed else None
    cards = [
        card("posts", "Posts published", "send", posted, "history_page", {}, f"Last {days} days"),
        card("engagement", "Engagement", "check-circle", engagement, "analytics_page", {"period": str(days)},
             hint_engagement),
        card("leads", "New leads", "users", created, "leads_page", {}, f"Last {days} days"),
        card("won", "Leads won", "check", won, "leads_page", {"filter": "won"},
             f"{rate}% win rate" if rate is not None else "No closed leads yet"),
    ]
    return cards, {"won": closed_won, "lost": closed_lost, "rate": rate}


def _attention(inp: Inputs, posts: list[dict], today: date) -> list[dict]:
    queue = inp.queue
    held = gates.held(queue)
    lead_counts = leads_module.summary(inp.leads, today)
    inbox_new = fb_inbox.counts(inp.inbox)["new"]
    failed = [i for i in queue if i.get("status") == "failed"]
    stuck = [i for i in queue if store.is_stuck(i)]
    missed = [i for i in queue if i.get("status") == "pending" and schedule.state(i) in ("missed", "invalid")]
    old_unmeasured = sum(1 for p in posts if not p["measured"] and not p["settling"])
    blocking = setup_check.summary(inp.setup)["blocking"]
    rows: list[dict] = []

    def add(key, tone, glyph, count, text, endpoint, args=None):
        rows.append({"key": key, "tone": tone, "glyph": glyph, "count": count, "text": text, "endpoint": endpoint,
                     "args": args or {}})
    if failed:
        add("failed", "danger", "alert", len(failed), f"{_plural(len(failed), 'post')} failed to post",
            "queue_page", {"status": "failed"})
    if stuck:
        add("stuck", "danger", "alert", len(stuck), f"{_plural(len(stuck), 'post')} stuck while posting",
            "queue_page", {"status": "posting"})
    if blocking:
        add("setup", "warning", "settings", len(blocking), "Not ready to post: " + "; ".join(blocking), "setup_page")
    if lead_counts["new"]:
        add("new_leads", "warning", "users", lead_counts["new"],
            f"{_plural(lead_counts['new'], 'new lead')} waiting for a first reply", "leads_page",
            {"filter": "attention"})
    if lead_counts["due"]:
        add("follow_ups", "warning", "clock", lead_counts["due"],
            f"{_plural(lead_counts['due'], 'follow-up')} due", "leads_page", {"filter": "due"})
    if held["permit"]:
        add("permits", "warning", "alert", len(held["permit"]),
            f"{_plural(len(held['permit']), 'property ad')} waiting for a valid permit", "queue_page",
            {"permit": "blocked"})
    if missed:
        add("missed", "warning", "calendar", len(missed),
            f"{_plural(len(missed), 'scheduled post')} missed {'its' if len(missed) == 1 else 'their'} time",
            "schedule_page")
    if inbox_new:
        add("inbox", "info", "message", inbox_new, f"{inbox_new} new from Facebook to look at", "leads_inbox")
    if held["approval"]:
        add("approvals", "info", "check", len(held["approval"]),
            f"{_plural(len(held['approval']), 'post')} waiting for your approval", "queue_page",
            {"approval": "waiting"})
    if old_unmeasured:
        add("unmeasured", "info", "refresh", old_unmeasured,
            f"{_plural(old_unmeasured, 'post')} without engagement numbers: refresh engagement", "analytics_page")
    return sorted(rows, key=lambda r: TONE_RANK[r["tone"]])


def _pipeline(inp: Inputs, won_lost: dict, today: date) -> dict:
    counts = {key: 0 for key in leads_module.STAGES}
    for lead in inp.leads:
        counts[leads_module.stage_of(lead)] += 1
    biggest = max(counts.values(), default=0)
    stages = [{"key": key, "label": label, "count": counts[key],
               "pct": max(6, round(100 * counts[key] / biggest)) if counts[key] and biggest else 0}
              for key, label in leads_module.STAGES.items()]
    due = [lead for lead in inp.leads if leads_module.is_due(lead, today)]
    due.sort(key=lambda lead: (lead.get("follow_up") or "", lead.get("created_at") or ""))
    follow_ups = []
    for lead in due[:FOLLOW_UPS_LIMIT]:
        state, text = leads_module.follow_up_state(lead, today)
        follow_ups.append({"id": lead["id"], "name": lead.get("name") or "Someone", "state": state, "text": text,
                           "wa": leads_module.whatsapp_url(lead), "endpoint": "lead_detail",
                           "args": {"lead_id": lead["id"]}})
    return {"stages": stages, "total": len(inp.leads), "open": sum(counts[s] for s in leads_module.OPEN_STAGES),
            "won": won_lost["won"], "lost": won_lost["lost"], "win_rate": won_lost["rate"],
            "follow_ups": follow_ups, "more_follow_ups": max(len(due) - FOLLOW_UPS_LIMIT, 0)}


def build(inp: Inputs) -> dict:
    today = inp.now.date()
    days = inp.days
    first = today - timedelta(days=days - 1)
    prev_last, prev_first = first - timedelta(days=1), first - timedelta(days=days)
    posts = analytics.posts(inp.log_rows, inp.queue, inp.leads, inp.now)
    in_period = [p for p in posts if first <= p["at"].date() <= today]
    kpis, won_lost = _kpis(inp, posts, first, today, prev_first, prev_last)
    return {"days": days, "kpis": kpis, "attention": _attention(inp, posts, today),
            "pipeline": _pipeline(inp, won_lost, today), "has_posts": bool(in_period)}
