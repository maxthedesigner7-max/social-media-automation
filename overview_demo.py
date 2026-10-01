"""Sample data for previewing the Overview: about 190 days of posting, leads moving through the pipeline, and a few
Facebook inbox items, so the charts, trends and lists can be judged before there is any real history.

It is built in memory and never written anywhere: nothing touches the queue, the log, the leads or the inbox. It is
deterministic (the same day gives the same sample), its people are invented, and it gives no lead a phone number, so
no WhatsApp button in the preview can ever point at a real person. The page says "sample data" wherever it is used.
"""
from __future__ import annotations

import copy
import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import leads as leads_module
import overview
from schedule import UAE

HISTORY_DAYS = 190          # long enough that even the 90-day view has a full previous period to compare with
SEED = 20260922

TIP_TOPICS = [
    "Five things to check before signing a rental contract", "How to read an Ejari registration",
    "What a security deposit really covers", "Questions to ask before renting a furnished flat",
    "Why cheque schedules matter more than the rent figure", "How to document the state of a flat on day one",
    "What maintenance is the landlord's job", "Sharing a flat: who signs the contract",
    "Renewal notices: the dates that matter", "Reading a tenancy contract clause by clause",
    "What to photograph before you move in", "How utility connections work in Ajman",
    "Short lease or long lease: which suits you", "Negotiating rent at renewal time",
    "Moving out: getting your deposit back", "What a property manager does for landlords",
    "How to keep a rental flat in good condition", "Choosing between a studio and a one-bedroom",
    "What service charges pay for", "Registering a tenancy contract step by step",
    "Viewing checklist: the ten minute inspection", "Family or bachelor: how buildings decide",
    "Parking: what to confirm before you sign", "Air conditioning bills in summer: what to expect",
    "Handing over keys: what to sign", "Insurance for tenants: is it worth it",
    "Ramadan viewings: the best times", "Working from home: what to look for in a flat",
    "Furnished or unfurnished: the real cost", "Ten questions for any landlord",
]
AWARENESS_TOPICS = [
    "Why professionally managed buildings hold their value", "What makes Ajman a practical base for commuters",
    "How WhatsApp made viewings faster", "Why maintenance response time matters",
    "The difference between an agent and a property manager", "How online rent payments are changing things",
    "Why documentation protects landlords and tenants", "Living near the Corniche: what to expect",
    "Al Rashidiya: a neighbourhood guide", "Al Nuaimiya: a neighbourhood guide",
    "Why a clear contract saves arguments", "How we handle a maintenance request",
]
LISTING_TITLES = [
    "Bright 1BR in Al Rashidiya", "Studio near the Corniche", "2BR family flat in Al Nuaimiya",
    "Spacious 3BR with parking", "Furnished studio in Ajman One", "1BR with sea view",
]
PROMOTION_TITLES = ["Zero commission this month", "Free viewing weekend", "Landlords: free valuation"]
NAMES = [
    "Ahmed Al Mansoori", "Fatima Noor", "Omar Khalid", "Layla Hassan", "Yousef Rahman", "Mariam Saeed",
    "Khalid Al Nuaimi", "Sara Ibrahim", "Hamad Al Shamsi", "Noura Ali", "Rashid Karim", "Aisha Farooq",
    "Tariq Mahmoud", "Huda Salem", "Jassim Al Ketbi", "Reem Nasser", "Faisal Anwar", "Dana Youssef",
    "Imran Sheikh", "Priya Nair", "Daniel Roberts", "Elena Petrova", "Mohammed Zaki", "Amira Tarek",
    "Bilal Qureshi", "Zainab Rauf", "Hassan Ali", "Nadia Kareem", "Sultan Al Ali", "Maha Abdullah",
]
SOURCE_WEIGHTS = {"facebook_post": 34, "facebook_message": 14, "whatsapp": 20, "portal": 10, "call": 8,
                  "website": 6, "referral": 5, "walk_in": 3}
TYPE_WEIGHTS = {"tip": 55, "awareness": 25, "listing": 14, "promotion": 6}
TYPE_BASE = {"tip": 15, "awareness": 10, "listing": 24, "promotion": 30}
WEEKDAY_FACTOR = (1.0, 0.95, 1.05, 1.28, 0.8, 0.9, 1.1)          # Monday first: Thursday does best in the sample
HOUR_FACTOR = {11: 0.85, 16: 1.2}


def _pick(rng: random.Random, weights: dict):
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


def _iso(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


class _Titles:
    """Hands out the sample titles, each kind in turn, adding a number when a title has to be used again."""

    def __init__(self, rng: random.Random):
        self.pools = {"tip": TIP_TOPICS, "awareness": AWARENESS_TOPICS, "listing": LISTING_TITLES,
                      "promotion": PROMOTION_TITLES}
        self.order = {k: rng.sample(v, len(v)) for k, v in self.pools.items()}
        self.used = {k: 0 for k in self.pools}

    def next(self, kind: str) -> str:
        pool, n = self.order[kind], self.used[kind]
        self.used[kind] += 1
        title = pool[n % len(pool)]
        return title if n < len(pool) else f"{title} ({n // len(pool) + 1})"


def _posts(rng: random.Random, now: datetime, poster_names: list[str]) -> tuple[list[dict], list[dict]]:
    """(queue items, log rows) for about 190 days of posts, two a day on most days, getting better over time."""
    titles, queue, rows = _Titles(rng), [], []
    number = 0
    for age in range(HISTORY_DAYS, -1, -1):
        day = (now - timedelta(days=age)).replace(hour=0, minute=0, second=0, microsecond=0)
        for hour, chance in ((11, 0.93), (16, 0.85)):
            when = day.replace(hour=hour, minute=rng.randint(0, 4))
            if when > now or rng.random() > chance:
                continue
            number += 1
            kind = _pick(rng, TYPE_WEIGHTS)
            trend = 0.4 + 1.1 * (1 - age / HISTORY_DAYS)                    # posts do better and better over time
            score = (TYPE_BASE[kind] * WEEKDAY_FACTOR[when.weekday()] * HOUR_FACTOR[hour] * trend
                     * rng.lognormvariate(0, 0.25))
            total = max(0, round(score))
            likes, comments = round(total * 0.72), round(total * 0.18)
            fresh = (now - when) < timedelta(hours=20)           # too new for its numbers to have been fetched
            item_id = f"demo-post-{number:03d}"
            title = titles.next(kind)
            poster = poster_names[number % len(poster_names)] if poster_names else ""
            queue.append({"id": item_id, "type": kind, "status": "posted", "topic": title, "title": title,
                          "copy_override": {"headline": title, "body": "", "caption": "Sample", "hashtags": []}})
            rows.append({"timestamp_utc": _iso(when), "id": item_id, "type": kind, "fb_post_id": f"sample_{number}",
                         "ig_post_id": "", "poster_path": poster, "caption": title,
                         "likes": "" if fresh else likes, "comments": "" if fresh else comments,
                         "shares": "" if fresh else max(0, total - likes - comments), "deleted_at": ""})
    return queue, rows


def _pending(rng: random.Random, now: datetime, real_queue: list[dict]) -> list[dict]:
    """Up to twelve of your real pending posts (as they are now), with three given a time, plus a failed sample post."""
    pending = [copy.deepcopy(i) for i in real_queue if i.get("status") == "pending"][:12]
    if not pending:
        pending = [{"id": f"demo-next-{n}", "type": "tip", "status": "pending", "topic": t,
                    "copy_override": {"headline": t, "body": "", "caption": "Sample", "hashtags": []}}
                   for n, t in enumerate(rng.sample(TIP_TOPICS, 8), start=1)]
    later = now.replace(hour=18, minute=0, second=0, microsecond=0)
    for offset, item in zip((1, 2, 4), pending[1:4], strict=False):
        item["scheduled_for"] = (later + timedelta(days=offset)).isoformat(timespec="minutes")
    pending.append({"id": "demo-failed-1", "type": "tip", "status": "failed", "topic": "A post that couldn't go out",
                    "attempts": 3, "last_error": "Sample failure (this is not real)."})
    return pending


def _leads(rng: random.Random, now: datetime, rows: list[dict]) -> list[dict]:
    """About 130 invented leads over the same 190 days, more of them lately, moving through the pipeline."""
    today = now.date()
    published = [(datetime.fromisoformat(r["timestamp_utc"]), r["id"]) for r in rows]
    out = []
    for n in range(130):
        age = int(HISTORY_DAYS * (1 - rng.random() ** 0.6))                # skewed towards recent days
        created = now - timedelta(days=age, hours=rng.randint(0, 9), minutes=rng.randint(0, 59))
        source = _pick(rng, SOURCE_WEIGHTS)
        if age < 3:
            final = rng.choices(["new", "contacted"], weights=[65, 35])[0]
        elif age < 10:
            final = rng.choices(["new", "contacted", "viewing", "negotiating", "lost", "won"],
                                weights=[25, 40, 20, 8, 5, 2])[0]
        else:
            final = rng.choices(["new", "contacted", "viewing", "negotiating", "lost", "won"],
                                weights=[20, 24, 12, 8, 20, 16])[0]
        path = list(leads_module.OPEN_STAGES)
        route = path[:path.index(final) + 1] if final in path else path[:rng.randint(1, 4)] + [final]
        history = [{"at": _iso(created), "kind": "created",
                    "text": f"Added from {leads_module.SOURCES[source]}"}]
        span = max((now - created).total_seconds(), 60)
        for step, (before, after) in enumerate(zip(route, route[1:], strict=False), start=1):
            when = created + timedelta(seconds=span * step / (len(route) + 0.5) * rng.uniform(0.6, 1.0))
            text = f"{leads_module.STAGES[before]} to {leads_module.STAGES[after]}"
            if after == "lost":
                text += f": {rng.choice(leads_module.LOST_REASONS)}"
            history.append({"at": _iso(min(when, now)), "kind": "stage", "text": text})
            if after in ("contacted", "viewing") and rng.random() < 0.6:
                history.append({"at": _iso(min(when + timedelta(minutes=5), now)),
                                "kind": rng.choice(["call", "whatsapp"]) if after == "contacted" else "viewing",
                                "text": "Sample note"})
        lead = {"id": f"lsample{n:03d}", "name": NAMES[n % len(NAMES)], "phone": "", "email": "",
                "language": rng.choice(["en", "en", "ar", ""]), "source": source,
                "interest": _pick(rng, {"rent": 70, "buy": 15, "owner": 10, "other": 5}), "post_id": "",
                "details": "", "follow_up": "", "consent": False, "stage": final, "lost_reason": "",
                "created_at": _iso(created), "updated_at": history[-1]["at"], "history": history}
        if final == "lost":
            lead["lost_reason"] = history[-1]["text"].split(": ", 1)[-1]
        if source == "facebook_post":
            recent = [pid for when, pid in published if timedelta(0) <= created - when <= timedelta(days=6)]
            if recent:                                          # credited to a post from the days just before
                lead["post_id"] = rng.choice(recent)
        if final in leads_module.OPEN_STAGES and rng.random() < 0.45:
            roll = rng.random()
            offset = -rng.randint(1, 5) if roll < 0.25 else 0 if roll < 0.45 else rng.randint(1, 6)
            lead["follow_up"] = (today + timedelta(days=offset)).isoformat()
        out.append(lead)
    return out


def _inbox(rng: random.Random, now: datetime) -> list[dict]:
    def item(kind, name, text, hours, status="new", details=False):
        when = _iso(now - timedelta(hours=hours))
        return {"id": f"f{rng.randrange(16 ** 8):08x}", "kind": kind, "ext_id": f"s{hours}{kind}", "at": when,
                "received_at": when, "from_id": "0", "from_name": name, "text": text, "fb_post_id": "",
                "post_item": "", "fields": {}, "needs_details": details, "status": status, "lead_id": ""}
    return [
        item("message", "Hamad Al Shamsi", "Is the studio still available?", 0.4),
        item("comment", "Mariam Saeed", "What is the price for a year?", 1.5),
        item("leadform", "", "", 2.5, details=True),
        item("comment", "Yousef Rahman", "Thanks for the tips!", 6),
        item("message", "Noura Ali", "Can I view it tomorrow?", 9),
        item("comment", "Rashid Karim", "Do you manage buildings in Al Jurf?", 20),
        item("comment", "Dana Youssef", "Great post", 30, status="dismissed"),
        item("message", "Bilal Qureshi", "Looking for a 2BR", 50, status="added"),
    ]


def sample_inputs(now: datetime, days: int, real_queue: list[dict], renders: dict[str, str],
                  poster_exists: Callable[[str], bool], setup: list[dict]) -> overview.Inputs:
    """A full `overview.Inputs` made of invented history plus (unchanged) copies of your real pending posts."""
    rng = random.Random(SEED)
    now = now.astimezone(UAE)
    poster_names = sorted({name for name in renders.values() if poster_exists(name)})
    posted, rows = _posts(rng, now, poster_names)
    pending = _pending(rng, now, real_queue)
    shown = dict(renders)
    shown.update({row["id"]: row["poster_path"] for row in rows if row["poster_path"]})
    return overview.Inputs(
        now=now, days=days, queue=posted + pending, log_rows=rows, leads=_leads(rng, now, rows),
        inbox=_inbox(rng, now), setup=setup, renders=shown, poster_exists=lambda name: name in shown.values()
        or poster_exists(name), sample=True)
