"""The Facebook inbox: comments, Messenger messages and lead-form submissions waiting for a person to look at them.

Facebook tells the receiver (fb_webhook.py) whenever someone comments on a post, messages the Page or fills in a lead
form. Nothing here contacts anyone or creates a lead by itself: a comment like "thanks!" is not a lead, and one person
may write five. Everything lands in the inbox as "new", and a person chooses Add as lead or Dismiss on the Leads page.

- **Comments** know which post they are on, so an added lead is credited to the post that brought it in.
- **Messages** and **comments** carry a Facebook id but no phone number: the lead is a name and what they wrote, and
  you reply on Facebook. If the same person is added twice, the second time is a note on their existing lead.
- **Lead forms** arrive as an id only; their answers (name, phone, email...) are fetched from Facebook right after.

Only signed deliveries are accepted (see fb_webhook.py), the inbox is capped, and everything from outside is treated as
text: cleaned, length-limited and never interpreted. The file (content/fb_inbox.json) holds names and messages, so it is
git-ignored like the leads.
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timezone

import config
import facebook_poster
import leads
import store

KINDS = {"comment": "Comment", "message": "Message", "leadform": "Lead form"}
SOURCE_FOR = {"comment": "facebook_post", "message": "facebook_message", "leadform": "facebook_lead_form"}
STATUSES = ("new", "added", "dismissed")
MAX_ITEMS = 2000          # the oldest handled items go first, then the oldest of all
MAX_EVENTS = 500          # per delivery
TEXT_MAX = 1000
NAME_MAX = 120
FIELD_MAX = 300
FIELDS_MAX = 30
NAME_LOOKUPS = 5          # Messenger senders named per delivery, to keep the reply to Facebook quick
ID_PATTERN = re.compile(r"^f[0-9a-f]{8}$")

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # everything except tab and newline
_ARABIC = re.compile(r"[؀-ۿ]")
_NAME_KEYS = ("full_name", "name")
_PHONE_KEYS = ("phone_number", "phone", "mobile_number", "mobile")
_EMAIL_KEYS = ("email", "email_address")


class InboxError(ValueError):
    """Something a person asked for can't be done (the message says why)."""


class DamagedInbox(store.QueueError):
    """content/fb_inbox.json is unreadable (shown on the dashboard's error page)."""


# --- storage ----------------------------------------------------------------------------------------

def _read() -> dict:
    try:
        with open(config.FB_INBOX_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"items": [], "last_delivery_at": None}
    except (json.JSONDecodeError, OSError) as e:
        raise DamagedInbox(f"{config.FB_INBOX_PATH.name} is not valid JSON ({e}). Fix or delete the file.") from e
    if not isinstance(data, dict):
        raise DamagedInbox(f"{config.FB_INBOX_PATH.name} is not valid JSON: expected an object at the top level.")
    items = [i for i in data.get("items", []) if isinstance(i, dict) and ID_PATTERN.match(str(i.get("id", "")))
             and i.get("kind") in KINDS and i.get("status") in STATUSES]
    last = data.get("last_delivery_at")
    return {"items": items, "last_delivery_at": last if isinstance(last, str) else None}


def _write(data: dict) -> None:
    store.atomic_write(config.FB_INBOX_PATH, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _find(data: dict, item_id: str) -> dict:
    item = next((i for i in data["items"] if i["id"] == item_id), None)
    if item is None:
        raise InboxError("That item is no longer in the inbox.")
    return item


def load() -> list[dict]:
    return _read()["items"]


def last_delivery() -> str | None:
    """When Facebook last delivered anything (a verified request), or None if it never has."""
    return _read()["last_delivery_at"]


# --- cleaning what arrives from outside -------------------------------------------------------------

def _text(value, limit: int) -> str:
    unified = _CONTROL.sub("", str(value if value is not None else "")).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(line.rstrip() for line in unified.split("\n"))).strip()
    return cleaned[:limit]


def _name(value) -> str:
    return " ".join(_CONTROL.sub(" ", str(value if value is not None else "")).split())[:NAME_MAX]


def _iso(value, divisor: int = 1) -> str:
    """A Facebook timestamp (unix seconds, or milliseconds with divisor=1000) as UTC ISO; now if it isn't one."""
    try:
        seconds = float(value) / divisor
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return store.now_iso()


def _list(value) -> list:
    return value if isinstance(value, list) else []


# --- reading a delivery -----------------------------------------------------------------------------

def _comment(value: dict, page: str) -> dict | None:
    """A new comment (not an edit, a removal or the Page's own reply)."""
    if value.get("item") != "comment" or value.get("verb") != "add":
        return None
    sender = value.get("from") if isinstance(value.get("from"), dict) else {}
    from_id, comment_id = str(sender.get("id") or ""), str(value.get("comment_id") or "")
    if not comment_id or from_id == page:
        return None
    return {"kind": "comment", "ext_id": comment_id[:100], "from_id": from_id[:60],
            "from_name": _name(sender.get("name")), "text": _text(value.get("message"), TEXT_MAX),
            "fb_post_id": str(value.get("post_id") or "")[:100], "at": _iso(value.get("created_time"))}


def _lead_form(value: dict) -> dict | None:
    lead_id = str(value.get("leadgen_id") or "")
    if not re.fullmatch(r"[0-9]{5,30}", lead_id):   # ASCII digits only: it goes into a Graph URL
        return None
    return {"kind": "leadform", "ext_id": lead_id, "from_id": "", "from_name": "", "text": "", "fb_post_id": "",
            "at": _iso(value.get("created_time"))}


def _message(event: dict, page: str) -> dict | None:
    """A Messenger message from a person (not the Page's own, and not a delivery or read receipt)."""
    message = event.get("message")
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    if not isinstance(message, dict) or message.get("is_echo"):
        return None
    from_id, mid = str(sender.get("id") or ""), str(message.get("mid") or "")
    if not mid or not from_id or from_id == page:
        return None
    text = _text(message.get("text"), TEXT_MAX)
    if not text and message.get("attachments"):
        text = "(sent a photo, video or file)"
    return {"kind": "message", "ext_id": mid[:150], "from_id": from_id[:60], "from_name": "", "text": text,
            "fb_post_id": "", "at": _iso(event.get("timestamp"), 1000)}


def parse(payload, page_id: str | None = None) -> list[dict]:
    """The events in one Facebook delivery: [{"kind", "ext_id", "from_id", "from_name", "text", "fb_post_id", "at"}].
    Anything that isn't a new comment, a person's message or a lead form is ignored, and so is anything for another
    Page (when `page_id` is known). Malformed input yields fewer events, never an error."""
    if not isinstance(payload, dict) or payload.get("object") != "page":
        return []
    own = str(page_id) if page_id else None
    events: list[dict] = []
    for entry in _list(payload.get("entry")):
        if not isinstance(entry, dict):
            continue
        entry_page = str(entry.get("id") or "")
        if own and entry_page != own:
            continue
        page = own or entry_page
        for change in _list(entry.get("changes")):
            if not isinstance(change, dict) or not isinstance(change.get("value"), dict):
                continue
            if change.get("field") == "feed":
                found = _comment(change["value"], page)
            elif change.get("field") == "leadgen":
                found = _lead_form(change["value"])
            else:
                found = None
            if found:
                events.append(found)
        for event in _list(entry.get("messaging")):
            found = _message(event, page) if isinstance(event, dict) else None
            if found:
                events.append(found)
        if len(events) >= MAX_EVENTS:
            break
    return events[:MAX_EVENTS]


# --- recording --------------------------------------------------------------------------------------

def resolve_post(fb_post_id: str) -> str:
    """The queue item behind a Facebook post id ("PAGEID_POSTID"), or "" if we didn't post it (or took it down)."""
    wanted = str(fb_post_id or "").strip()
    if not wanted:
        return ""
    tail = wanted.split("_")[-1]
    for row in reversed(store.read_log()):
        logged = str(row.get("fb_post_id") or "")
        if row.get("deleted_at") or not logged:
            continue
        if logged == wanted or logged.split("_")[-1] == tail:
            item_id = str(row.get("id") or "")
            return item_id if store.ID_PATTERN.match(item_id) else ""
    return ""


def _trim(items: list[dict]) -> None:
    """Keep at most MAX_ITEMS: handled items go first (oldest first), then the oldest of all."""
    excess = len(items) - MAX_ITEMS
    if excess <= 0:
        return
    handled = [i for i in items if i["status"] != "new"][:excess]
    drop = {i["id"] for i in handled}
    if len(drop) < excess:
        drop |= {i["id"] for i in [i for i in items if i["id"] not in drop][:excess - len(drop)]}
    items[:] = [i for i in items if i["id"] not in drop]


def record(events: list[dict], now: str | None = None) -> list[dict]:
    """Add the events that aren't in the inbox yet (Facebook may deliver the same one twice). Returns the new items.
    Also notes that a delivery just arrived, even an empty one, so the Leads page can say the connection works."""
    now = now or store.now_iso()
    with store.file_lock():
        data = _read()
        seen = {(i["kind"], i.get("ext_id")) for i in data["items"]}
        taken = {i["id"] for i in data["items"]}
        added = []
        for event in events:
            key = (event["kind"], event["ext_id"])
            if key in seen:
                continue
            seen.add(key)
            item_id = "f" + secrets.token_hex(4)
            while item_id in taken:
                item_id = "f" + secrets.token_hex(4)
            taken.add(item_id)
            item = {"id": item_id, "kind": event["kind"], "ext_id": event["ext_id"], "at": event["at"],
                    "received_at": now, "from_id": event["from_id"], "from_name": event["from_name"],
                    "text": event["text"], "fb_post_id": event["fb_post_id"],
                    "post_item": resolve_post(event["fb_post_id"]), "fields": {},
                    "needs_details": event["kind"] == "leadform", "status": "new", "lead_id": ""}
            data["items"].append(item)
            added.append(item)
        _trim(data["items"])
        data["last_delivery_at"] = now
        _write(data)
        return added


# --- lead-form answers and sender names (best effort) -----------------------------------------------

def _lead_name(fields: dict) -> str:
    name = next((fields[k] for k in _NAME_KEYS if fields.get(k)), "")
    return _name(name or " ".join(p for p in (fields.get("first_name"), fields.get("last_name")) if p))


def fetch_details(item_id: str) -> dict:
    """Fetch a lead form's answers from Facebook (name, phone, email, ...). Raises InboxError if that can't be done."""
    with store.file_lock():
        item = _find(_read(), item_id)
    if item["kind"] != "leadform":
        raise InboxError("Only lead forms have answers to fetch.")
    try:
        got = facebook_poster.get_lead(item["ext_id"])
    except (facebook_poster.GraphError, RuntimeError, ValueError) as e:
        raise InboxError(f"Facebook wouldn't give the lead's answers yet: {e}") from e
    fields = {_name(k).lower()[:60]: _text(v, FIELD_MAX) for k, v in list(got["fields"].items())[:FIELDS_MAX]}
    with store.file_lock():
        data = _read()
        item = _find(data, item_id)
        item.update(fields=fields, needs_details=False, from_name=_lead_name(fields) or item["from_name"])
        _write(data)
        return dict(item)


def _set_name(item_id: str, name: str) -> None:
    with store.file_lock():
        data = _read()
        item = next((i for i in data["items"] if i["id"] == item_id), None)
        if item is not None and not item["from_name"]:
            item["from_name"] = _name(name)
            _write(data)


def enrich(items: list[dict], lookups: int = NAME_LOOKUPS) -> None:
    """After a delivery: fetch lead-form answers and name a few Messenger senders. It only ever improves what was
    recorded, so a failure (no token, no permission, Facebook down) is skipped and can be retried from the dashboard."""
    for item in items:
        if item["kind"] == "leadform":
            try:
                fetch_details(item["id"])
            except Exception:  # noqa: BLE001 - best effort by design, see above
                continue
        elif item["kind"] == "message" and not item["from_name"] and lookups > 0:
            lookups -= 1
            try:
                name = facebook_poster.get_sender_name(item["from_id"])
            except Exception:  # noqa: BLE001
                continue
            if name:
                _set_name(item["id"], name)


# --- what a person does with an item ----------------------------------------------------------------

def _lead_fields(item: dict) -> dict:
    """The lead this item would make. Phone and email that don't validate are kept in the details instead."""
    fields = {k: v for k, v in (item.get("fields") or {}).items() if isinstance(v, str)}
    name = item.get("from_name") or _lead_name(fields) or ("Facebook lead form" if item["kind"] == "leadform"
                                                             else "Facebook user")
    raw_phone = next((fields[k] for k in _PHONE_KEYS if fields.get(k)), "")
    raw_email = next((fields[k] for k in _EMAIL_KEYS if fields.get(k)), "")
    text, lines = item.get("text") or "", []
    if item["kind"] == "comment":
        lines.append(f'Commented on a post: "{text}"' if text else "Commented on a post")
    elif item["kind"] == "message":
        lines.append(f'Messaged the Page: "{text}"')
    used = set(_NAME_KEYS) | set(_PHONE_KEYS) | set(_EMAIL_KEYS) | {"first_name", "last_name"}
    lines += [f"{key.replace('_', ' ')}: {value}" for key, value in fields.items() if value and key not in used]
    try:
        phone = leads.normalize_phone(raw_phone)
    except ValueError:
        phone = ""
        lines.append(f"Phone given: {raw_phone}")
    try:
        email = leads.clean_email(raw_email)
    except ValueError:
        email = ""
        lines.append(f"Email given: {raw_email}")
    return {"name": name[:leads.NAME_MAX], "phone": phone, "email": email,
            "language": "ar" if _ARABIC.search(f"{name} {text}") else "", "source": SOURCE_FOR[item["kind"]],
            "interest": "rent", "post_id": item.get("post_item") or "", "details": "\n".join(lines)[:leads.DETAILS_MAX]}


def _known_lead(data: dict, item: dict) -> dict | None:
    """The lead an earlier item from the same Facebook user was added as (still in the list), if any."""
    if not item.get("from_id"):
        return None
    for other in data["items"]:
        if other["id"] != item["id"] and other.get("lead_id") and other.get("from_id") == item["from_id"]:
            try:
                return leads.get(other["lead_id"])
            except leads.NoSuchLead:
                continue
    return None


def _note_text(item: dict) -> str:
    what = KINDS[item["kind"]].lower()
    text = item.get("text") or ""
    return (f'Also on Facebook ({what}): "{text}"' if text else f"Also on Facebook ({what}).")[:leads.NOTE_MAX]


def add_as_lead(item_id: str) -> tuple[dict, bool]:
    """Make a lead from an inbox item. Returns (lead, created): created is False when the person was already a lead
    (same phone or email, or the same Facebook user added before) and the item became a note on that lead instead.
    Raises InboxError."""
    with store.file_lock():
        data = _read()
        item = _find(data, item_id)
        if item["status"] == "added" and item.get("lead_id"):
            try:
                return leads.get(item["lead_id"]), False
            except leads.NoSuchLead:
                pass                       # the lead was deleted since: adding again is what they want
        if item["kind"] == "leadform" and item.get("needs_details"):
            raise InboxError("This lead form's answers haven't been fetched yet. Choose Fetch answers first.")
        if item["kind"] == "comment" and not item.get("post_item") and item.get("fb_post_id"):
            item["post_item"] = resolve_post(item["fb_post_id"])
        existing, created = _known_lead(data, item), False
        if existing is None:
            try:
                lead, created = leads.add_lead(_lead_fields(item)), True
            except leads.DuplicateLead as dup:
                existing = leads.get(dup.lead_id)
            except ValueError as e:
                raise InboxError(str(e)) from e
        if existing is not None:
            lead = leads.add_note(existing["id"], "note", _note_text(item))
        item.update(status="added", lead_id=lead["id"], handled_at=store.now_iso())
        _write(data)
        return lead, created


def dismiss(item_ids: list[str]) -> int:
    """Set new items aside. Returns how many were dismissed."""
    wanted = set(item_ids)
    with store.file_lock():
        data = _read()
        hit = [i for i in data["items"] if i["id"] in wanted and i["status"] == "new"]
        for item in hit:
            item.update(status="dismissed", handled_at=store.now_iso())
        if hit:
            _write(data)
        return len(hit)


def dismiss_new_comments() -> int:
    """Most comments are thanks and tags, not enquiries: set every new one aside in one go."""
    return dismiss([i["id"] for i in load() if i["kind"] == "comment" and i["status"] == "new"])


def reopen(item_id: str) -> None:
    """Put a dismissed item back among the new ones."""
    with store.file_lock():
        data = _read()
        item = _find(data, item_id)
        if item["status"] != "dismissed":
            raise InboxError("Only dismissed items can be put back.")
        item.update(status="new")
        item.pop("handled_at", None)
        _write(data)


def counts(items: list[dict] | None = None) -> dict:
    """{"new", "added", "dismissed", "new_by_kind": {kind: n}} for the tabs, the nav count and the Overview tile."""
    items = load() if items is None else items
    fresh = [i for i in items if i["status"] == "new"]
    return {"new": len(fresh), "added": sum(1 for i in items if i["status"] == "added"),
            "dismissed": sum(1 for i in items if i["status"] == "dismissed"),
            "new_by_kind": {kind: sum(1 for i in fresh if i["kind"] == kind) for kind in KINDS}}


def listing(items: list[dict], status: str = "new", kind: str = "") -> list[dict]:
    """Items of one status (and kind), newest first."""
    return [i for i in reversed(items) if i["status"] == status and (not kind or i["kind"] == kind)]
