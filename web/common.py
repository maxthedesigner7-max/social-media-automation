"""Helpers the pages share: reading and checking form input and uploads, where to go after a form, and the
read side (the queue with its labels and counts, last run, relative times)."""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone

from PIL import Image
from flask import abort, flash, redirect, render_template, request, url_for

import analytics
import approvals
import config
import content_generator
import forecast
import gates
import generate_posters
import leads
import permits
import photos as photo_pipeline
import poster_generator
import schedule
import setup_check
import store
import whatsapp


# --- input handling ----------------------------------------------------------

TEXT_FIELDS = {"topic": 300, "title": 200, "price": 60, "location": 200, "details": 1000}
PERMIT_FIELDS = ("permit_number", "permit_expires")  # property ads only; validated by permits.py
COUNT_FIELDS = ("bedrooms", "bathrooms")
MAX_HIGHLIGHTS = 12
MAX_HIGHLIGHT_CHARS = 80
PHOTO_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
MAX_PHOTO_PIXELS = 60_000_000
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}


def _first_value(form, key: str) -> str | None:
    """The first NON-EMPTY submitted value for key. The add form contains several
    inputs with the same name (one per content type), so form.get() alone can
    return an empty one."""
    for value in form.getlist(key):
        if value.strip():
            return value.strip()
    return "" if key in form else None


def _parse_fields(form, current: dict | None = None) -> tuple[dict, list[str], list[str]]:
    """Returns (changes, keys_to_clear, errors) from the submitted form. `current` is the post being edited: a
    scheduled time it already has is accepted as it is even once it has passed (it is not a new choice)."""
    changes: dict = {}
    clear: list[str] = []
    errors: list[str] = []

    for field, limit in TEXT_FIELDS.items():
        value = _first_value(form, field)
        if value is None:
            continue
        if not value:
            clear.append(field)
        elif len(value) > limit:
            errors.append(f"{field.title()} is too long (max {limit} characters).")
        else:
            changes[field] = value

    for field in COUNT_FIELDS:
        value = _first_value(form, field)
        if value is None:
            continue
        if not value:
            clear.append(field)
        elif re.fullmatch(r"\d{1,2}", value):
            changes[field] = int(value)
        else:
            errors.append(f"{field.title()} must be a whole number (0-99).")

    for field, clean in (("permit_number", permits.clean_number), ("permit_expires", permits.clean_expiry)):
        value = _first_value(form, field)
        if value is None:
            continue
        try:
            cleaned = clean(value)
        except ValueError as e:
            errors.append(str(e))
            continue
        if cleaned:
            changes[field] = cleaned
        else:
            clear.append(field)

    when = _first_value(form, "scheduled_for")
    if when is not None:
        typed = schedule.parse(when)
        unchanged = current is not None and (
            (typed is not None and typed == schedule.at(current))
            or (not when and schedule.state(current) == "invalid"))  # the form can't show an unreadable time
        if unchanged:
            pass  # saving other details must not fail because its time has since come, nor drop a time it can't show
        else:
            try:
                cleaned = schedule.clean(when)
            except schedule.ScheduleError as e:
                errors.append(str(e))
            else:
                if cleaned:
                    changes["scheduled_for"] = cleaned
                else:
                    clear.append("scheduled_for")

    if "highlights" in form:
        parts = [h.strip() for h in form["highlights"].split(",") if h.strip()]
        if any(len(h) > MAX_HIGHLIGHT_CHARS for h in parts) or len(parts) > MAX_HIGHLIGHTS:
            errors.append(f"Highlights: at most {MAX_HIGHLIGHTS}, each under {MAX_HIGHLIGHT_CHARS} characters.")
        elif parts:
            changes["highlights"] = parts
        else:
            clear.append("highlights")
    return changes, clear, errors


def _check_photo(upload) -> tuple[str | None, str | None]:
    """(extension, error) - the extension comes from what the file really is, not what it's called."""
    try:
        with Image.open(upload.stream) as img:
            fmt, (width, height) = img.format, img.size
            img.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None, f"{upload.filename or 'A photo'} isn't a readable image."
    finally:
        upload.stream.seek(0)
    if fmt not in PHOTO_FORMATS:
        return None, f"{upload.filename}: only JPEG, PNG or WebP photos are supported."
    if width * height > MAX_PHOTO_PIXELS:
        return None, f"{upload.filename} is too large in pixels ({width}x{height})."
    return PHOTO_FORMATS[fmt], None


def _check_video(upload) -> tuple[str | None, str | None]:
    ext = os.path.splitext(upload.filename or "")[1].lower()
    head = upload.stream.read(12)
    upload.stream.seek(0)
    if ext not in VIDEO_EXTENSIONS or head[4:8] != b"ftyp":  # MP4/MOV files start with an 'ftyp' box
        return None, f"{upload.filename or 'The video'} isn't an MP4/MOV video."
    return ext.lstrip("."), None


def _collect_uploads(files, item_type: str) -> tuple[list[tuple], list[str]]:
    """Validate the uploads that belong to this item type. Returns ([(kind, upload, ext)], errors)."""
    saves: list[tuple] = []
    errors: list[str] = []
    candidates = []
    if item_type == "listing":
        candidates = [("photo", u, _check_photo) for u in files.getlist("photos") if u and u.filename]
    elif item_type == "video":
        upload = files.get("video")
        if upload and upload.filename:
            candidates = [("video", upload, _check_video)]
    for kind, upload, check in candidates:
        ext, error = check(upload)
        if error:
            errors.append(error)
        else:
            saves.append((kind, upload, ext))
    return saves, errors


def _save_clean_photo(upload, dest) -> None:
    """Store an uploaded photo upright, without its metadata (camera, time, GPS location) and at a sensible size. If it
    can't be re-encoded it is kept as it came rather than lost."""
    data = upload.read()
    upload.stream.seek(0)
    try:
        clean, _ = photo_pipeline.clean_upload(data)
    except (OSError, ValueError, Image.DecompressionBombError):
        upload.save(dest)
        return
    dest.write_bytes(clean)


def _flash_photo_notes(relative_paths) -> None:
    """After a post is saved: what is weak about the photos that came with it, so the person can retake them."""
    for number, relative in enumerate(relative_paths or [], 1):
        report = photo_pipeline.report_for(config.BASE_DIR / relative)
        for note in photo_pipeline.notes(report, f"Photo {number}")[:2]:
            flash(note, "info")


def _persist_uploads(saves: list[tuple], item_id: str) -> dict:
    """Write validated uploads to disk. Returns the item fields they produce."""
    fields: dict = {}
    photos: list[str] = []
    for kind, upload, ext in saves:
        folder = config.PHOTOS_DIR if kind == "photo" else config.VIDEOS_DIR
        folder.mkdir(parents=True, exist_ok=True)
        if kind == "photo":
            dest = folder / f"{item_id}_{uuid.uuid4().hex[:6]}.jpg"
            _save_clean_photo(upload, dest)
        else:
            dest = folder / f"{item_id}_{uuid.uuid4().hex[:6]}.{ext}"
            upload.save(dest)
        relative = str(dest.relative_to(config.BASE_DIR))
        if kind == "photo":
            photos.append(relative)
        else:
            fields["video_path"] = relative
    if photos:
        fields["photos"] = photos  # a new upload replaces the whole photo set
    return fields


def _get_item(item_id: str) -> tuple[list[dict], dict | None]:
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    queue = store.load_queue()
    return queue, store.find_item(queue, item_id)


NAV_ENDPOINTS = {"home": "index", "queue": "queue_page", "history": "history_page", "settings": "settings_page",
                 "leads": "leads_page", "schedule": "schedule_page", "analytics": "analytics_page",
                 "channels": "channels_page"}
_SAFE_QUERY = re.compile(r"^[A-Za-z0-9=&_.%+-]{0,300}$")


def _after(default_endpoint: str, **values):
    """Where to send the browser after a POST: the page the form was on (its hidden `next`), else a default."""
    endpoint = NAV_ENDPOINTS.get(request.form.get("next", ""), default_endpoint)
    return redirect(url_for(endpoint, **(values if endpoint == default_endpoint else {})))


def _fail(message: str, item_id: str | None = None):
    flash(message, "error")
    return redirect(url_for("queue_page", item=item_id) if item_id else url_for("queue_page"))


# --- read side ---------------------------------------------------------------

TYPE_LABELS = {"tip": "Tip", "awareness": "Awareness", "listing": "Listing", "promotion": "Promotion", "video": "Video"}
STATUS_LABELS = {"pending": "Pending", "draft": "Draft", "posted": "Posted", "posting": "Posting", "failed": "Failed"}
STATUS_TABS = (("all", "All"), ("pending", "Pending"), ("draft", "Drafts"), ("posted", "Posted"),
               ("failed", "Failed"), ("posting", "Posting"))
SORTS = (("priority", "Needs attention first"), ("type", "Type"), ("title", "Title (A to Z)"))
QUEUE_VIEWS = (("grid", "Grid", "layout"), ("list", "List", "file"))   # the calendar is its own tab, Posts > Calendar
STATUS_ORDER = {"posting": 0, "failed": 1, "pending": 2, "draft": 3, "posted": 4}
PAGE_SIZE = 24
HISTORY_PAGE_SIZE = 25
GENERATE_BATCH = 10  # posters made per click (a background job) - each one is a Claude request, so it is capped


def load_last_run() -> dict | None:
    path = config.LAST_RUN_PATH
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        dt = datetime.fromisoformat(data["at"])
    except (ValueError, KeyError, OSError):
        return None
    data["relative"] = _relative((datetime.now(timezone.utc) - dt).total_seconds())
    return data


def _relative(secs: float) -> str:
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} minutes ago"
    if secs < 86400:
        return f"{int(secs // 3600)} hours ago"
    return f"{int(secs // 86400)} days ago"


def _ago(iso: str | None) -> str:
    """'3 hours ago' for an ISO timestamp, or '' if it can't be read."""
    try:
        return _relative((datetime.now(timezone.utc) - datetime.fromisoformat(iso or "")).total_seconds())
    except (TypeError, ValueError):
        return ""


def _span_text(hours: float | None) -> str:
    """A short duration for a stat card: '45 min', '3.2 h', '5.1 days', or an em dash for nothing to measure."""
    if hours is None:
        return "–"
    if hours < 1:
        return f"{round(hours * 60)} min"
    if hours < 48:
        return f"{hours:.1f} h".replace(".0 h", " h")
    return f"{hours / 24:.1f} days".replace(".0 days", " days")


def compute_status() -> dict:
    return {
        "anthropic": bool(config.ANTHROPIC_API_KEY),
        "facebook": bool(config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN),
        "pms": bool(config.PMS_API_URL and config.PMS_API_KEY),
        "dashboard_login": bool(config.DASHBOARD_USERNAME and config.DASHBOARD_PASSWORD),
    }


def _decorate(item: dict, renders: dict, next_id: str | None) -> dict:
    """Add the display-only fields (underscore-prefixed) the templates use."""
    item.setdefault("status", "draft")
    item["_title"] = str(item.get("title") or item.get("topic") or item.get("id") or "Untitled post")
    item["_type_label"] = TYPE_LABELS.get(item.get("type") or "", str(item.get("type") or "Post"))
    item["_status_label"] = STATUS_LABELS.get(item["status"], item["status"])
    item["_next_up"] = item.get("id") == next_id
    item["_stuck"] = store.is_stuck(item)
    override = content_generator.usable_override(item) if item.get("type") in store.VALID_TYPES else None
    item["_caption"] = override.get("caption") if override else None
    item["_caption_ar"] = str(override.get("caption_ar") or "").strip() if override else ""
    poster = renders.get(item.get("id"))
    item["_poster"] = poster.name if poster else None
    # What the poster says, for the full-size poster (a card's thumbnail sits beside its title and has no alt text).
    described = poster_generator.describe(item, override) if poster and override else {"text": "", "lang": "en"}
    item["_alt"], item["_alt_lang"] = described["text"] or f"Poster: {item['_title']}", described["lang"]
    # What the permit says, for ads that haven't gone out yet (once posted there is nothing left to say).
    item["_permit"] = permits.flag(item) if item["status"] in ("draft", "pending", "failed") else None
    item["_approval"] = _approval_view(item)
    item["_schedule"] = schedule.flag(item)
    item["_photo_exists"] = bool(item.get("photo")) and (config.BASE_DIR / item["photo"]).is_file()
    item["_gallery"] = [p for p in item.get("photos", []) if (config.BASE_DIR / p).is_file()]
    item["_video_exists"] = bool(item.get("video_path")) and (config.BASE_DIR / item["video_path"]).is_file()
    return item


def _all_items() -> tuple[list[dict], str | None]:
    queue = store.load_queue()
    renders = poster_generator.latest_renders()
    upcoming = store.peek_next(eligible=gates.eligible)
    next_id = upcoming["id"] if upcoming else None
    return [_decorate(i, renders, next_id) for i in queue], next_id


def _counts(items: list[dict]) -> dict:
    counts = {"all": len(items)}
    for status in store.ALL_STATUSES:
        counts[status] = sum(1 for i in items if i["status"] == status)
    counts["attention"] = counts["failed"] + counts["posting"]
    return counts


def _int_arg(name: str, default: int = 1) -> int:
    try:
        return max(1, int(request.args.get(name, default)))
    except ValueError:
        return default


def _haystack(item: dict) -> str:
    parts = (item.get(k) for k in ("id", "title", "topic", "location", "details", "price"))
    return " ".join(str(p) for p in parts if p).lower()


def _lead_stats(post_id: str) -> dict:
    """{"total", "won"} leads attributed to one post."""
    try:
        subset = [lead for lead in leads.load() if lead.get("post_id") == post_id]
    except store.QueueError:
        return {"total": 0, "won": 0}
    counted = leads.summary(subset)
    return {"total": counted["total"], "won": counted["won"]}


def _post_performance(item_id: str, queue_items: list[dict], now: datetime) -> dict | None:
    """This one post's real engagement, straight from analytics.posts() so the numbers always match Performance.
    None until it has posted (or if Undo removed its log row)."""
    try:
        lead_list = leads.load()
    except store.QueueError:
        lead_list = []
    rows = analytics.posts(store.read_log(), queue_items, lead_list, now)
    return next((p for p in rows if p["id"] == item_id), None)


def _wa_shares(item_id: str) -> list[dict]:
    """Every WhatsApp group this poster was sent to, most recent first: [{"name", "via", "_ago"}]."""
    data = whatsapp.load()
    names = {g["id"]: g["name"] for g in data["groups"]}
    records = sorted((s for s in data["sent"] if s["item_id"] == item_id),
                     key=lambda s: s.get("at", ""), reverse=True)
    return [{"name": names.get(r["group_id"], "Removed group"), "via": r.get("via", "manual"),
             "_ago": _ago(r.get("at"))} for r in records]


def _approval_view(item: dict) -> dict | None:
    """What approval says about a pending post (None when approval doesn't apply): state, message, level, when."""
    found = approvals.flag(item)
    if found is None:
        return None
    return {**found, "ago": _ago(found.get("at")) if found.get("at") else ""}


def _waiting_for_approval(item: dict) -> bool:
    """A pending post that the approval setting is holding back."""
    return (item.get("_approval") or {}).get("state") in ("waiting", "changed")


def _waiting_for_permit(item: dict) -> bool:
    """A pending property ad that the permit rule is holding back."""
    return item.get("status") == "pending" and bool((item.get("_permit") or {}).get("blocked"))


def _queue_view() -> dict:
    items, _ = _all_items()
    counts = _counts(items)

    status = request.args.get("status", "all")
    status = status if status in counts and status != "attention" else "all"
    type_filter = request.args.get("type", "")
    type_filter = type_filter if type_filter in store.VALID_TYPES else ""
    text = request.args.get("q", "").strip()[:100]
    sort = request.args.get("sort", "priority")
    sort = sort if sort in dict(SORTS) else "priority"

    waiting_only = request.args.get("permit") == "blocked"
    approval_only = request.args.get("approval") == "waiting"
    needle = text.lower()
    shown = [
        i for i in items
        if (status == "all" or i["status"] == status)
        and (not type_filter or i.get("type") == type_filter)
        and (not needle or needle in _haystack(i))
        and (not waiting_only or _waiting_for_permit(i))
        and (not approval_only or _waiting_for_approval(i))
    ]
    if sort == "priority":
        shown.sort(key=lambda i: STATUS_ORDER.get(i["status"], 9))          # stable: keeps queue order inside a status
    elif sort == "type":
        shown.sort(key=lambda i: (str(i.get("type")), STATUS_ORDER.get(i["status"], 9)))
    else:
        shown.sort(key=lambda i: i["_title"].lower())

    pages = max(1, -(-len(shown) // PAGE_SIZE))
    page = min(_int_arg("page"), pages)
    cards = shown[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]

    # A health strip, and two ways to show the queue: the poster grid and a denser list.
    view = request.args.get("view", "grid")
    view = view if view in {key for key, _, _ in QUEUE_VIEWS} else "grid"
    now = schedule.now()
    slots = forecast.slots_from_cron(setup_check.cron_lines())
    local = schedule.local_tz()
    names = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}
    extra: dict = {"view": view, "views": QUEUE_VIEWS, "strip": forecast.summary(items, now, slots, names, tz=local)}
    if view == "list":      # the list says when each post is expected to go out
        projection = forecast.project(items, now, slots, names, tz=local)
        extra["expected"] = {chip["id"]: schedule.label(chip["at"]) for week in projection["weeks"]
                             for day in week for chip in day["posts"] if chip["kind"] != "posted"}

    wanted = request.args.get("item", "")
    selected = next((i for i in items if i.get("id") == wanted), None) if store.ID_PATTERN.match(wanted) else None
    if selected is None:
        selected = next((i for i in cards if i["_next_up"]), None) or (cards[0] if cards else None)

    return {
        "cards": cards, "total_shown": len(shown), "counts": counts, "status": status, "type_filter": type_filter,
        "q": text, "sort": sort, "page": page, "pages": pages, "selected": selected,
        "post_leads": _lead_stats(selected["id"]) if selected else None,
        "performance": (_post_performance(selected["id"], items, now)
                        if selected and selected["status"] == "posted" else None),
        "wa_shares": _wa_shares(selected["id"]) if selected else [],
        "inspector_preview": request.args.get("preview") == "1",
        "status_tabs": STATUS_TABS, "sorts": SORTS, "type_labels": TYPE_LABELS, "max_attempts": config.MAX_ATTEMPTS,
        "filtered": bool(text or type_filter or status != "all" or waiting_only or approval_only),
        "permit_blocked": sum(1 for i in items if _waiting_for_permit(i)), "waiting_only": waiting_only,
        "approval_waiting": sum(1 for i in items if _waiting_for_approval(i)), "approval_only": approval_only,
        "approval_mode": approvals.mode(),
        "schedule_missed": schedule.summary(items)["missed"],
        "max_upload_mb": config.DASHBOARD_MAX_UPLOAD_MB,
        "poster_work": generate_posters.pending_work(store.load_queue()),
        "generate_batch": GENERATE_BATCH,
        **extra,
    }


def _render_queue(add_errors: list[str] | None = None, add_values: dict | None = None, code: int = 200,
                  open_add: bool = False):
    html = render_template("queue.html", add_errors=add_errors or [], add_values=add_values or {},
                           open_add=bool(add_errors) or open_add, **_queue_view())
    return html, code


def _csv_safe(value) -> str:
    """Spreadsheets run cells that start with = + - @ as formulas - defuse them in exports."""
    text = str(value or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _output(lines: list[str]) -> str:
    return "\n".join(lines)
