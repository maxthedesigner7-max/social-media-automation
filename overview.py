"""What the Overview shows: the numbers behind the home dashboard, worked out from plain data.

`build()` takes an `Inputs` (the queue, the posting log, the leads, the Facebook inbox and a few facts about this
computer) and returns everything the page draws: KPI cards with a change against the previous period, the trend
charts, the "needs your attention" list, the lead pipeline, where leads come from, the best posts, what goes out next,
recent activity and the state of the connections. It never reads or writes a file itself, so the same code can be shown
with sample data (overview_demo.py) without any risk to the real queue or leads.

Honesty rules, as on the Performance page: a post whose engagement hasn't been fetched is "not measured", never zero;
a change against the previous period is only shown as a percentage when that period had something to compare with;
and every number says what period it covers.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import analytics
import charts
import content_generator
import fb_inbox
import gates
import leads as leads_module
import schedule
import setup_check
import store

PERIODS = (("7", "7 days"), ("30", "30 days"), ("90", "90 days"))
DEFAULT_PERIOD = "30"
POSTS_PER_DAY = 2            # what the usual schedule posts (11:00 and 16:00): how many days of content is ready
FEED_LIMIT = 8
FEED_DAYS = 21
SOURCES_LIMIT = 5
UPCOMING_LIMIT = 4
FOLLOW_UPS_LIMIT = 4
TONE_RANK = {"danger": 0, "warning": 1, "info": 2}
CONNECTIONS = (("facebook_page", "Facebook Page"), ("instagram_connection", "Instagram"),
               ("anthropic_key", "Claude"), ("cron", "Schedule"), ("whatsapp", "WhatsApp"),
               ("lead_capture", "Lead capture"), ("pms", "Property system"))
CONNECTION_WORDS = {"done": "On", "todo": "To do", "attention": "Check", "optional": "Off", "unknown": "Not tested"}


@dataclass
class Inputs:
    now: datetime                                   # aware, UAE time
    days: int
    queue: list[dict]
    log_rows: list[dict]
    leads: list[dict]
    inbox: list[dict]
    setup: list[dict]                               # setup_check rows
    renders: dict[str, str] = field(default_factory=dict)           # queue item id -> its newest poster's file name
    poster_exists: Callable[[str], bool] = lambda name: False       # is this poster file on disk?
    sample: bool = False


# --- small helpers ----------------------------------------------------------------------------------

def _day(value) -> date | None:
    when = analytics.local_time(value)
    return when.date() if when else None


def _label(day: date) -> str:
    return f"{day.day} {day:%b}"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _title(item: dict) -> str:
    copy = item.get("copy_override") if isinstance(item.get("copy_override"), dict) else {}
    return str(copy.get("headline") or item.get("title") or item.get("topic") or item.get("id") or "Untitled post")[:90]


def ago(value, now: datetime) -> str:
    """"3 hours ago" for a stored time, measured against `now` ("" if it isn't a time)."""
    when = analytics.local_time(value)
    if when is None:
        return ""
    seconds = max((now - when).total_seconds(), 0)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def _series(events: list[tuple[date, float]], start: date, days: int) -> list[float]:
    """One value per day from `start`: the sum of the events that fell on that day."""
    out = [0.0] * days
    for day, value in events:
        index = (day - start).days
        if 0 <= index < days:
            out[index] += value
    return out


def _total(events: list[tuple[date, float]], first: date, last: date) -> float:
    return sum(value for day, value in events if first <= day <= last)


def _engagement_series(posts: list[dict], first: date, days: int) -> list[float | None]:
    """Engagement per day. A day with posts but none of them measured yet is None (no reading), not 0: today's posts
    have no numbers until they are fetched, and drawing that as a crash to zero would be wrong."""
    total: dict[date, float] = {}
    unmeasured: set[date] = set()
    for p in posts:
        day = p["at"].date()
        if p["measured"]:
            total[day] = total.get(day, 0.0) + p["engagement"]
        else:
            unmeasured.add(day)
    out: list[float | None] = []
    for i in range(days):
        day = first + timedelta(days=i)
        out.append(total[day] if day in total else None if day in unmeasured else 0.0)
    return out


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


def _lead_link(inp: Inputs, lead_id) -> tuple[str, dict]:
    """Where a lead's name links to. Invented sample leads have no page of their own, so they link to the list."""
    return ("leads_page", {}) if inp.sample else ("lead_detail", {"lead_id": lead_id})


def _post_link(inp: Inputs, item_id: str, in_queue: bool) -> tuple[str, dict]:
    if inp.sample or not in_queue:
        return "history_page", {}
    return "queue_page", {"item": item_id}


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

    def card(key, label, glyph, events, endpoint, args, hint, series=None):
        current, previous = _total(events, first, last), _total(events, prev_first, prev_last)
        return {"key": key, "label": label, "glyph": glyph, "value": _number(current),
                "delta": delta(current, previous, days),
                "spark": charts.sparkline(series if series is not None else _series(events, first, days)),
                "hint": hint, "endpoint": endpoint, "args": args}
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
             hint_engagement, series=_engagement_series(posts, first, days)),
        card("leads", "New leads", "users", created, "leads_page", {}, f"Last {days} days"),
        card("won", "Leads won", "check", won, "leads_page", {"filter": "won"},
             f"{rate}% win rate" if rate is not None else "No closed leads yet"),
    ]
    return cards, {"won": closed_won, "lost": closed_lost, "rate": rate}


def _chart(inp: Inputs, posts: list[dict], first: date) -> dict:
    days = inp.days
    dates = [first + timedelta(days=i) for i in range(days)]
    engagement = _engagement_series(posts, first, days)
    posted = _series([(p["at"].date(), 1.0) for p in posts], first, days)
    created = _series([(d, 1.0) for lead in inp.leads if (d := _day(lead.get("created_at")))], first, days)
    labels = [_label(d) for d in dates]
    known = [v for v in engagement if v is not None]
    peak = max(known, default=0)
    pending_days = sum(1 for v in engagement if v is None)
    if peak:
        where = labels[engagement.index(peak)]
        summary = (f"Engagement per day, {_label(dates[0])} to {_label(dates[-1])}: {_number(sum(known))} in all, "
                   f"highest {_number(peak)} on {where}.")
    else:
        summary = "No engagement numbers in this period yet."
    return {"engagement": charts.area_chart(list(zip(labels, engagement, strict=True))),
            "leads": charts.bar_chart(list(zip(labels, created, strict=True))),
            "summary": summary,
            "table": [{"label": lab, "posts": _number(p), "engagement": None if e is None else _number(e),
                       "leads": _number(c)}
                      for lab, p, e, c in zip(labels, posted, engagement, created, strict=True) if p or e or c],
            "posts": _number(sum(posted)), "total": _number(sum(known)), "new_leads": _number(sum(created)),
            "pending_days": pending_days}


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
        endpoint, args = _lead_link(inp, lead["id"])
        follow_ups.append({"id": lead["id"], "name": lead.get("name") or "Someone", "state": state, "text": text,
                           "wa": leads_module.whatsapp_url(lead), "endpoint": endpoint, "args": args})
    return {"stages": stages, "total": len(inp.leads), "open": sum(counts[s] for s in leads_module.OPEN_STAGES),
            "won": won_lost["won"], "lost": won_lost["lost"], "win_rate": won_lost["rate"],
            "follow_ups": follow_ups, "more_follow_ups": max(len(due) - FOLLOW_UPS_LIMIT, 0)}


def _sources(inp: Inputs, first: date, last: date) -> list[dict]:
    period = [lead for lead in inp.leads if (d := _day(lead.get("created_at"))) and first <= d <= last]
    rows = leads_module.by_source(period)[:SOURCES_LIMIT]
    biggest = max((r["total"] for r in rows), default=1)
    return [{**r, "pct": max(6, round(100 * r["total"] / biggest))} for r in rows]


def _top_posts(inp: Inputs) -> list[dict]:
    ranked = analytics.report(inp.log_rows, inp.queue, inp.leads, days=inp.days, now=inp.now)["top"][:3]
    out = []
    for p in ranked:
        name = p["poster"] if p["poster"] and inp.poster_exists(p["poster"]) else inp.renders.get(p["id"])
        endpoint, args = _post_link(inp, p["id"], any(i.get("id") == p["id"] for i in inp.queue))
        out.append({"id": p["id"], "title": p["title"], "type": p["type"], "engagement": p["engagement"],
                    "likes": p["likes"], "comments": p["comments"], "shares": p["shares"], "leads": p["leads"],
                    "when": p["when_text"], "poster": name, "endpoint": endpoint, "args": args})
    return out


def _up_next(inp: Inputs) -> dict:
    queue = inp.queue
    pending = [i for i in queue if i.get("status") == "pending"]
    ready = [i for i in pending if i.get("type") != "video" and content_generator.usable_override(i)
             and i.get("id") in inp.renders]
    nxt = store.pick_next(queue, gates.eligible)
    rows = []

    def row(item: dict, kind: str, when: str) -> dict:
        return {"id": item.get("id"), "title": _title(item), "type": item.get("type") or "", "kind": kind,
                "when": when, "poster": inp.renders.get(item.get("id")), "video": item.get("type") == "video",
                "endpoint": "queue_page", "args": {"item": item.get("id")}}
    if nxt is not None:
        rows.append(row(nxt, "next", "Goes out at the next run"))
    coming = [i for i in schedule.upcoming(queue) if i.get("status") == "pending" and schedule.state(i) == "waiting"
              and (nxt is None or i.get("id") != nxt.get("id"))]
    for item in coming[:UPCOMING_LIMIT]:
        rows.append(row(item, "scheduled", schedule.label(schedule.at(item))))
    return {"rows": rows, "next": nxt, "pending": len(pending), "ready": len(ready),
            "drafts": sum(1 for i in queue if i.get("status") == "draft"),
            "runway_days": math.ceil(len(ready) / POSTS_PER_DAY) if ready else 0}


def _feed(inp: Inputs, posts: list[dict], today: date) -> list[dict]:
    cutoff = inp.now - timedelta(days=FEED_DAYS)
    events: list[dict] = []
    queue_ids = {i.get("id") for i in inp.queue}

    def add(at, glyph, text, endpoint, args=None, kind=""):
        when = analytics.local_time(at)
        if when is not None and when >= cutoff:
            events.append({"at": when, "glyph": glyph, "text": text, "kind": kind, "endpoint": endpoint,
                           "args": args or {}})
    for p in posts:
        endpoint, args = _post_link(inp, p["id"], p["id"] in queue_ids)
        add(p["at"].isoformat(), "send", f"Posted: {p['title']}", endpoint, args, "post")
    for lead in inp.leads:
        name = lead.get("name") or "Someone"
        endpoint, args = _lead_link(inp, lead.get("id"))
        source = leads_module.SOURCES.get(lead.get("source"), "Other")
        add(lead.get("created_at"), "users", f"New lead: {name} via {source}", endpoint, args, "lead")
        for event in lead.get("history") or []:
            if not isinstance(event, dict):
                continue
            if event.get("kind") == "stage":
                add(event.get("at"), "check", f"{name}: {event.get('text')}", endpoint, args, "stage")
            elif event.get("kind") in leads_module.CONTACT_KINDS:
                add(event.get("at"), "message", f"{name}: {leads_module.NOTE_KINDS[event['kind']].lower()} logged",
                    endpoint, args, "contact")
    for item in inp.inbox:
        if item.get("kind") == "leadform":
            text = f"Lead form from {item['from_name']}" if item.get("from_name") else "New lead form submission"
        else:
            text = f"{fb_inbox.KINDS[item['kind']]} from {item.get('from_name') or 'a Facebook user'}"
        add(item.get("received_at") or item.get("at"), "message", text, "leads_inbox", {}, "inbox")
    events.sort(key=lambda e: e["at"], reverse=True)
    out = events[:FEED_LIMIT]
    for e in out:
        e["ago"] = ago(e["at"].isoformat(), inp.now)
    return out


def _connections(inp: Inputs) -> list[dict]:
    rows = {r["key"]: r for r in inp.setup}
    found = []
    for key, label in CONNECTIONS:
        row = rows.get(key)
        if row is not None:
            found.append({"key": key, "label": label, "state": row["state"], "word": CONNECTION_WORDS[row["state"]]})
    return found


def build(inp: Inputs) -> dict:
    today = inp.now.date()
    days = inp.days
    first = today - timedelta(days=days - 1)
    prev_last, prev_first = first - timedelta(days=1), first - timedelta(days=days)
    posts = analytics.posts(inp.log_rows, inp.queue, inp.leads, inp.now)
    in_period = [p for p in posts if first <= p["at"].date() <= today]
    kpis, won_lost = _kpis(inp, posts, first, today, prev_first, prev_last)
    setup = setup_check.summary(inp.setup)
    return {
        "days": days, "first": _label(first), "last": _label(today), "sample": inp.sample,
        "kpis": kpis, "chart": _chart(inp, posts, first),
        "attention": _attention(inp, posts, today), "pipeline": _pipeline(inp, won_lost, today),
        "sources": _sources(inp, first, today), "top_posts": _top_posts(inp), "up_next": _up_next(inp),
        "feed": _feed(inp, posts, today), "connections": _connections(inp),
        "setup": {"ready": setup["ready"], "blocking": setup["blocking"]},
        "has_posts": bool(in_period), "has_leads": bool(inp.leads),
    }
