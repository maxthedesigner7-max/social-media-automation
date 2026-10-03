"""Performance: what the numbers say about the posts you have published.

Everything here is worked out from data the system already keeps: the posting log (when each post went out, and its
likes, comments and shares once "Refresh engagement" has fetched them), the queue (what each post was), and the leads
(which post brought whom). Nothing is fetched from Facebook here, and reach or impressions are not included: they need
extra Facebook permissions that can only be tried with a real Page token.

Being honest with small numbers matters more than looking clever, so:

- Engagement is likes + comments + shares. A post whose numbers have never been fetched is "not measured", which is not
  the same as 0, so it is left out of every average and counted separately.
- A post needs a couple of days to collect its likes. Posts newer than SETTLE are counted in the totals but not compared
  with older ones, or a post from this morning would always look like the worst.
- A group (a weekday, a post type, ...) is only ranked once it has MIN_SAMPLE posts. "What stands out" says how many
  posts each figure rests on, and is only written when at least two groups qualify.
- Times are UAE time.
- A post's look (layout, colour theme, font, poster language) is what the posting log recorded when it went out. Posts
  logged before looks were recorded are left out of the look comparisons rather than guessed.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import charts
import config
import leads as leads_module
import poster_generator
import store
from schedule import UAE

PERIODS = (("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days"), ("all", "All time"))
DEFAULT_PERIOD = "30"
SETTLE = timedelta(days=2)
MIN_SAMPLE = 3
TOP = 5
WEAKEST = 3
WEAKEST_FROM = 8          # "least engaging" only makes sense once there are enough posts to compare
WEEKS = 12
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TYPE_NAMES = {"tip": "Tips", "awareness": "Awareness posts", "listing": "Listings", "promotion": "Promotions",
              "video": "Videos"}
LANGUAGE_NAMES = {"en": "English posters", "ar": "Arabic posters"}


# --- reading the data -------------------------------------------------------------------------------

def _count(value) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isascii() and text.isdigit() else None


def _time(value) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when).astimezone(UAE)


def local_time(value) -> datetime | None:
    """A stored time (ISO text) as a UAE-time datetime, or None if it isn't one."""
    return _time(value)


def _title(item: dict, row: dict) -> str:
    copy = given if isinstance(given := item.get("copy_override"), dict) else {}
    text = copy.get("headline") or item.get("title") or item.get("topic")
    if not text:
        lines = str(row.get("caption") or "").strip().splitlines()
        text = lines[0] if lines else ""
    return str(text or row.get("id") or "Untitled post")[:90]


def posts(rows: list[dict], queue: list[dict], leads_list: list[dict], now: datetime) -> list[dict]:
    """One record per live post in the log (a post taken down with Undo is not a post that performed)."""
    items = {i.get("id"): i for i in queue}
    brought: dict[str, dict] = {}
    for lead in leads_list:
        if lead.get("post_id"):
            entry = brought.setdefault(lead["post_id"], {"leads": 0, "won": 0})
            entry["leads"] += 1
            entry["won"] += lead.get("stage") == "won"
    out = []
    for row in rows:
        when = _time(row.get("timestamp_utc"))
        if row.get("deleted_at") or when is None:
            continue
        item = items.get(row.get("id")) or {}
        likes, comments, shares = (_count(row.get(key)) for key in ("likes", "comments", "shares"))
        engagement = (likes + comments + shares
                      if likes is not None and comments is not None and shares is not None else None)
        measured = engagement is not None
        # The language the poster was really drawn in (logged since looks are recorded); before that, only a
        # language saved on the post itself is known.
        language = next((lang for lang in (row.get("poster_language"), item.get("poster_language"))
                         if lang in LANGUAGE_NAMES), None)
        kind = row.get("type") or item.get("type") or ""
        template = row.get("poster_template") or ""
        counted = brought.get(row.get("id") or "", {"leads": 0, "won": 0})
        out.append({
            "id": row.get("id") or "", "type": kind, "at": when,
            "layout": f"{'listing' if kind == 'listing' else 'text'}:{template}" if template else None,
            "theme": row.get("poster_theme") or None, "font": row.get("poster_font") or None,
            "title": _title(item, row), "fb_post_id": row.get("fb_post_id") or "",
            "when_text": f"{when:%a} {when.day} {when:%b} {when.year if when.year != now.year else ''} {when:%H:%M}"
                         .replace("  ", " "),
            "poster": Path(row.get("poster_path") or "").name, "language": language,
            "measured": measured, "likes": likes, "comments": comments, "shares": shares,
            "engagement": engagement,
            "settling": now - when < SETTLE, "leads": counted["leads"], "won": counted["won"],
        })
    return out


def _comparable(group: list[dict]) -> list[dict]:
    return [p for p in group if p["measured"] and not p["settling"]]


def _fmt(value: float | None) -> str:
    return "–" if value is None else f"{round(value, 1):g}"


def _plural(n: int, word: str = "post") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# --- grouping ---------------------------------------------------------------------------------------

def _row(key: str, label: str, group: list[dict]) -> dict:
    comparable = _comparable(group)
    avg = sum(p["engagement"] for p in comparable) / len(comparable) if comparable else None
    return {"key": key, "label": label, "posts": len(group), "n": len(comparable), "avg": avg,
            "avg_text": _fmt(avg), "leads": sum(p["leads"] for p in group), "best": False, "pct": 0}


def _finish(rows: list[dict]) -> list[dict]:
    """Bar widths, and a 'best so far' mark on the single top group once at least two groups have enough posts."""
    biggest = max((r["avg"] for r in rows if r["avg"]), default=0)
    for r in rows:
        r["pct"] = max(3, round(100 * r["avg"] / biggest)) if r["avg"] and biggest else 0
    qualified = [r for r in rows if r["n"] >= MIN_SAMPLE]
    if len(qualified) >= 2:
        top = max(r["avg"] for r in qualified)
        winners = [r for r in qualified if r["avg"] == top]
        if len(winners) == 1:
            winners[0]["best"] = True
    return rows


def by_type(group: list[dict]) -> list[dict]:
    rows = [_row(kind, TYPE_NAMES.get(kind, kind.title()), [p for p in group if p["type"] == kind])
            for kind in (*TYPE_NAMES, *sorted({p["type"] for p in group} - set(TYPE_NAMES)))]
    return _finish([r for r in rows if r["posts"]])


def by_weekday(group: list[dict]) -> list[dict]:
    return _finish([_row(str(day), name, [p for p in group if p["at"].weekday() == day])
                    for day, name in enumerate(WEEKDAYS)])


def by_hour(group: list[dict]) -> list[dict]:
    """One row for each hour of the day that posts actually went out in."""
    hours = sorted({p["at"].hour for p in group})
    return _finish([_row(str(h), f"{h:02d}:00", [p for p in group if p["at"].hour == h]) for h in hours])


def by_language(group: list[dict]) -> list[dict]:
    """Poster language, only when at least one Arabic poster went out (before that there is nothing to compare)."""
    if not any(p["language"] == "ar" for p in group):
        return []
    rows = [_row(code, name, [p for p in group if p["language"] == code]) for code, name in LANGUAGE_NAMES.items()]
    return _finish([r for r in rows if r["posts"]])


def _short(label: str) -> str:
    """A style's name without its description: "Glass (frosted panel, rich gradient - default)" gives "Glass"."""
    return label.split(" (")[0]


def layout_name(key: str) -> str:
    """A layout's name: "text:editorial" gives "Editorial", "listing:frame" gives "Frame"."""
    kind, _, template = key.partition(":")
    table = poster_generator.LISTING_TEMPLATES if kind == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    return _short(table[template]) if template in table else template.replace("_", " ").title()


def theme_name(key: str) -> str:
    theme = poster_generator.THEMES.get(key)
    return _short(theme["label"]) if theme else key.replace("_", " ").title()


def font_name(key: str) -> str:
    font = poster_generator.FONT_PAIRS.get(key)
    return _short(font["label"]) if font else key.replace("_", " ").title()


def _by_look(group: list[dict], field: str, name) -> list[dict]:
    """One row per layout / colour theme / font, most used first - only once posts have gone out in at least two
    different ones (before that there is nothing to compare). Posts with no recorded look are left out."""
    used = [p[field] for p in group if p[field]]
    if len(set(used)) < 2:
        return []
    order = sorted(set(used), key=lambda key: (-used.count(key), name(key)))
    return _finish([_row(key, name(key), [p for p in group if p[field] == key]) for key in order])


# Looks are compared like with like: a listing and a tip don't earn the same way, so a layout, colour or font used
# mostly on listings would look better than it is. Tips, awareness posts and promotions (the text posters) are compared
# by layout, colour theme and font; listings only with each other, by layout.

def _text_posters(group: list[dict]) -> list[dict]:
    return [p for p in group if p["type"] not in ("listing", "video")]


def by_layout(group: list[dict]) -> list[dict]:
    return _by_look(_text_posters(group), "layout", layout_name)


def by_listing_layout(group: list[dict]) -> list[dict]:
    return _by_look([p for p in group if p["type"] == "listing"], "layout", layout_name)


def by_theme(group: list[dict]) -> list[dict]:
    return _by_look(_text_posters(group), "theme", theme_name)


def by_font(group: list[dict]) -> list[dict]:
    return _by_look(_text_posters(group), "font", font_name)


def weekly(group: list[dict], now: datetime) -> list[dict]:
    """Posts and engagement per week (weeks start on Monday), from the first week with a post to this one."""
    this_monday = now.date() - timedelta(days=now.weekday())
    starts = [this_monday - timedelta(weeks=k) for k in range(WEEKS - 1, -1, -1)]
    buckets: dict = {start: [] for start in starts}
    for p in group:
        day = p["at"].date()
        start = day - timedelta(days=day.weekday())
        if start in buckets:
            buckets[start].append(p)
    rows = [{"label": f"{start:%a} {start.day} {start:%b}", "current": start == this_monday, "posts": len(found),
             "engagement": sum(p["engagement"] for p in found if p["measured"]),
             "unmeasured": sum(1 for p in found if not p["measured"])} for start, found in buckets.items()]
    while rows and not rows[0]["posts"]:
        rows.pop(0)
    biggest = max((r["engagement"] for r in rows), default=0)
    for r in rows:
        r["pct"] = max(3, round(100 * r["engagement"] / biggest)) if r["engagement"] and biggest else 0
    return rows


# --- what stands out --------------------------------------------------------------------------------

def _sentence(rows: list[dict], name) -> str | None:
    """Best against worst among the groups with enough posts, in one honest sentence (None if nothing to say).
    `name(row)` is the group as a phrase that reads mid-sentence ("tips", "posts on Thursdays")."""
    qualified = [r for r in rows if r["n"] >= MIN_SAMPLE]
    if len(qualified) < 2:
        return None
    best, worst = max(qualified, key=lambda r: r["avg"]), min(qualified, key=lambda r: r["avg"])
    if best["avg"] == worst["avg"]:
        return None
    text = (f"{name(best)} average {best['avg_text']} ({_plural(best['n'])}), against {worst['avg_text']} for "
            f"{name(worst)} ({_plural(worst['n'])}).")
    return text[0].upper() + text[1:]


def insights(kinds: list[dict], days: list[dict], hours: list[dict], languages: list[dict]) -> list[str]:
    found = [
        _sentence(kinds, lambda r: r["label"].lower()),
        _sentence(days, lambda r: f"posts on {r['label']}s"),
        _sentence(hours, lambda r: f"posts at {r['label']}"),
        _sentence(languages, lambda r: f"posts with {r['label']}"),
    ]
    return [line for line in found if line]


def look_insights(layouts: list[dict], listing_layouts: list[dict], themes: list[dict], fonts: list[dict]) -> list[str]:
    found = [
        _sentence(layouts, lambda r: f"posters with the {r['label']} layout"),
        _sentence(listing_layouts, lambda r: f"listings with the {r['label']} layout"),
        _sentence(themes, lambda r: f"posters in {r['label']}"),
        _sentence(fonts, lambda r: f"posters set in {r['label']}"),
    ]
    return [line for line in found if line]


# --- comparing with the period before -----------------------------------------------------------------

def _between(items: list, start: datetime | None, end: datetime, when) -> list:
    return [item for item in items if (at := when(item)) is not None and (start is None or at >= start) and at < end]


def kpi_deltas(rows: list[dict], queue: list[dict], leads_list: list[dict], days: int | None,
               now: datetime) -> dict | None:
    """Posts, engagement, new leads and leads won for the current period against the one right before it (same
    length), for a KPI card's trend pill. None for "all time" - there is no previous all-time span to compare with."""
    if not days:
        return None
    everyone = posts(rows, queue, leads_list, now)
    current_start = now - timedelta(days=days)
    previous_start = current_start - timedelta(days=days)
    current_posts = _between(everyone, current_start, now, lambda p: p["at"])
    previous_posts = _between(everyone, previous_start, current_start, lambda p: p["at"])
    current_leads = _between(leads_list, current_start, now, lambda lead: _time(lead.get("created_at")))
    previous_leads = _between(leads_list, previous_start, current_start, lambda lead: _time(lead.get("created_at")))

    def engagement_of(group: list[dict]) -> int:
        return sum(p["engagement"] for p in group if p["measured"])

    def won_of(group: list[dict]) -> int:
        return sum(1 for lead in group if lead.get("stage") == "won")
    return {"posts": (len(current_posts), len(previous_posts)),
            "engagement": (engagement_of(current_posts), engagement_of(previous_posts)),
            "leads": (len(current_leads), len(previous_leads)),
            "won": (won_of(current_leads), won_of(previous_leads))}


# --- the whole report -------------------------------------------------------------------------------

def _since(days: int | None, now: datetime) -> datetime | None:
    return now - timedelta(days=days) if days else None


def report(rows: list[dict], queue: list[dict], leads_list: list[dict], *, days: int | None, now: datetime) -> dict:
    everyone = posts(rows, queue, leads_list, now)
    since = _since(days, now)
    group = [p for p in everyone if since is None or p["at"] >= since]
    comparable = _comparable(group)
    measured = [p for p in group if p["measured"]]

    kinds, weekdays, hours = by_type(group), by_weekday(group), by_hour(group)
    languages = by_language(group)
    layouts, listing_layouts = by_layout(group), by_listing_layout(group)
    themes, fonts = by_theme(group), by_font(group)
    ranked = sorted(comparable, key=lambda p: (-p["engagement"], -p["leads"], -p["at"].timestamp()))
    weakest = []
    if len(comparable) >= WEAKEST_FROM:
        chosen = {p["id"] for p in ranked[:TOP]}
        weakest = [p for p in sorted(comparable, key=lambda p: (p["engagement"], p["at"].timestamp()))
                   if p["id"] not in chosen][:WEAKEST]

    in_period = [lead for lead in leads_list
                 if since is None or ((when := _time(lead.get("created_at"))) is not None and when >= since)]
    sources = leads_module.by_source(in_period)
    top_source = max((s["total"] for s in sources), default=0)
    weeks = weekly(group, now)
    return {
        "posts": len(group), "all_posts": len(everyone), "measured": len(measured),
        "unmeasured": len(group) - len(measured),
        "settling": sum(1 for p in measured if p["settling"]), "comparable": len(comparable),
        "likes": sum(p["likes"] for p in measured), "comments": sum(p["comments"] for p in measured),
        "shares": sum(p["shares"] for p in measured), "engagement": sum(p["engagement"] for p in measured),
        "average": _fmt(sum(p["engagement"] for p in comparable) / len(comparable) if comparable else None),
        "kinds": kinds, "weekdays": weekdays, "hours": hours, "languages": languages,
        "weeks": weeks, "weeks_chart": charts.bar_chart([(w["label"], w["engagement"]) for w in weeks]),
        "top": ranked[:TOP], "weakest": weakest,
        "insights": insights(kinds, weekdays, hours, languages),
        "looks": {"layouts": layouts, "listing_layouts": listing_layouts, "themes": themes, "fonts": fonts,
                  "insights": look_insights(layouts, listing_layouts, themes, fonts),
                  "recorded": sum(1 for p in group if p["layout"])},
        "leads": {"total": len(in_period), "from_posts": sum(1 for lead in in_period if lead.get("post_id")),
                  "won": sum(1 for lead in in_period if lead.get("stage") == "won"),
                  "sources": [{**s, "pct": max(4, round(100 * s["total"] / top_source))} for s in sources]},
        "min_sample": MIN_SAMPLE, "settle_days": SETTLE.days,
    }


# --- when the numbers were last fetched -------------------------------------------------------------

def record_refresh(updated: int) -> None:
    """Remember that engagement was just fetched (for the 'updated 3 hours ago' line)."""
    store.atomic_write(config.METRICS_PATH, json.dumps({"at": store.now_iso(), "updated": updated}))


def last_refresh() -> str | None:
    try:
        data = json.loads(config.METRICS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    at = data.get("at") if isinstance(data, dict) else None
    return at if isinstance(at, str) and _time(at) is not None else None
