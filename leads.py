"""The marketing CRM: people who enquire, where they came from, and where they are in the pipeline.

A lead is one person interested in renting, buying, or letting us manage their property. Each has a source
(Facebook, WhatsApp, a portal, a call...), optionally the post that brought them in, a pipeline stage, an
optional follow-up date, and a history of what was done. This module is the whole data layer: validation,
storage, the pipeline rules and the counts the dashboard shows. It never contacts anyone.

Capture is manual, CSV import, or from the Facebook inbox (fb_inbox.py: comments, Messenger messages and lead
forms that a person chooses to add). Data lives in content/leads.json, which is git-ignored because it holds names,
phone numbers and emails.
"""
from __future__ import annotations

import json
import re
import secrets
import statistics
from datetime import date, datetime
from urllib.parse import quote

import config
import store

STAGES = {"new": "New", "contacted": "Contacted", "viewing": "Viewing", "negotiating": "Negotiating",
          "won": "Won", "lost": "Lost"}
OPEN_STAGES = ("new", "contacted", "viewing", "negotiating")  # the order a lead moves in
SOURCES = {
    "facebook_post": "Facebook post", "facebook_message": "Facebook message",
    "facebook_lead_form": "Facebook lead form", "instagram": "Instagram", "whatsapp": "WhatsApp",
    "website": "Website", "portal": "Property portal", "call": "Phone call", "walk_in": "Walk-in",
    "referral": "Referral", "other": "Other",
}
INTERESTS = {"rent": "Wants to rent", "buy": "Wants to buy", "owner": "Owner: let or manage my property",
             "other": "Something else"}
LANGUAGES = {"": "Not sure", "en": "English", "ar": "Arabic", "other": "Other"}
NOTE_KINDS = {"note": "Note", "call": "Phone call", "whatsapp": "WhatsApp", "email": "Email", "viewing": "Viewing"}
CONTACT_KINDS = ("call", "whatsapp", "email", "viewing")  # things that count as being in touch
LOST_REASONS = ("No response", "Chose another agency", "Budget too low", "No longer looking", "Other")

MAX_LEADS = 5000
MAX_HISTORY = 100      # events kept per lead; the oldest go first
MAX_IMPORT_ROWS = 500
NAME_MAX = 80
DETAILS_MAX = 500
NOTE_MAX = 1000

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # everything except tab and newline
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_UNSET = object()


class LeadsError(store.QueueError):
    """content/leads.json is unreadable (shown on the dashboard's error page)."""


class NoSuchLead(LookupError):
    """A lead id that isn't in the list (deleted in another tab, or a made-up URL)."""


class DuplicateLead(ValueError):
    """The phone number or email address already belongs to another lead."""

    def __init__(self, lead: dict, field: str = "phone number"):
        self.name = lead.get("name") or "Someone"
        self.lead_id = lead["id"]
        super().__init__(f"{self.name} is already in your leads with that {field}.")


# --- storage ----------------------------------------------------------------------------------------

def _read() -> dict:
    try:
        with open(config.LEADS_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"leads": []}
    except (json.JSONDecodeError, OSError) as e:
        raise LeadsError(f"{config.LEADS_PATH.name} is not valid JSON ({e}). Fix or delete the file.") from e
    if not isinstance(data, dict):
        raise LeadsError(f"{config.LEADS_PATH.name} is not valid JSON: expected an object at the top level.")
    leads = [lead for lead in data.get("leads", []) if isinstance(lead, dict)
             and store.ID_PATTERN.match(str(lead.get("id", "")))]
    return {"leads": leads}


def _write(data: dict) -> None:
    store.atomic_write(config.LEADS_PATH, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def load() -> list[dict]:
    return _read()["leads"]


def get(lead_id: str) -> dict:
    lead = next((lead for lead in load() if lead["id"] == lead_id), None)
    if lead is None:
        raise NoSuchLead(lead_id)
    return lead


def today() -> date:
    """Today in this computer's own time zone (follow-ups are dates, not moments)."""
    return datetime.now().astimezone().date()


# --- validation -------------------------------------------------------------------------------------

def normalize_phone(text) -> str:
    """"" for none, else +<country code><number>. UAE style is understood: 055..., 55..., 00971..., +971 55 ..."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    if re.search(r"[^\W\d_]", raw):  # a letter anywhere ("ext 5", "call me"): not a number to guess at
        raise ValueError("That phone number doesn't look right. Use the country code, like +971 55 123 4567.")
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) == 10:   # 05x xxx xxxx: a UAE mobile written locally
        digits = "971" + digits[1:]
    elif len(digits) == 9 and digits.startswith("5"):    # 5x xxx xxxx: the same without the leading 0
        digits = "971" + digits
    number = "+" + digits
    if not _E164.match(number):
        raise ValueError("That phone number doesn't look right. Use the country code, like +971 55 123 4567.")
    return number


def clean_email(text) -> str:
    email = str(text or "").strip().lower()
    if not email:
        return ""
    if len(email) > 120 or not _EMAIL.match(email):
        raise ValueError("That email address doesn't look right.")
    return email


def parse_date(text) -> str:
    """"" for none, else the date as YYYY-MM-DD."""
    text = str(text or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError("Use a real date for the follow-up (year-month-day).") from None


def _single_line(text) -> str:
    return " ".join(_CONTROL.sub(" ", str(text or "")).replace("\n", " ").split())


def _multiline(text, limit: int, what: str) -> str:
    unified = _CONTROL.sub("", str(text or "").replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in unified.split("\n"))).strip()
    if len(cleaned) > limit:
        raise ValueError(f"Keep the {what} to {limit} characters or fewer.")
    return cleaned


def _choice(value, allowed, default: str, what: str) -> str:
    value = str(value if value is not None else "").strip()
    if not value:
        return default
    if value not in allowed:
        raise ValueError(f"Choose one of the {what} options.")
    return value


def _truthy(value) -> bool:
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def clean_fields(fields: dict) -> dict:
    """Validate the editable fields of a lead. Raises ValueError with a message meant for the person typing."""
    name = _single_line(fields.get("name"))
    if not name:
        raise ValueError("Give the lead a name.")
    if len(name) > NAME_MAX:
        raise ValueError(f"Keep the name to {NAME_MAX} characters or fewer.")
    post_id = str(fields.get("post_id") or "").strip()
    if post_id and not store.ID_PATTERN.match(post_id):
        raise ValueError("That post isn't valid.")
    return {
        "name": name,
        "phone": normalize_phone(fields.get("phone")),
        "email": clean_email(fields.get("email")),
        "language": _choice(fields.get("language"), LANGUAGES, "", "language"),
        "source": _choice(fields.get("source"), SOURCES, "other", "source"),
        "interest": _choice(fields.get("interest"), INTERESTS, "rent", "interest"),
        "post_id": post_id,
        "details": _multiline(fields.get("details"), DETAILS_MAX, "details"),
        "follow_up": parse_date(fields.get("follow_up")),
        "consent": _truthy(fields.get("consent")),
    }


def _event(kind: str, text: str, at: str | None = None) -> dict:
    return {"at": at or store.now_iso(), "kind": kind, "text": text}


def _push(lead: dict, kind: str, text: str) -> None:
    lead["history"] = (lead.get("history") or []) + [_event(kind, text)]
    lead["history"] = lead["history"][-MAX_HISTORY:]
    lead["updated_at"] = store.now_iso()


# --- adding and importing ---------------------------------------------------------------------------

def _refuse_duplicate(data: dict, clean: dict, own_id: str | None = None) -> None:
    """A phone number or email that already belongs to another lead is the same person: raise DuplicateLead."""
    for field, label in (("phone", "phone number"), ("email", "email address")):
        if clean[field]:
            same = next((o for o in data["leads"] if o["id"] != own_id and o.get(field) == clean[field]), None)
            if same is not None:
                raise DuplicateLead(same, label)


def _append(data: dict, fields: dict, now: str) -> dict:
    """Validate and add one lead to `data` (the caller holds the lock and writes). Raises ValueError."""
    if len(data["leads"]) >= MAX_LEADS:
        raise ValueError(f"You can keep up to {MAX_LEADS} leads.")
    clean = clean_fields(fields)
    _refuse_duplicate(data, clean)
    stage = str(fields.get("stage") or "new").strip()
    if stage not in STAGES:
        raise ValueError("Choose one of the stage options.")
    lead = {"id": "l" + secrets.token_hex(4), **clean, "stage": stage, "lost_reason": "", "created_at": now,
            "updated_at": now, "history": [_event("created", f"Added from {SOURCES[clean['source']]}", now)]}
    if stage in ("won", "lost"):
        lead["follow_up"] = ""
        if stage == "lost":
            lead["lost_reason"] = "Other"
    data["leads"].append(lead)
    return lead


def add_lead(fields: dict, now: str | None = None) -> dict:
    with store.file_lock():
        data = _read()
        lead = _append(data, fields, now or store.now_iso())
        _write(data)
        return lead


_ALIASES = {"follow_up": ("follow_up", "follow-up", "followup", "follow up"),
            "post_id": ("post_id", "post", "post id")}

# Meta's lead-form download (Leads Center, or a form's "Download leads") names its columns differently, writes phone
# numbers as "p:+971...", and adds ids and ad names; the answers to your own questions arrive as extra columns.
META_MARKERS = {"full_name", "phone_number", "form_id", "form_name"}
_META_SKIP = {"id", "created_time", "ad_id", "ad_name", "adset_id", "adset_name", "campaign_id", "campaign_name",
              "form_id", "form_name", "is_organic", "platform", "lead_status", "inbox_url", "full_name", "first_name",
              "last_name", "phone_number", "phone", "email", "name", "source", "details"}


def _from_meta(row: dict) -> dict:
    """A row of Meta's lead-form download in this importer's terms. Any other row comes back unchanged."""
    if not META_MARKERS & set(row):
        return row
    name = row.get("name") or row.get("full_name") or " ".join(
        part for part in (row.get("first_name"), row.get("last_name")) if part)
    lines = [f"Lead form: {row['form_name']}" if row.get("form_name") else "",
             f"Ad: {row['ad_name']}" if row.get("ad_name") else ""]
    for key, value in row.items():  # the answers to your own questions
        if key not in _META_SKIP and value:
            question = key.replace("_", " ").strip().rstrip("?").capitalize()
            lines.append(f"{question}? {value}")
    details = "\n".join([row.get("details") or "", *lines]).strip()
    return {**row, "name": name, "phone": re.sub(r"^p:", "", row.get("phone") or row.get("phone_number") or ""),
            "source": row.get("source") or ("instagram" if row.get("platform") in ("ig", "instagram")
                                            else "facebook_lead_form"),
            "details": details[:DETAILS_MAX]}


def _lenient(value, options: dict, default: str) -> str:
    """Match a spreadsheet cell to an option by key or label, ignoring case. Unknown values fall back."""
    text = str(value or "").strip().casefold().replace(" ", "_")
    for key, label in options.items():
        if text in (key.casefold(), label.casefold().replace(" ", "_")):
            return key
    return default


def import_rows(rows: list[dict], now: str | None = None) -> dict:
    """Add leads from spreadsheet rows (header names lower-cased). Returns {"added": n, "skipped": [(line, why)]}.
    Line numbers count the header as line 1. Rows that are invalid, or whose phone number is already known
    (including earlier in the same file), are skipped and reported; the rest are added in one save."""
    if len(rows) > MAX_IMPORT_ROWS:
        raise ValueError(f"Import up to {MAX_IMPORT_ROWS} leads at a time.")
    now = now or store.now_iso()
    added, skipped = 0, []
    with store.file_lock():
        data = _read()
        for number, row in enumerate(rows, start=2):
            row = _from_meta({str(k).strip().lower(): v for k, v in row.items() if k})
            for key, names in _ALIASES.items():
                row[key] = next((row[n] for n in names if row.get(n)), "")
            fields = {
                **row,
                "source": _lenient(row.get("source"), SOURCES, "other"),
                "interest": _lenient(row.get("interest"), INTERESTS, "rent"),
                "language": _lenient(row.get("language"), {k: v for k, v in LANGUAGES.items() if k}, ""),
                "stage": _lenient(row.get("stage"), STAGES, "new"),
            }
            try:
                _append(data, fields, now)
            except DuplicateLead as e:
                skipped.append((number, f"already a lead: {e.name}"))
            except ValueError as e:
                skipped.append((number, str(e)))
            else:
                added += 1
        if added:
            _write(data)
    return {"added": added, "skipped": skipped}


# --- changing a lead --------------------------------------------------------------------------------

def _find(data: dict, lead_id: str) -> dict:
    lead = next((lead for lead in data["leads"] if lead["id"] == lead_id), None)
    if lead is None:
        raise NoSuchLead(lead_id)
    return lead


def update_lead(lead_id: str, fields: dict) -> dict:
    """Save the editable fields (the stage, history and lost reason are changed by their own functions)."""
    with store.file_lock():
        data = _read()
        lead = _find(data, lead_id)
        clean = clean_fields(fields)
        _refuse_duplicate(data, clean, own_id=lead_id)
        if lead.get("stage") in ("won", "lost"):
            clean["follow_up"] = ""  # a closed lead has nothing left to follow up
        changed = [key for key, value in clean.items() if lead.get(key) != value]
        if changed:
            lead.update(clean)
            _push(lead, "edit", "Details updated")
            _write(data)
        return lead


def set_stage(lead_id: str, stage: str, reason: str = "") -> dict:
    if stage not in STAGES:
        raise ValueError("Choose one of the stage options.")
    reason = str(reason or "").strip()
    if stage == "lost" and reason not in LOST_REASONS:
        raise ValueError("Say why it was lost, so you can see the pattern later.")
    with store.file_lock():
        data = _read()
        lead = _find(data, lead_id)
        before = stage_of(lead)
        if before == stage and (stage != "lost" or lead.get("lost_reason") == reason):
            return lead
        lead["stage"] = stage
        lead["lost_reason"] = reason if stage == "lost" else ""
        if stage in ("won", "lost"):
            lead["follow_up"] = ""
        text = f"{STAGES.get(before, before)} to {STAGES[stage]}"
        _push(lead, "stage", text + (f": {reason}" if stage == "lost" else ""))
        _write(data)
        return lead


def next_stage(lead: dict) -> str | None:
    """The stage after this one in the pipeline (None once closed). The last open stage leads to "won"."""
    stage = stage_of(lead)
    if stage not in OPEN_STAGES:
        return None
    index = OPEN_STAGES.index(stage) + 1
    return OPEN_STAGES[index] if index < len(OPEN_STAGES) else "won"


def advance(lead_id: str) -> dict:
    lead = get(lead_id)
    target = next_stage(lead)
    if target is None:
        raise ValueError("That lead is already closed.")
    return set_stage(lead_id, target)


def set_follow_up(lead_id: str, follow_up) -> dict:
    """A date (YYYY-MM-DD or a date), or ""/None to clear it."""
    value = follow_up.isoformat() if isinstance(follow_up, date) else parse_date(follow_up)
    with store.file_lock():
        data = _read()
        lead = _find(data, lead_id)
        if lead.get("stage") in ("won", "lost") and value:
            raise ValueError("A closed lead has no follow-up. Move it back into the pipeline first.")
        if lead.get("follow_up", "") != value:
            lead["follow_up"] = value
            _push(lead, "follow_up", f"Follow-up set for {value}" if value else "Follow-up cleared")
            _write(data)
        return lead


def add_note(lead_id: str, kind: str, text: str, follow_up=_UNSET) -> dict:
    """Log a note or a contact. Calls, WhatsApps and emails move a new lead to Contacted; a viewing moves a
    new or contacted lead to Viewing. `follow_up` (a date, "" to clear) is saved with it when given."""
    kind = str(kind or "note").strip()
    if kind not in NOTE_KINDS:
        raise ValueError("Choose what kind of note this is.")
    text = _multiline(text, NOTE_MAX, "note")
    if not text:
        raise ValueError("Write what happened.")
    date_value = _UNSET if follow_up is _UNSET else parse_date(follow_up)
    with store.file_lock():
        data = _read()
        lead = _find(data, lead_id)
        _push(lead, kind, text)
        stage = stage_of(lead)
        moved = None
        if kind in ("call", "whatsapp", "email") and stage == "new":
            moved = "contacted"
        elif kind == "viewing" and stage in ("new", "contacted"):
            moved = "viewing"
        if moved:
            lead["stage"] = moved
            _push(lead, "stage", f"{STAGES[stage]} to {STAGES[moved]}")
        if date_value is not _UNSET and lead.get("stage") in OPEN_STAGES and lead.get("follow_up", "") != date_value:
            lead["follow_up"] = date_value
            _push(lead, "follow_up", f"Follow-up set for {date_value}" if date_value else "Follow-up cleared")
        _write(data)
        return lead


def delete_lead(lead_id: str) -> str:
    """Remove a lead and everything recorded about them. Returns the name."""
    with store.file_lock():
        data = _read()
        lead = _find(data, lead_id)
        data["leads"] = [other for other in data["leads"] if other["id"] != lead_id]
        _write(data)
        return str(lead.get("name", ""))


# --- reading the pipeline ---------------------------------------------------------------------------

def stage_of(lead: dict) -> str:
    """The lead's stage; a missing or unrecognised one counts as new, so nothing falls through the cracks."""
    stage = lead.get("stage")
    return stage if stage in STAGES else "new"


def won_at(lead: dict) -> str | None:
    """When the lead was won (an ISO time), or None if it isn't won. Read from its history; a lead that was added
    already won (an import) counts from when it was added."""
    if stage_of(lead) != "won":
        return None
    suffix = f" to {STAGES['won']}"
    for event in reversed(lead.get("history") or []):
        if (isinstance(event, dict) and event.get("kind") == "stage" and event.get("at")
                and str(event.get("text", "")).endswith(suffix)):
            return event["at"]
    return lead.get("created_at") or None


def lost_at(lead: dict) -> str | None:
    """When the lead was marked lost (an ISO time), or None if it isn't lost. Mirrors won_at(): read from history,
    a lead imported already lost counts from when it was added."""
    if stage_of(lead) != "lost":
        return None
    suffix = f" to {STAGES['lost']}"
    for event in reversed(lead.get("history") or []):
        # the stored text is "X to Lost" or "X to Lost: <reason>"; either way it starts with "X to Lost".
        if (isinstance(event, dict) and event.get("kind") == "stage" and event.get("at")
                and str(event.get("text", "")).split(":", 1)[0].endswith(suffix)):
            return event["at"]
    return lead.get("created_at") or None


def is_open(lead: dict) -> bool:
    return stage_of(lead) in OPEN_STAGES


def is_due(lead: dict, on: date | None = None) -> bool:
    """An open lead whose follow-up date is today or earlier."""
    follow_up = lead.get("follow_up") or ""
    return bool(is_open(lead) and follow_up and follow_up <= (on or today()).isoformat())


def needs_attention(lead: dict, on: date | None = None) -> bool:
    """A new lead nobody has answered yet, or one whose follow-up has come round."""
    return is_open(lead) and (stage_of(lead) == "new" or is_due(lead, on))


def follow_up_state(lead: dict, on: date | None = None) -> tuple[str, str]:
    """("overdue" | "today" | "upcoming" | "", short text) for the follow-up chip."""
    follow_up = lead.get("follow_up") or ""
    if not follow_up or not is_open(lead):
        return "", ""
    try:
        days = (date.fromisoformat(follow_up) - (on or today())).days
    except ValueError:
        return "", ""
    if days < 0:
        return "overdue", f"Overdue by {-days} day{'' if days == -1 else 's'}"
    if days == 0:
        return "today", "Follow up today"
    return "upcoming", "Follow up tomorrow" if days == 1 else f"Follow up in {days} days"


def summary(leads: list[dict], on: date | None = None) -> dict:
    by_stage = {key: 0 for key in STAGES}
    new = due = attention = 0
    for lead in leads:
        by_stage[stage_of(lead)] += 1
        if is_open(lead):
            is_new, is_late = stage_of(lead) == "new", is_due(lead, on)
            new += is_new
            due += is_late
            attention += is_new or is_late
    return {"total": len(leads), "by_stage": by_stage, "open": sum(by_stage[s] for s in OPEN_STAGES),
            "new": new, "due": due, "attention": attention, "won": by_stage["won"], "lost": by_stage["lost"]}


def by_source(leads: list[dict]) -> list[dict]:
    """[{"key", "label", "total", "won"}] for every source that has leads, biggest first."""
    counts: dict[str, dict] = {}
    for lead in leads:
        source = lead.get("source")
        key = source if isinstance(source, str) and source in SOURCES else "other"
        row = counts.setdefault(key, {"key": key, "label": SOURCES[key], "total": 0, "won": 0})
        row["total"] += 1
        row["won"] += lead.get("stage") == "won"
    return sorted(counts.values(), key=lambda r: (-r["total"], r["key"] == "other", r["label"]))


def by_post(leads: list[dict]) -> list[dict]:
    """[{"post_id", "total", "won"}] for posts that brought leads, best first (attribution)."""
    counts: dict[str, dict] = {}
    for lead in leads:
        post_id = lead.get("post_id") or ""
        if post_id:
            row = counts.setdefault(post_id, {"post_id": post_id, "total": 0, "won": 0})
            row["total"] += 1
            row["won"] += lead.get("stage") == "won"
    return sorted(counts.values(), key=lambda r: (-r["total"], -r["won"], r["post_id"]))


def last_contact(lead: dict) -> str | None:
    """When we were last in touch (a call, WhatsApp, email or viewing was logged), or None."""
    times = [e.get("at") for e in lead.get("history") or [] if e.get("kind") in CONTACT_KINDS and e.get("at")]
    return max(times) if times else None


def first_contact_at(lead: dict) -> str | None:
    """When this lead was first called, messaged, emailed or had a viewing logged (an ISO time), or None."""
    times = [e.get("at") for e in lead.get("history") or [] if e.get("kind") in CONTACT_KINDS and e.get("at")]
    return min(times) if times else None


def hours_to_first_contact(lead: dict) -> float | None:
    """Hours from when this lead was added to when it was first contacted, or None if it hasn't been contacted
    yet, or the timestamps are unreadable or out of order."""
    return _hours(lead.get("created_at"), first_contact_at(lead))


def _hours(start: str | None, end: str | None) -> float | None:
    """Hours from `start` to `end` (both ISO times), or None if either is missing, unreadable, or end is before
    start (a hand-edited history, or an imported lead whose events are out of order)."""
    if not start or not end:
        return None
    try:
        span = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 3600
    except ValueError:
        return None
    return span if span >= 0 else None


def response_speed(leads: list[dict]) -> dict:
    """How quickly leads get a first reply: {"median_hours", "contacted", "waiting"}. `median_hours` is None with
    nothing to measure yet. `waiting` counts open leads with no call, WhatsApp, email or viewing logged at all - the
    ones with no first-contact time yet. A lead that was contacted but whose gap can't be worked out (a missing or
    out-of-order timestamp) counts as neither: it has been touched, so it isn't "waiting", but the number would be
    wrong, so it isn't in the median either."""
    spans, waiting = [], 0
    for lead in leads:
        contact = first_contact_at(lead)
        if contact is None:
            waiting += is_open(lead)
            continue
        span = _hours(lead.get("created_at"), contact)
        if span is not None:
            spans.append(span)
    return {"median_hours": statistics.median(spans) if spans else None, "contacted": len(spans), "waiting": waiting}


def closing_speed(leads: list[dict]) -> dict:
    """How long a lead stays open before the outcome is known: {"median_hours", "won", "lost"}, over closed leads."""
    spans, won, lost = [], 0, 0
    for lead in leads:
        stage = stage_of(lead)
        if stage not in ("won", "lost"):
            continue
        won += stage == "won"
        lost += stage == "lost"
        span = _hours(lead.get("created_at"), won_at(lead) if stage == "won" else lost_at(lead))
        if span is not None:
            spans.append(span)
    return {"median_hours": statistics.median(spans) if spans else None, "won": won, "lost": lost}


def pipeline_hours(lead: dict, now: str | None = None) -> float | None:
    """Hours this lead has been open so far, or - once it's won or lost - the hours it took to get there. None if
    created_at is missing or unreadable."""
    end = won_at(lead) or lost_at(lead) or now or datetime.now().astimezone().isoformat()
    return _hours(lead.get("created_at"), end)


def filter_leads(leads: list[dict], *, q: str = "", stage: str = "", source: str = "", post: str = "",
                 attention: bool = False, on: date | None = None) -> list[dict]:
    needle = q.strip().casefold()
    typed = re.sub(r"\D", "", needle)
    phone_terms = {t for t in (typed, typed.lstrip("0")) if len(t) >= 3}  # 055 187... also matches +971 55 187...
    out = []
    for lead in leads:
        if stage and stage_of(lead) != stage:
            continue
        if source and lead.get("source") != source:
            continue
        if post and lead.get("post_id") != post:
            continue
        if attention and not needs_attention(lead, on):
            continue
        if needle:
            text = " ".join(str(lead.get(k) or "") for k in ("name", "email", "details")).casefold()
            phone = re.sub(r"\D", "", lead.get("phone") or "")
            if needle not in text and not any(term in phone for term in phone_terms):
                continue
        out.append(lead)
    return out


def sort_leads(leads: list[dict], on: date | None = None) -> list[dict]:
    """Follow-ups that are due first (earliest first), then the newest leads."""
    newest_first = sorted(leads, key=lambda lead: lead.get("created_at") or "", reverse=True)

    def rank(lead: dict) -> tuple[int, str]:
        return (0, lead.get("follow_up") or "") if is_due(lead, on) else (1, "")  # ties keep newest first

    return sorted(newest_first, key=rank)


def whatsapp_url(lead: dict) -> str | None:
    """A wa.me link that opens a chat with the lead, with a short greeting in their language ready to send."""
    phone = lead.get("phone") or ""
    if not phone:
        return None
    first = (lead.get("name") or "").split(" ")[0]
    if lead.get("language") == "ar":
        greeting = f"مرحبًا {first}، شكرًا لتواصلك مع Swiss Properties. كيف يمكننا مساعدتك؟"
    else:
        greeting = f"Hello {first}, thank you for contacting Swiss Properties. How can we help?"
    return f"https://wa.me/{phone.lstrip('+')}?text={quote(greeting)}"
