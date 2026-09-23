"""Local Flask dashboard for managing the content queue and triggering runs.

Built for localhost. It can trigger a real Facebook post, so even there it
defends itself: it only answers to localhost Host headers (DNS-rebinding),
refuses cross-site form posts (CSRF token + Origin check), validates every
input and upload, and never runs the Werkzeug debugger unless asked to.
If it ever leaves your machine, set DASHBOARD_USERNAME/PASSWORD, serve it over
HTTPS behind a reverse proxy, and list its domain in DASHBOARD_ALLOWED_HOSTS.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from markupsafe import Markup, escape
from PIL import Image
from werkzeug.exceptions import NotFound, RequestEntityTooLarge
from werkzeug.utils import safe_join

import config
import alerts
import arabic
import analytics
import approvals
import content_generator
import facebook_poster
import fb_inbox
import forecast
import gates
import generate_posters
import leads
import overview
import overview_demo
import permits
import poster_designs
import poster_generator
import refresh_metrics
import run_cycle
import schedule
import setup_check
import store
import sync_listings
import undo_last_post
import wa_link
import whatsapp
import whatsapp_auto


def _load_secret_key() -> str:
    """DASHBOARD_SECRET_KEY if set, else a random key generated once and kept in
    .dashboard_secret (so sessions survive restarts, and there's no guessable default)."""
    if config.DASHBOARD_SECRET_KEY:
        return config.DASHBOARD_SECRET_KEY
    path = config.DASHBOARD_SECRET_KEY_PATH
    try:
        existing = path.read_text().strip()
        if existing:
            return existing
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(key)
    return key


REMEMBER_DAYS = 30                                         # how long "keep me signed in" lasts

app = Flask(__name__)
app.config.update(
    SECRET_KEY=_load_secret_key(),
    MAX_CONTENT_LENGTH=config.DASHBOARD_MAX_UPLOAD_MB * 1024 * 1024,
    SESSION_COOKIE_NAME="swiss_dashboard_session",  # don't collide with other apps on localhost
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Only "keep me signed in" is permanent; otherwise the session cookie ends with the browser.
    PERMANENT_SESSION_LIFETIME=timedelta(days=REMEMBER_DAYS),
)

# --- security ---------------------------------------------------------------

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
_FAILED_LOGINS: dict[str, list[float]] = defaultdict(list)
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_MAX_FAILURES = 5


def _hostname(host_header: str) -> str:
    host = host_header.lower().strip()
    return host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]


def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_input() -> Markup:
    return Markup('<input type="hidden" name="csrf_token" value="%s">') % escape(csrf_token())


app.jinja_env.globals.update(csrf_token=csrf_token, csrf_input=csrf_input)


def _same_origin(url: str) -> bool:
    return urlparse(url).netloc.lower() == request.host.lower()


def _too_many_failures(ip: str) -> bool:
    now = time.monotonic()
    recent = [t for t in _FAILED_LOGINS[ip] if now - t < _LOGIN_WINDOW_SECONDS]
    _FAILED_LOGINS[ip] = recent
    return len(recent) >= _LOGIN_MAX_FAILURES


LOGIN_ENDPOINTS = {"login", "static", "static_logo"}      # reachable without signing in: the page itself and its assets


def _auth_enabled() -> bool:
    return bool(config.DASHBOARD_USERNAME and config.DASHBOARD_PASSWORD)


def _credential_stamp() -> str:
    """What a signed-in session carries. It changes when the username or password does, so changing them in .env
    signs everyone out."""
    key = str(app.secret_key).encode()
    secret = f"{config.DASHBOARD_USERNAME}\0{config.DASHBOARD_PASSWORD}".encode()
    return hmac.new(key, secret, hashlib.sha256).hexdigest()


def _signed_in() -> bool:
    stamp = session.get("auth")
    return (_auth_enabled() and isinstance(stamp, str)
            and hmac.compare_digest(stamp.encode(), _credential_stamp().encode()))


def _credentials_match(username: str, password: str) -> bool:
    """Both are always compared (in constant time), so a wrong username takes as long as a wrong password."""
    user_ok = hmac.compare_digest(username.encode(), (config.DASHBOARD_USERNAME or "").encode())
    password_ok = hmac.compare_digest(password.encode(), (config.DASHBOARD_PASSWORD or "").encode())
    return user_ok and password_ok


def _basic_ok(ip: str) -> bool:
    """A valid HTTP Basic header (for scripts). A wrong one counts as a failed attempt; no header is not an attempt."""
    auth = request.authorization
    if auth is None:
        return False
    if _credentials_match(auth.username or "", auth.password or ""):
        return True
    _FAILED_LOGINS[ip].append(time.monotonic())
    return False


def _wants_html() -> bool:
    return "text/html" in request.headers.get("Accept", "")


def _here() -> str:
    """The page being asked for (path and query), to come back to after signing in."""
    return request.path + (f"?{request.query_string.decode('utf-8', 'replace')}" if request.query_string else "")


def _safe_next(value) -> str:
    """Where to go after signing in: only a path on this site (never another address, never the sign-in page)."""
    text = value if isinstance(value, str) else ""
    if not text.startswith("/") or text.startswith("//") or "\\" in text or not text.isprintable():
        return url_for("index")
    parsed = urlparse(text)
    if parsed.scheme or parsed.netloc or parsed.path in ("/login", "/logout"):
        return url_for("index")
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def _lockout_seconds(ip: str) -> int:
    """Seconds until this address may try again (0 if it is not locked out)."""
    now = time.monotonic()
    recent = sorted(t for t in _FAILED_LOGINS[ip] if now - t < _LOGIN_WINDOW_SECONDS)
    if len(recent) < _LOGIN_MAX_FAILURES:
        return 0
    return max(1, math.ceil(_LOGIN_WINDOW_SECONDS - (now - recent[-_LOGIN_MAX_FAILURES])))


def _locked_out(ip: str):
    seconds = _lockout_seconds(ip)
    minutes = max(1, math.ceil(seconds / 60))
    message = f"Too many attempts. Please wait {minutes} minute{'' if minutes == 1 else 's'} and try again."
    headers = {"Retry-After": str(seconds)}
    if _wants_html():
        return _login_page(error=message, code=429, locked=True), 429, headers
    return Response("Too many failed logins - wait a few minutes.", 429, headers)


@app.before_request
def guard_request():
    # 1. Only answer to our own hostnames - defeats DNS-rebinding attacks on localhost.
    if _hostname(request.host) not in _LOCAL_HOSTS | set(config.DASHBOARD_ALLOWED_HOSTS):
        abort(400, "Unrecognised Host header. Add it to DASHBOARD_ALLOWED_HOSTS if this is intentional.")

    # 2. Optional login: a sign-in page and session for people, HTTP Basic for scripts, one brute-force throttle.
    if _auth_enabled() and request.endpoint not in LOGIN_ENDPOINTS:
        ip = request.remote_addr or "?"
        if _too_many_failures(ip):
            return _locked_out(ip)
        if not (_signed_in() or _basic_ok(ip)):
            if request.method in ("GET", "HEAD") and _wants_html():
                return redirect(url_for("login", next=_here()))
            return Response("Authentication required.", 401,
                            {"WWW-Authenticate": 'Basic realm="Swiss Properties Dashboard"'})

    # 3. State-changing requests must come from our own pages: same Origin AND the session's CSRF token.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        if origin and not _same_origin(origin):
            abort(403, "Cross-site request blocked.")
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
        if not sent or not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()):
            abort(403, "Missing or invalid security token - reload the page and try again.")


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "media-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
    "form-action 'self'; object-src 'none'"
)


@app.after_request
def security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = "no-store"
    return response


def _error_page(title: str, message: str, code: int):
    return render_template("error.html", title=title, message=message, code=code), code


@app.errorhandler(400)
def bad_request(error):
    # Plain text on purpose: this includes rejected Host headers, and nothing should be rendered for those.
    return Response(f"{error.code} - {error.description}", error.code, mimetype="text/plain")


@app.errorhandler(403)
def forbidden(error):
    return _error_page("Request blocked", error.description, 403)


@app.errorhandler(404)
def not_found(error):
    return _error_page("Page not found", error.description if error.description != NotFound.description
                       else "That page doesn't exist.", 404)


@app.errorhandler(RequestEntityTooLarge)
def too_large(_error):
    flash(f"That upload is too large (limit {config.DASHBOARD_MAX_UPLOAD_MB} MB).", "error")
    return redirect(url_for("queue_page"))


@app.errorhandler(store.QueueError)
def queue_problem(error):
    return _error_page("Queue problem", str(error), 500)


@app.errorhandler(leads.LeadsError)
def leads_problem(error):
    return _error_page("Leads problem", str(error), 500)


LEAD_META = {"sources": leads.SOURCES, "interests": leads.INTERESTS, "languages": leads.LANGUAGES,
             "stages": leads.STAGES, "open_stages": leads.OPEN_STAGES, "note_kinds": leads.NOTE_KINDS,
             "lost_reasons": leads.LOST_REASONS}


@app.context_processor
def template_helpers():
    def qurl(**overrides):
        """The queue page URL with the current filters, changing only what's passed."""
        args = {k: v for k, v in request.args.items() if v}
        for key, value in overrides.items():
            if value in (None, ""):
                args.pop(key, None)
            else:
                args[key] = value
        return url_for("queue_page", **args)

    def asset(path: str) -> str:
        try:
            version = int((Path(app.static_folder) / path).stat().st_mtime)
        except OSError:
            version = 0
        return url_for("static", filename=path, v=version)

    try:
        statuses = [i.get("status") for i in store.load_queue()]
    except store.QueueError:
        statuses = []  # the error page itself must still render
    attention = sum(1 for status in statuses if status in ("failed", "posting"))
    def lurl(**overrides):
        """The leads page URL with the current filters, changing only what's passed."""
        args = {k: v for k, v in request.args.items() if v}
        for key, value in overrides.items():
            if value in (None, ""):
                args.pop(key, None)
            else:
                args[key] = value
        return url_for("leads_page", **args)

    try:
        lead_stats = leads.summary(leads.load())
    except store.QueueError:
        lead_stats = leads.summary([])  # a damaged leads file must not take every page down with it
    try:
        inbox_new = fb_inbox.counts()["new"]
    except store.QueueError:
        inbox_new = 0  # same for a damaged inbox file
    return {
        "lurl": lurl, "lead_stats": lead_stats, "lead_meta": LEAD_META, "inbox_new": inbox_new,
        "signed_in": _signed_in(),
        "qurl": qurl, "asset": asset, "brand": config.BRAND_NAME,
        "year": datetime.now().year,
        "status_shell": compute_status(), "attention_count": attention, "shell_last_run": load_last_run(),
        "pending_count": statuses.count("pending"),
    }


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


def _persist_uploads(saves: list[tuple], item_id: str) -> dict:
    """Write validated uploads to disk. Returns the item fields they produce."""
    fields: dict = {}
    photos: list[str] = []
    for kind, upload, ext in saves:
        folder = config.PHOTOS_DIR if kind == "photo" else config.VIDEOS_DIR
        folder.mkdir(parents=True, exist_ok=True)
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


NAV_ENDPOINTS = {"overview": "index", "queue": "queue_page", "history": "history_page", "settings": "settings_page",
                 "leads": "leads_page", "schedule": "schedule_page", "analytics": "analytics_page"}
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
QUEUE_VIEWS = (("grid", "Grid", "layout"), ("list", "List", "file"), ("calendar", "Calendar", "calendar"))
STATUS_ORDER = {"posting": 0, "failed": 1, "pending": 2, "draft": 3, "posted": 4}
PAGE_SIZE = 24
HISTORY_PAGE_SIZE = 25
GENERATE_BATCH = 10  # posters made per click - each one is a Claude request and the page waits for all of them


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
    item["_type_label"] = TYPE_LABELS.get(item.get("type"), str(item.get("type") or "Post"))
    item["_status_label"] = STATUS_LABELS.get(item["status"], item["status"])
    item["_next_up"] = item.get("id") == next_id
    item["_stuck"] = store.is_stuck(item)
    override = content_generator.usable_override(item) if item.get("type") in store.VALID_TYPES else None
    item["_caption"] = override.get("caption") if override else None
    poster = renders.get(item.get("id"))
    item["_poster"] = poster.name if poster else None
    item["_alt"] = f"Poster: {(override or {}).get('headline') or item['_title']}"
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

    # A health strip, and three ways to show the queue: the poster grid, a denser list, and a 4-week calendar.
    view = request.args.get("view", "grid")
    view = view if view in {key for key, _, _ in QUEUE_VIEWS} else "grid"
    now = schedule.now()
    slots = forecast.slots_from_cron(setup_check.cron_lines())
    local = datetime.now().astimezone().tzinfo
    names = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}
    extra: dict = {"view": view, "views": QUEUE_VIEWS, "strip": forecast.summary(items, now, slots, names, tz=local)}
    if view in ("calendar", "list"):
        projection = forecast.project(items, now, slots, names, tz=local)
        if view == "calendar":
            extra["calendar"] = projection
        else:      # the list says when each post is expected to go out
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


@app.route("/")
def index():
    """The dashboard home: the key numbers over the last `period` days, what needs attention, the lead pipeline,
    what goes out next, and whether everything is connected. `?demo=1` fills it with invented data (built in memory,
    never saved) so the charts and trends can be judged before there is much real history."""
    period = request.args.get("period", overview.DEFAULT_PERIOD)
    period = period if period in dict(overview.PERIODS) else overview.DEFAULT_PERIOD
    demo = request.args.get("demo") == "1"
    now = schedule.now()
    queue = store.load_queue()
    setup_rows = setup_check.run_all()
    renders = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}

    def poster_exists(name: str) -> bool:
        return bool(name) and (config.OUTPUT_DIR / name).is_file()
    if demo:
        inputs = overview_demo.sample_inputs(now, int(period), queue, renders, poster_exists, setup_rows)
    else:
        try:
            lead_list = leads.load()
        except store.QueueError:
            lead_list = []  # a damaged leads or inbox file must not take the page down
        try:
            inbox = fb_inbox.load()
        except store.QueueError:
            inbox = []
        inputs = overview.Inputs(now=now, days=int(period), queue=queue, log_rows=store.read_log(), leads=lead_list,
                                 inbox=inbox, setup=setup_rows, renders=renders, poster_exists=poster_exists)
    return render_template("overview.html", d=overview.build(inputs), period=period, periods=overview.PERIODS,
                           demo=demo, last_run=load_last_run(), status=compute_status(), type_labels=TYPE_LABELS)


# --- sign in -------------------------------------------------------------------------------------

def _login_page(error: str | None = None, code: int = 200, locked: bool = False, preview: bool = False,
                username: str = ""):
    """The sign-in page. `username` is only ever handed back so a wrong password doesn't cost retyping it."""
    return render_template("login.html", error=error, locked=locked, preview=preview, username=username,
                           next=_safe_next(request.values.get("next")), remember_days=REMEMBER_DAYS)


@app.route("/login", methods=["GET", "POST"])
def login():
    if not _auth_enabled():
        # Nothing asks for a password until DASHBOARD_USERNAME and DASHBOARD_PASSWORD are set. ?preview=1 shows the
        # page anyway, so it can be looked at (its form does nothing).
        if request.args.get("preview") == "1" and request.method == "GET":
            return _login_page(preview=True)
        return redirect(url_for("index"))
    if _signed_in():
        return redirect(_safe_next(request.values.get("next")))
    ip = request.remote_addr or "?"
    if request.method == "GET":
        return _locked_out(ip) if _too_many_failures(ip) else _login_page()
    if _too_many_failures(ip):
        return _locked_out(ip)                      # while locked out even the right password is not looked at
    username = request.form.get("username", "")[:200]
    if _credentials_match(username, request.form.get("password", "")[:500]):
        _FAILED_LOGINS.pop(ip, None)
        session.clear()                             # a fresh session (and CSRF token) once someone is signed in
        session["auth"] = _credential_stamp()
        session.permanent = request.form.get("remember") == "1"
        return redirect(_safe_next(request.form.get("next")))
    _FAILED_LOGINS[ip].append(time.monotonic())
    if _too_many_failures(ip):
        return _locked_out(ip)
    return _login_page(error="That username or password isn't right.", code=401, username=username), 401


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login") if _auth_enabled() else url_for("index"))


@app.route("/queue")
def queue_page():
    return _render_queue(open_add=bool(request.args.get("new")))


@app.route("/history")
def history_page():
    rows = [r for r in reversed(store.read_log())]
    live = [r for r in rows if not r.get("deleted_at")]

    def total(field: str) -> int:
        return sum(int(r[field]) for r in live if str(r.get(field, "")).isdigit())

    pages = max(1, -(-len(rows) // HISTORY_PAGE_SIZE))
    page = min(_int_arg("page"), pages)
    shown = rows[(page - 1) * HISTORY_PAGE_SIZE: page * HISTORY_PAGE_SIZE]
    for row in shown:
        name = Path(row.get("poster_path") or "").name
        row["_poster"] = name if name and (config.OUTPUT_DIR / name).is_file() else None
        row["_removed"] = bool(row.get("deleted_at"))
    return render_template(
        "history.html", rows=shown, page=page, pages=pages, count=len(rows),
        totals={"posts": len(live), "likes": total("likes"), "comments": total("comments"), "shares": total("shares")},
    )


@app.route("/analytics")
def analytics_page():
    period = request.args.get("period", analytics.DEFAULT_PERIOD)
    period = period if period in dict(analytics.PERIODS) else analytics.DEFAULT_PERIOD
    days = None if period == "all" else int(period)
    now = schedule.now()
    try:
        lead_list = leads.load()
    except store.QueueError:
        lead_list = []  # a damaged leads file must not take the performance page down
    log_rows, queue_rows = store.read_log(), store.load_queue()
    result = analytics.report(log_rows, queue_rows, lead_list, days=days, now=now)
    for entry in (*result["top"], *result["weakest"]):
        name = entry["poster"]
        entry["_poster"] = name if name and (config.OUTPUT_DIR / name).is_file() else None
    deltas = analytics.kpi_deltas(log_rows, queue_rows, lead_list, days, now) if result["posts"] else None
    kpis = None
    if deltas:
        kpis = {key: overview.delta(cur, prev, days) for key, (cur, prev) in deltas.items()}
    return render_template("analytics.html", r=result, period=period, periods=analytics.PERIODS,
                           type_labels=TYPE_LABELS, fetched=_ago(analytics.last_refresh()) or None,
                           kpis=kpis, period_days=days, period_label=dict(analytics.PERIODS)[period],
                           style_mode=poster_generator.style_mode())


def _csv_safe(value) -> str:
    """Spreadsheets run cells that start with = + - @ as formulas - defuse them in exports."""
    text = str(value or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@app.route("/history.csv")
def history_export():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(config.POSTED_LOG_FIELDS)
    for row in store.read_log():
        writer.writerow([_csv_safe(row.get(field)) for field in config.POSTED_LOG_FIELDS])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="swiss-properties-posts.csv"'})


@app.route("/settings")
def settings_page():
    return render_template("settings.html", status=compute_status(), cfg=config,
                           language_mode=poster_generator.language_mode(),
                           language_modes=poster_generator.LANGUAGE_MODES, arabic_ready=arabic.available(),
                           permit_rule=permits.rule(), permit_rules=permits.RULES, permit_print=permits.print_on_ads(),
                           approval_mode=approvals.mode(), approval_modes=approvals.MODES,
                           style_mode=poster_generator.style_mode(), style_modes=poster_generator.STYLE_MODES,
                           counts={"themes": len(poster_generator.THEMES), "fonts": len(poster_generator.FONT_PAIRS),
                                   "layouts": len(poster_generator.TEXT_CARD_TEMPLATES)
                                   + len(poster_generator.LISTING_TEMPLATES)})


# --- poster styles ------------------------------------------------------------

STYLE_PREVIEW_VERSION = 1  # bump when a layout's drawing changes, so cached gallery previews are redrawn
STYLE_SAMPLE_COPY = {
    "headline": "Five things people forget to check during a property viewing",
    "body": "A quick checklist so you are not surprised after you have signed.",
}
STYLE_SAMPLE_LISTING = {
    "price": "AED 45,000/year", "location": "Al-Ammar bin Yasir St, Ajman", "bedrooms": 2, "bathrooms": 2,
    "highlights": ["Covered parking", "Sea view", "Central A/C"],
}
STYLE_SAMPLE_LISTING_COPY = {"headline": "2 Bedroom apartment, Corniche Tower"}


@app.route("/styles")
def styles_page():
    """Browse every layout in a chosen colour theme and font. With ?post=<id>, each one can be applied to that post."""
    post_id = request.args.get("post", "")
    item = None
    if store.ID_PATTERN.match(post_id):
        item = store.find_item(store.load_queue(), post_id)
    kind = "listing" if (item and item.get("type") == "listing") or request.args.get("kind") == "listing" else "text"
    current = poster_generator.style_for(item) if item else None
    fallback = current or {"theme": poster_generator.DEFAULT_THEME, "font": poster_generator.DEFAULT_FONT}
    theme, font = request.args.get("theme"), request.args.get("font")
    theme = theme if theme in poster_generator.THEMES else fallback["theme"]
    font = font if font in poster_generator.FONT_PAIRS else fallback["font"]
    templates = poster_generator.LISTING_TEMPLATES if kind == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    rotation = poster_generator.LISTING_ROTATION if kind == "listing" else poster_generator.TEXT_ROTATION
    # Rotation entries are whole (layout, theme, font) triples; theme and font are fixed for this page view, so what
    # varies card to card is just which layouts happen to pair with them in the curated list.
    rotation_keys = {t for t, th, f in rotation if th == theme and f == font}
    return render_template(
        "styles.html", kind=kind, templates=templates, themes=poster_generator.THEMES,
        fonts=poster_generator.FONT_PAIRS, theme=theme, font=font, item=item, current=current,
        mode=poster_generator.style_mode(), modes=poster_generator.STYLE_MODES, rotation_keys=rotation_keys,
        default_template=poster_generator.DEFAULT_TEMPLATE,
        is_brand_combo=theme == poster_generator.DEFAULT_THEME and font == poster_generator.DEFAULT_FONT,
    )


@app.route("/style-preview/<kind>/<template>/<theme>/<font>.jpg")
def style_preview(kind, template, theme, font):
    """A sample poster in one style (drawn on first request, then cached in output/posters/styles/)."""
    templates = poster_generator.LISTING_TEMPLATES if kind == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    if kind not in ("text", "listing") or template not in templates or theme not in poster_generator.THEMES \
            or font not in poster_generator.FONT_PAIRS:
        abort(404)
    target = config.OUTPUT_DIR / "styles" / f"v{STYLE_PREVIEW_VERSION}-{kind}-{template}-{theme}-{font}.jpg"
    if not target.is_file():
        if kind == "listing":
            sample = {"id": "sample", "type": "listing", **STYLE_SAMPLE_LISTING,
                      "_photo_image": poster_designs.sample_photo(poster_generator.THEMES[theme])}
            copy = STYLE_SAMPLE_LISTING_COPY
        else:
            sample, copy = {"id": "sample", "type": "tip"}, STYLE_SAMPLE_COPY
        image = poster_generator.render_poster_image(sample, copy, {"template": template, "theme": theme, "font": font})
        image.thumbnail((640, 640))
        target.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(target, "JPEG", quality=86)
    return send_from_directory(target.parent, target.name, max_age=3600)


@app.route("/queue/<item_id>/style", methods=["POST"])
def queue_set_style(item_id):
    """Apply a layout + colour theme + font (picked in the style gallery) to one post."""
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")
    layouts = poster_generator.LISTING_TEMPLATES if item["type"] == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    template, theme, font = (request.form.get(k, "") for k in ("template", "theme", "font"))
    if template not in layouts or theme not in poster_generator.THEMES or font not in poster_generator.FONT_PAIRS:
        return _fail("That style isn't available for this kind of post.", item_id)
    updated = store.update_item(item_id, {"template": template, "theme": theme, "font": font})
    label = f"{layouts[template].split(' (')[0]}, {poster_generator.THEMES[theme]['label'].split(' (')[0]}, " \
            f"{poster_generator.FONT_PAIRS[font]['label'].split(' (')[0]}"
    override = content_generator.usable_override(updated)
    if override:
        try:
            poster_generator.generate_poster(updated, override)
        except Exception as e:
            flash(f"Style saved ({label}), but the poster couldn't be redrawn: {e}", "error")
            return redirect(url_for("queue_design", item_id=item_id))
        flash(f"Style applied: {label}. The poster has been redrawn.", "success")
        return redirect(url_for("queue_design", item_id=item_id))
    flash(f"Style saved: {label}. It will be used when this post's poster is made.", "success")
    return redirect(url_for("queue_page", item=item_id))


@app.route("/settings/approval", methods=["POST"])
def settings_approval():
    chosen = request.form.get("mode", "")
    if chosen not in approvals.MODES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#approval")
    store.set_setting("approval_mode", chosen)
    if chosen == "off":
        flash("Saved: posts go out on their own again. Nothing is held for approval.", "success")
    else:
        held = sum(1 for i in _all_items()[0] if _waiting_for_approval(i))
        flash(f"Saved: {approvals.MODES[chosen].lower()}. {held} pending post{'' if held == 1 else 's'} "
              f"{'is' if held == 1 else 'are'} waiting for approval now; approve them in the Queue.", "success")
    return redirect(url_for("settings_page") + "#approval")


@app.route("/settings/permits", methods=["POST"])
def settings_permits():
    rule = request.form.get("rule", "")
    if rule not in permits.RULES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#permits")
    store.set_setting("permit_rule", rule)
    store.set_setting("permit_print", request.form.get("print") != "no")
    flash(f"Saved: {permits.RULES[rule][0].lower() + permits.RULES[rule][1:]}.", "success")
    return redirect(url_for("settings_page") + "#permits")


@app.route("/settings/poster-language", methods=["POST"])
def settings_poster_language():
    mode = request.form.get("mode", "")
    if mode not in poster_generator.LANGUAGE_MODES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#poster-language")
    # Posts you have already reviewed keep the language you saw them in: pin it before the new mode applies.
    pinned = 0
    with store.transaction() as queue:
        for item in queue:
            unpinned = item.get("type") in poster_generator.ARABIC_TYPES and not item.get("poster_language")
            reviewed = item.get("status") in ("draft", "pending", "failed") and content_generator.usable_override(item)
            if unpinned and reviewed:
                item["poster_language"] = poster_generator.language_for(item, item["copy_override"])
                pinned += 1
    store.set_setting("poster_language", mode)
    note = ""
    if pinned:
        note = (f" {pinned} post{'' if pinned == 1 else 's'} you had already reviewed "
                f"keep{'s' if pinned == 1 else ''} the language {'it has' if pinned == 1 else 'they have'} now.")
    flash(f"Saved: new posters are drawn in {poster_generator.LANGUAGE_MODES[mode].lower()}.{note}", "success")
    return redirect(url_for("settings_page") + "#poster-language")


@app.route("/settings/poster-style", methods=["POST"])
def settings_poster_style():
    mode = request.form.get("mode", "")
    if mode not in poster_generator.STYLE_MODES:
        flash("Choose one of the options.", "error")
    else:
        store.set_setting("poster_style", mode)
        flash(f"Saved: {poster_generator.STYLE_MODES[mode].lower()}.", "success")
    return redirect(url_for("settings_page") + "#poster-styles")


# --- WhatsApp (assisted sharing) -----------------------------------------------------------------
# The dashboard keeps the group list and a record of what went where; a person presses Send in WhatsApp.
# See whatsapp.py for why nothing here logs in to WhatsApp or sends on its own.

WHATSAPP_SHARE_LIMIT = 30  # posters listed on the WhatsApp page (newest queue entries first)


def _whatsapp_form() -> dict:
    return {k: request.form.get(k, "")[:2000] for k in ("name", "invite", "language", "notes")}


def _render_whatsapp(error: str | None = None, values: dict | None = None, code: int = 200,
                     edit_id: str | None = None):
    data = whatsapp.load()
    last = whatsapp.last_sent_by_group(data["sent"])
    groups = [{**g, "_language": whatsapp.LANGUAGES.get(g.get("language"), whatsapp.LANGUAGES["both"]),
               "_last": _ago(last.get(g["id"]))} for g in data["groups"]]
    editing = next((g for g in groups if g["id"] == (edit_id or request.args.get("edit"))), None)

    items, _ = _all_items()
    sent_to = whatsapp.sent_counts(data["sent"])
    order = {"pending": 0, "posted": 1}
    ready = [i for i in items if i.get("type") != "video" and i["_poster"] and i["_caption"]]
    ready.sort(key=lambda i: order.get(i["status"], 2))  # stable: keeps queue order within a status
    posters = [{**i, "_sent_to": sent_to.get(i.get("id"), 0)} for i in ready[:WHATSAPP_SHARE_LIMIT]]

    link = wa_link.status()
    auto = whatsapp.auto_settings(data)
    if auto["last_run"]:
        auto["last_run"] = {**auto["last_run"], "relative": _ago(auto["last_run"].get("at"))}
    alert = whatsapp.alert_settings(data)
    if alert["last"]:
        alert["last"] = {**alert["last"], "relative": _ago(alert["last"].get("at"))}
    sent_auto = sum(1 for s in data["sent"] if s.get("via") == "auto")
    html = render_template(
        "whatsapp.html", link=link, link_label=wa_link.STATE_LABELS.get(link["state"], link["state"]),
        qr_uri=wa_link.qr_data_uri(link.get("qr")),
        install_problem=None if link["running"] else wa_link.install_problem(),
        auto=auto, auto_groups=sum(1 for g in groups if g.get("auto") and g.get("jid")),
        alert=alert, alert_choices=[g for g in groups if g.get("jid")],
        limits=whatsapp.AUTO_LIMITS,
        poll=link["state"] in ("qr", "connecting", "disconnected") or bool(request.args.get("starting")),
        groups=groups, editing=editing, languages=whatsapp.LANGUAGES, error=error,
        values=values or ({k: editing.get(k, "") for k in ("name", "invite", "language", "notes")} if editing else {}),
        posters=posters, poster_total=len(ready), phone=config.PHONE,
        max_groups=whatsapp.MAX_GROUPS, name_max=whatsapp.NAME_MAX, notes_max=whatsapp.NOTES_MAX,
        sent_total=len(data["sent"]), sent_auto=sent_auto, sent_manual=len(data["sent"]) - sent_auto,
    )
    return html, code


@app.route("/whatsapp")
def whatsapp_page():
    return _render_whatsapp()


@app.route("/whatsapp/groups/add", methods=["POST"])
def whatsapp_add_group():
    values = _whatsapp_form()
    try:
        group = whatsapp.add_group(**values)
    except ValueError as e:
        return _render_whatsapp(error=str(e), values=values, code=400)
    flash(f'Added the group "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/edit", methods=["POST"])
def whatsapp_edit_group(group_id):
    values = _whatsapp_form()
    try:
        group = whatsapp.update_group(group_id, **values)
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
        return redirect(url_for("whatsapp_page"))
    except ValueError as e:
        return _render_whatsapp(error=str(e), values=values, code=400, edit_id=group_id)
    flash(f'Saved "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/delete", methods=["POST"])
def whatsapp_delete_group(group_id):
    try:
        name = whatsapp.delete_group(group_id)
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    else:
        flash(f'Removed "{name}". Nothing was changed in WhatsApp itself.', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


def _shareable(item_id: str) -> dict | None:
    items, _ = _all_items()
    return next((i for i in items if i.get("id") == item_id), None)


@app.route("/whatsapp/send/<item_id>")
def whatsapp_send(item_id):
    """Everything needed to share one poster: copy the image, copy the caption, open each group, tick it off."""
    item = _shareable(item_id)
    if item is None:
        flash(f"{item_id} is not in the queue.", "error")
        return redirect(url_for("whatsapp_page"))
    copy = content_generator.usable_override(item) if item.get("type") in store.VALID_TYPES else None
    ready = bool(copy and item["_poster"] and item.get("type") != "video")

    data = whatsapp.load()
    groups, captions = [], {}
    if ready:
        sent = whatsapp.sent_for_item(data["sent"], item_id)
        wanted = {g.get("language", "both") for g in data["groups"]} or {"both"}
        for key in whatsapp.LANGUAGES:  # fixed order, only the languages some group uses
            if key in wanted:
                captions[key] = whatsapp.caption_for(copy, key, permits.number_to_print(item))
        groups = [{**g, "_language": whatsapp.LANGUAGES.get(g.get("language"), whatsapp.LANGUAGES["both"]),
                   "_sent_at": sent.get(g["id"]), "_ago": _ago(sent.get(g["id"]))} for g in data["groups"]]
    return render_template("whatsapp_send.html", item=item, ready=ready, groups=groups, captions=captions,
                           languages=whatsapp.LANGUAGES)


@app.route("/whatsapp/send/<item_id>/<group_id>", methods=["POST"])
def whatsapp_mark_sent(item_id, group_id):
    if _shareable(item_id) is None:
        flash(f"{item_id} is not in the queue.", "error")
        return redirect(url_for("whatsapp_page"))
    try:
        whatsapp.mark_sent(item_id, group_id, sent=request.form.get("state") != "unsent")
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
        return redirect(url_for("whatsapp_send", item_id=item_id))
    return redirect(url_for("whatsapp_send", item_id=item_id) + f"#g-{group_id}")  # only real ids reach here


# --- WhatsApp: the link, group import, and automatic sending -------------------------------------
# Automatic sending posts through the linked number (wa_link.py -> wa_bridge/). It breaks WhatsApp's terms and can
# get the number banned, so it is switched off until someone turns it on here, and it stops at any unclear result.

@app.route("/whatsapp/link/status")
def whatsapp_link_status():
    """Polled by the page while pairing: the connection state and the current QR code (it rotates every ~20 s)."""
    link = wa_link.status()
    response = jsonify({"state": link["state"], "label": wa_link.STATE_LABELS.get(link["state"], link["state"]),
                        "me": link.get("me"), "qr": wa_link.qr_data_uri(link.get("qr")), "running": link["running"]})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/whatsapp/link/start", methods=["POST"])
def whatsapp_link_start():
    try:
        result = wa_link.start()
    except wa_link.BridgeError as e:
        flash(str(e), "error")
        return redirect(url_for("whatsapp_page") + "#link")
    if result == "running":
        flash("The WhatsApp helper is already running.", "success")
        return redirect(url_for("whatsapp_page") + "#link")
    flash("Starting the WhatsApp helper. A QR code appears below in a few seconds.", "success")
    return redirect(url_for("whatsapp_page", starting=1) + "#link")


@app.route("/whatsapp/link/logout", methods=["POST"])
def whatsapp_link_logout():
    whatsapp.set_auto_enabled(False, "WhatsApp was unlinked.")  # first, so nothing can send while it is being unlinked
    try:
        wa_link.logout()
    except wa_link.BridgeError as e:
        flash(f"Automatic sending is switched off, but WhatsApp could not be unlinked: {e}", "error")
    else:
        flash("WhatsApp unlinked and automatic sending switched off. The saved login was deleted.", "success")
    return redirect(url_for("whatsapp_page") + "#link")


def _listed_groups():
    """The groups the linked number is in (the helper is the only source of real group ids)."""
    try:
        return wa_link.groups()
    except wa_link.BridgeError as e:
        flash(f"Could not read your WhatsApp groups: {e}", "error")
        return None


@app.route("/whatsapp/import")
def whatsapp_import():
    found = _listed_groups()
    if found is None:
        return redirect(url_for("whatsapp_page") + "#link")
    data = whatsapp.load()
    known = {g["jid"]: g for g in data["groups"] if g.get("jid")}
    rows = [{**g, "known": g["jid"] in known, "auto": bool(known.get(g["jid"], {}).get("auto"))} for g in found]
    return render_template("whatsapp_import.html", rows=rows, max_groups=whatsapp.MAX_GROUPS)


@app.route("/whatsapp/import", methods=["POST"])
def whatsapp_import_save():
    found = _listed_groups()
    if found is None:
        return redirect(url_for("whatsapp_page") + "#link")
    wanted = set(request.form.getlist("jid"))
    # Only ids WhatsApp itself lists can be chosen, whatever the form says.
    chosen = [{"jid": g["jid"], "name": g.get("name", "")} for g in found if g["jid"] in wanted]
    counts = whatsapp.import_groups(chosen)
    listed = {g["jid"] for g in found}
    turned_off = 0
    for group in whatsapp.load()["groups"]:  # a listed group that was ticked before and isn't now: switch it off
        if group.get("auto") and group.get("jid") in listed and group["jid"] not in wanted:
            whatsapp.set_group_auto(group["id"], False)
            turned_off += 1
    parts = [f"{counts['added']} added", f"{counts['linked']} linked to your list", f"{turned_off} switched off"]
    if counts["skipped"]:
        parts.append(f"{counts['skipped']} skipped")
    flash("Groups updated: " + ", ".join(parts) + ".", "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/auto", methods=["POST"])
def whatsapp_group_auto(group_id):
    try:
        group = whatsapp.set_group_auto(group_id, request.form.get("state") == "on")
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(f'Automatic sending {"on" if group["auto"] else "off"} for "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/auto/settings", methods=["POST"])
def whatsapp_auto_settings():
    try:
        limits = ("per_day", "hour_from", "hour_to", "pause_min", "pause_max")
        whatsapp.save_auto({k: request.form.get(k, "") for k in limits})
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash("Sending limits saved.", "success")
    return redirect(url_for("whatsapp_page") + "#auto")


@app.route("/whatsapp/auto/switch", methods=["POST"])
def whatsapp_auto_switch():
    if request.form.get("state") != "on":
        whatsapp.set_auto_enabled(False)
        flash("Automatic sending is paused. Nothing more will be sent until you switch it on.", "success")
        return redirect(url_for("whatsapp_page") + "#auto")
    link = wa_link.status()
    data = whatsapp.load()
    if link["state"] != "connected":
        flash("Link WhatsApp first: automatic sending needs a connected number.", "error")
    elif not any(g.get("auto") and g.get("jid") for g in data["groups"]):
        flash("Choose at least one group for automatic sending first (Choose groups).", "error")
    else:
        whatsapp.save_auto({"enabled": True})
        flash("Automatic sending is ON: posts go to the chosen groups, within your limits. Pause it any time.",
              "success")
    return redirect(url_for("whatsapp_page") + "#auto")


@app.route("/whatsapp/alerts", methods=["POST"])
def whatsapp_alert_group():
    try:
        group = whatsapp.set_alert_group(request.form.get("group_id", "").strip())
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(f'Failure alerts go to "{group["name"]}".' if group else
              "Failure alerts are off: a failed run only shows on this Mac and in the dashboard.", "success")
    return redirect(url_for("whatsapp_page") + "#alerts")


@app.route("/whatsapp/alerts/test", methods=["POST"])
def whatsapp_alert_test():
    status, detail = alerts.send_test()
    flash(f"Test alert sent. {detail}" if status == "sent" else f"Test alert: {detail}",
          "success" if status == "sent" else "error")
    return redirect(url_for("whatsapp_page") + "#alerts")


@app.route("/whatsapp/auto/run", methods=["POST"])
def whatsapp_auto_run():
    if request.form.get("mode") == "dry":
        result = whatsapp_auto.run(dry=True, log=lambda _message: None)
        lines = [f'{p["group"]}: {p["title"]}' for p in result["planned"]] + result["notes"]
        flash("\n".join([result["message"], *lines]), "success")
        return redirect(url_for("whatsapp_page") + "#auto")
    if not whatsapp.auto_settings()["enabled"]:
        flash("Automatic sending is switched off. Switch it on first.", "error")
    else:
        whatsapp_auto.run_in_background()
        flash("Started. It sends one post per group, with pauses; the result appears under Last run.", "success")
    return redirect(url_for("whatsapp_page") + "#auto")


# --- Leads (the marketing CRM) -------------------------------------------------------------------
# People who enquire, where they came from, and where they are in the pipeline. Nothing here contacts anyone.

LEADS_PAGE_SIZE = 25
BOARD_COLUMN_LIMIT = 25
LEAD_FIELDS = ("name", "phone", "email", "language", "source", "interest", "post_id", "details", "follow_up")
IMPORT_COLUMNS = ("name", "phone", "email", "source", "interest", "language", "details", "post", "stage", "follow_up",
                  "consent")
MAX_IMPORT_BYTES = 1024 * 1024
FOLLOW_UP_DAYS = (1, 3, 7)


def _lead_form() -> dict:
    values = {k: request.form.get(k, "")[:2000] for k in LEAD_FIELDS}
    values["consent"] = "on" if request.form.get("consent") else ""
    return values


def _post_choices() -> list[dict]:
    """Posts a lead can be credited to: posted ones first (they are what people saw), then the rest."""
    try:
        queue = store.load_queue()
    except store.QueueError:
        return []
    order = {"posted": 0, "pending": 1, "draft": 2}
    rows = sorted((i for i in queue if i.get("id")), key=lambda i: order.get(i.get("status"), 3))
    return [{"id": i["id"], "title": str(i.get("title") or i.get("topic") or i["id"])[:80],
             "status": STATUS_LABELS.get(i.get("status"), "")} for i in rows][:300]


def _lead_view(lead: dict, titles: dict, on) -> dict:
    """A lead plus the display-only fields (underscore-prefixed) the templates use."""
    state, text = leads.follow_up_state(lead, on)
    stage = leads.stage_of(lead)
    following = leads.next_stage(lead)
    last = leads.last_contact(lead)
    post_id = lead.get("post_id") or ""
    return {
        **lead, "stage": stage, "_stage_label": leads.STAGES[stage],
        "_source_label": leads.SOURCES.get(lead.get("source"), "Other"),
        "_interest_label": leads.INTERESTS.get(lead.get("interest"), ""),
        "_language_label": leads.LANGUAGES.get(lead.get("language") or "", ""),
        "_post_title": titles.get(post_id, f"{post_id} (removed)") if post_id else "",
        "_follow_state": state, "_follow_text": text,
        "_next_label": leads.STAGES[following] if following else None,
        "_last_contact": _ago(last) if last else "", "_added": _ago(lead.get("created_at")),
        "_wa": leads.whatsapp_url(lead),
        "_age_label": "Time to close" if stage in ("won", "lost") else "In the pipeline",
        "_age_text": _span_text(leads.pipeline_hours(lead)),
        "_contact_text": (_span_text(leads.hours_to_first_contact(lead)) if leads.first_contact_at(lead)
                          else ("Waiting for a first reply" if stage in leads.OPEN_STAGES else "–")),
    }


@app.route("/leads")
def leads_page():
    on = leads.today()
    every = leads.load()
    titles = {p["id"]: p["title"] for p in _post_choices()}
    q = request.args.get("q", "").strip()[:100]
    stage = request.args.get("stage", "")
    stage = stage if stage in leads.STAGES else ""
    source = request.args.get("source", "")
    source = source if source in leads.SOURCES else ""
    post = request.args.get("post", "")
    post = post if store.ID_PATTERN.match(post) else ""
    kind = request.args.get("filter", "")
    kind = kind if kind in ("attention", "due", "won", "lost") else ""
    if kind in ("won", "lost"):
        stage = kind
    filtered = bool(q or stage or source or post or kind)
    view = "list" if filtered or request.args.get("view") == "list" else "board"
    stats = leads.summary(every, on)
    closed = stats["won"] + stats["lost"]
    speed, closing = leads.response_speed(every), leads.closing_speed(every)

    context = {"stats": stats, "view": view, "q": q, "stage": stage, "source": source, "post": post, "kind": kind,
               "filtered": filtered, "post_title": titles.get(post, post), "total_leads": len(every),
               "win_rate": round(100 * stats["won"] / closed) if closed else None,
               "speed_text": _span_text(speed["median_hours"]), "speed_contacted": speed["contacted"],
               "speed_waiting": speed["waiting"], "closing_text": _span_text(closing["median_hours"]),
               "closing_won": closing["won"], "closing_lost": closing["lost"]}
    if view == "board":
        context["columns"] = [
            # "cards", not "items": a key named like a dict method (items, copy...) reads as the method in Jinja.
            {"key": key, "label": leads.STAGES[key], "total": len(items),
             "cards": [_lead_view(lead, titles, on) for lead in items[:BOARD_COLUMN_LIMIT]]}
            for key in leads.OPEN_STAGES
            for items in [leads.sort_leads([lead for lead in every if leads.stage_of(lead) == key], on)]
        ]
    else:
        shown = leads.sort_leads(leads.filter_leads(every, q=q, stage=stage, source=source, post=post,
                                                    attention=kind == "attention", on=on), on)
        if kind == "due":
            shown = [lead for lead in shown if leads.is_due(lead, on)]
        pages = max(1, -(-len(shown) // LEADS_PAGE_SIZE))
        page = min(_int_arg("page"), pages)
        context.update(rows=[_lead_view(lead, titles, on)
                             for lead in shown[(page - 1) * LEADS_PAGE_SIZE: page * LEADS_PAGE_SIZE]],
                       total_shown=len(shown), page=page, pages=pages)
    sources = leads.by_source(every)
    biggest = max((r["total"] for r in sources), default=1)
    context["sources"] = [{**r, "pct": max(4, round(100 * r["total"] / biggest))} for r in sources]
    context["top_posts"] = [{**r, "title": titles.get(r["post_id"], f'{r["post_id"]} (removed)')}
                            for r in leads.by_post(every)[:8]]
    return render_template("leads.html", **context)


def _render_lead_form(template: str, error: str | None, values: dict, code: int, duplicate: str | None = None, **extra):
    return render_template(template, error=error, values=values, duplicate=duplicate, posts=_post_choices(),
                           **extra), code


@app.route("/leads/new", methods=["GET", "POST"])
def lead_new():
    if request.method == "POST":
        values = _lead_form()
        try:
            lead = leads.add_lead(values)
        except leads.DuplicateLead as e:
            return _render_lead_form("lead_new.html", str(e), values, 400, duplicate=e.lead_id)
        except ValueError as e:
            return _render_lead_form("lead_new.html", str(e), values, 400)
        flash(f'Added {lead["name"]}. Log the first contact when you have made it.', "success")
        return redirect(url_for("lead_detail", lead_id=lead["id"]))
    post = request.args.get("post", "")
    post = post if store.ID_PATTERN.match(post) and any(p["id"] == post for p in _post_choices()) else ""
    return _render_lead_form("lead_new.html", None, {"source": "facebook_post" if post else "other", "post_id": post,
                                                     "interest": "rent"}, 200)


def _lead_page(lead_id: str, error: str | None = None, values: dict | None = None, code: int = 200,
               duplicate: str | None = None):
    try:
        lead = leads.get(lead_id)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    posts = _post_choices()
    view = _lead_view(lead, {p["id"]: p["title"] for p in posts}, leads.today())
    labels = {"created": "Added", "stage": "Stage", "follow_up": "Follow-up", "edit": "Edited", **leads.NOTE_KINDS}
    history = [{**event, "_ago": _ago(event.get("at")), "_label": labels.get(event.get("kind"), "Note")}
               for event in reversed(lead.get("history") or [])]
    if values is None:
        values = {k: lead.get(k, "") for k in LEAD_FIELDS}
        values["consent"] = "on" if lead.get("consent") else ""
    orphan = lead.get("post_id") and not any(p["id"] == lead["post_id"] for p in posts)
    return render_template("lead.html", lead=view, history=history, posts=posts, values=values, error=error,
                           duplicate=duplicate, orphan_post=lead.get("post_id") if orphan else "",
                           follow_days=FOLLOW_UP_DAYS, preview=request.args.get("preview") == "1"), code


@app.route("/leads/<lead_id>")
def lead_detail(lead_id):
    return _lead_page(lead_id)


@app.route("/leads/<lead_id>/edit", methods=["POST"])
def lead_edit(lead_id):
    values = _lead_form()
    try:
        leads.update_lead(lead_id, values)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    except leads.DuplicateLead as e:
        return _lead_page(lead_id, str(e), values, 400, duplicate=e.lead_id)
    except ValueError as e:
        return _lead_page(lead_id, str(e), values, 400)
    flash("Saved.", "success")
    return redirect(url_for("lead_detail", lead_id=lead_id))


def _lead_action(lead_id: str, action, done):
    """Run one change to a lead and go back to where the button was: flash the error, or `done(lead)`."""
    try:
        lead = action()
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(done(lead), "success")
    return _after("lead_detail", lead_id=lead_id)


@app.route("/leads/<lead_id>/stage", methods=["POST"])
def lead_stage(lead_id):
    stage, reason = request.form.get("stage", ""), request.form.get("reason", "")
    return _lead_action(lead_id, lambda: leads.set_stage(lead_id, stage, reason),
                        lambda lead: f'{lead["name"]} is now {leads.STAGES[lead["stage"]].lower()}.')


@app.route("/leads/<lead_id>/advance", methods=["POST"])
def lead_advance(lead_id):
    return _lead_action(lead_id, lambda: leads.advance(lead_id),
                        lambda lead: f'{lead["name"]} moved to {leads.STAGES[lead["stage"]].lower()}.')


@app.route("/leads/<lead_id>/note", methods=["POST"])
def lead_note(lead_id):
    follow_up = request.form.get("follow_up", "").strip()
    extra = {"follow_up": follow_up} if follow_up else {}
    return _lead_action(lead_id, lambda: leads.add_note(lead_id, request.form.get("kind", "note"),
                                                        request.form.get("text", ""), **extra),
                        lambda lead: "Logged.")


@app.route("/leads/<lead_id>/follow-up", methods=["POST"])
def lead_follow_up(lead_id):
    def chosen():
        """What the buttons asked for: clear, a shortcut (tomorrow, 3 days, a week) or a typed date. Never a guess."""
        days, typed = request.form.get("days", ""), request.form.get("date", "").strip()
        if request.form.get("clear"):
            return ""
        if days:
            if not (days.isdigit() and int(days) in FOLLOW_UP_DAYS):
                raise ValueError("Pick one of the follow-up shortcuts, or choose a date.")
            return leads.today() + timedelta(days=int(days))
        if not typed:
            raise ValueError("Pick a date, or use one of the shortcuts.")
        return typed

    def apply():
        return leads.set_follow_up(lead_id, chosen())

    def message(lead):
        return f'Follow-up set for {lead["follow_up"]}.' if lead["follow_up"] else "Follow-up cleared."

    return _lead_action(lead_id, apply, message)


@app.route("/leads/<lead_id>/delete", methods=["POST"])
def lead_delete(lead_id):
    try:
        name = leads.delete_lead(lead_id)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
    else:
        flash(f"Deleted {name}. Everything recorded about them is gone.", "success")
    return redirect(url_for("leads_page"))


def _read_csv_rows(raw: bytes) -> list[dict]:
    """The rows of an uploaded CSV as dicts keyed by lower-cased header. Raises ValueError with a plain message."""
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("That file is too large. Import up to 1 MB (about 500 leads) at a time.")
    try:
        # Meta's lead downloads are often UTF-16 with a byte-order mark; everything else is expected as UTF-8.
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Save the file as CSV (UTF-8) and try again.") from None
    first = text.split("\n", 1)[0]
    # Commas, or the semicolons some spreadsheets use, or the tabs of Meta's lead downloads: whichever the header has.
    delimiter = max((",", ";", "\t"), key=first.count)
    try:
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        headers = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
        if not {"name", "full_name", "first_name"} & set(headers):
            raise ValueError("The first row must be a header row with a 'name' column. "
                             "Download the template to see the layout.")
        rows = []
        for row in reader:
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if any(row.values()):
                rows.append(row)
            if len(rows) > leads.MAX_IMPORT_ROWS:
                break
        return rows
    except csv.Error as e:
        raise ValueError(f"That doesn't read as a CSV file ({e}).") from None


@app.route("/leads/import", methods=["GET", "POST"])
def leads_import():
    if request.method == "GET":
        return render_template("leads_import.html", columns=IMPORT_COLUMNS, max_rows=leads.MAX_IMPORT_ROWS)
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Choose a CSV file to import.", "error")
        return redirect(url_for("leads_import"))
    try:
        result = leads.import_rows(_read_csv_rows(upload.stream.read(MAX_IMPORT_BYTES + 1)))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("leads_import"))
    lines = [f'Imported {result["added"]} lead{"" if result["added"] == 1 else "s"}'
             + (f', skipped {len(result["skipped"])}.' if result["skipped"] else ".")]
    lines += [f"Line {number}: {why}" for number, why in result["skipped"][:10]]
    if len(result["skipped"]) > 10:
        lines.append(f'...and {len(result["skipped"]) - 10} more skipped.')
    flash("\n".join(lines), "success" if result["added"] else "error")
    return redirect(url_for("leads_page") if result["added"] else url_for("leads_import"))


@app.route("/leads/template.csv")
def leads_template():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(IMPORT_COLUMNS)
    writer.writerow(["Ahmed Al Rashid", "055 123 4567", "ahmed@example.com", "portal", "rent", "en",
                     "2BR near the Corniche", "", "new", "", "yes"])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="leads-template.csv"'})


@app.route("/leads.csv")
def leads_export():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["name", "phone", "email", "language", "source", "interest", "stage", "lost_reason", "follow_up",
                     "consent", "post_id", "details", "added"])
    for lead in leads.sort_leads(leads.load()):
        # The phone is validated as +digits (no formula possible); everything else a person typed is defused.
        writer.writerow([_csv_safe(lead.get("name")), lead.get("phone", ""), _csv_safe(lead.get("email")),
                         lead.get("language", ""), lead.get("source", ""), lead.get("interest", ""),
                         leads.stage_of(lead), lead.get("lost_reason", ""), lead.get("follow_up", ""),
                         "yes" if lead.get("consent") else "no", lead.get("post_id", ""),
                         _csv_safe(lead.get("details")), lead.get("created_at", "")])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="leads.csv"'})


# --- queue editing -----------------------------------------------------------

# --- Setup check ---------------------------------------------------------------------------------

@app.route("/setup")
def setup_page():
    rows = setup_check.run_all()
    saved = setup_check.last_connection_test()
    can_test = bool(config.ANTHROPIC_API_KEY or (config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN))
    return render_template("setup.html", groups=setup_check.grouped(rows), summary=setup_check.summary(rows),
                           tested=saved["ago"] if saved else "", can_test=can_test)


@app.route("/setup/test", methods=["POST"])
def setup_test():
    results = setup_check.run_connection_tests()["results"]
    bad = sum(1 for r in results.values() if r["state"] != "done")
    if not results:
        flash("Nothing to test yet: add ANTHROPIC_API_KEY or the Facebook settings to .env first.", "error")
    elif bad:
        flash(f"Tested {len(results)} connection{'' if len(results) == 1 else 's'}: {bad} "
              f"{'needs' if bad == 1 else 'need'} attention (see below).", "error")
    else:
        flash(f"Tested {len(results)} connection{'' if len(results) == 1 else 's'}: all fine. Nothing was posted.",
              "success")
    return redirect(url_for("setup_page"))


@app.route("/setup/tick/<key>", methods=["POST"])
def setup_tick(key):
    if key not in setup_check.MANUAL:
        abort(404, "Unknown setup item.")
    done = request.form.get("done") == "1"
    setup_check.set_tick(key, done)
    flash("Marked as done." if done else "Marked as not done yet.", "success")
    return redirect(url_for("setup_page"))


# --- Facebook inbox ------------------------------------------------------------------------------

INBOX_TABS = (("new", "New"), ("added", "Added as leads"), ("dismissed", "Dismissed"))
INBOX_LIMIT = 100  # items shown at a time (newest first)


def _inbox_view(item: dict, titles: dict, lead_by_id: dict) -> dict:
    """An inbox item plus the display-only fields (underscore-prefixed) the template uses."""
    ext = str(item.get("ext_id") or "")
    post_id = item.get("post_item") or ""
    fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
    return {
        **item, "_kind_label": fb_inbox.KINDS[item["kind"]],
        "_name": item.get("from_name") or ("Facebook user" if item["kind"] != "leadform" else "Unnamed lead form"),
        "_when": _ago(item.get("at") or item.get("received_at")),
        "_post_title": titles.get(post_id, f"{post_id} (removed)") if post_id else "",
        "_lead": lead_by_id.get(item.get("lead_id") or ""),
        "_fb_url": (f"https://www.facebook.com/{ext}"
                    if item["kind"] == "comment" and re.fullmatch(r"[0-9_]+", ext) else ""),
        "_fields": [(str(k).replace("_", " ").capitalize(), v) for k, v in fields.items() if v],
    }


@app.route("/leads/inbox")
def leads_inbox():
    every = fb_inbox.load()
    status = request.args.get("status", "new")
    status = status if status in fb_inbox.STATUSES else "new"
    kind = request.args.get("kind", "")
    kind = kind if kind in fb_inbox.KINDS else ""
    titles = {p["id"]: p["title"] for p in _post_choices()}
    try:
        lead_by_id = {lead["id"]: lead for lead in leads.load()}
    except store.QueueError:
        lead_by_id = {}
    shown = fb_inbox.listing(every, status, kind)
    last = fb_inbox.last_delivery()
    return render_template(
        "leads_inbox.html", cards=[_inbox_view(i, titles, lead_by_id) for i in shown[:INBOX_LIMIT]],
        total_shown=len(shown), limit=INBOX_LIMIT, counts=fb_inbox.counts(every), status=status, kind=kind,
        tabs=INBOX_TABS, kinds=fb_inbox.KINDS, last_delivery=_ago(last) if last else "",
        missing=[n for n in ("FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN") if not getattr(config, n)],
        token_missing=[n for n in ("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN") if not getattr(config, n)],
    )


def _inbox_item_id(item_id: str) -> str:
    if not fb_inbox.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    return item_id


def _inbox_back():
    """Back to the same tab and filter the person was on."""
    status, kind = request.form.get("status", ""), request.form.get("kind", "")
    args = {}
    if status in fb_inbox.STATUSES and status != "new":
        args["status"] = status
    if kind in fb_inbox.KINDS:
        args["kind"] = kind
    return redirect(url_for("leads_inbox", **args))


@app.route("/leads/inbox/<item_id>/add", methods=["POST"])
def inbox_add(item_id):
    try:
        lead, created = fb_inbox.add_as_lead(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash(f'Added {lead["name"]} as a lead.' if created else
              f'{lead["name"]} was already one of your leads, so this was added to their history instead.', "success")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/dismiss", methods=["POST"])
def inbox_dismiss(item_id):
    if fb_inbox.dismiss([_inbox_item_id(item_id)]):
        flash("Dismissed. It stays under Dismissed if you change your mind.", "success")
    else:
        flash("That item was already handled.", "error")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/reopen", methods=["POST"])
def inbox_reopen(item_id):
    try:
        fb_inbox.reopen(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash("Put back among the new items.", "success")
    return _inbox_back()


@app.route("/leads/inbox/<item_id>/fetch", methods=["POST"])
def inbox_fetch(item_id):
    try:
        item = fb_inbox.fetch_details(_inbox_item_id(item_id))
    except fb_inbox.InboxError as e:
        flash(str(e), "error")
    else:
        flash(f"Got the answers from {item.get('from_name') or 'the lead form'}.", "success")
    return _inbox_back()


@app.route("/leads/inbox/dismiss-comments", methods=["POST"])
def inbox_dismiss_comments():
    done = fb_inbox.dismiss_new_comments()
    flash(f"Dismissed {done} new comment{'' if done == 1 else 's'}. Messages and lead forms were left alone."
          if done else "There were no new comments.", "success" if done else "error")
    return _inbox_back()


@app.route("/queue/add", methods=["POST"])
def queue_add():
    item_type = request.form.get("type", "")
    labels = {"topic": "Topic", "title": "Title", "price": "Price", "location": "Location"}
    values = {k: (_first_value(request.form, k) or "")
              for k in [*TEXT_FIELDS, *COUNT_FIELDS, "highlights", *PERMIT_FIELDS, "scheduled_for"]}
    values["type"] = item_type or "tip"

    if item_type not in store.VALID_TYPES:
        return _render_queue(["Choose what kind of post this is."], values, 400)

    item = {
        "id": f"{item_type}-{uuid.uuid4().hex[:8]}",
        "type": item_type,
        "status": "draft" if item_type in ("listing", "promotion") else "pending",
    }
    changes, _clear, errors = _parse_fields(request.form)
    item.update(changes)
    # Only the fields that belong to this type count (the form carries every type's inputs).
    keep = {"tip": ("topic",), "awareness": ("topic",),
            "listing": ("title", "price", "location", "bedrooms", "bathrooms", "highlights", *PERMIT_FIELDS),
            "promotion": ("title", "details", *PERMIT_FIELDS), "video": ("title",)}[item_type]
    for key in list(item):
        belongs_to_a_type = key in TEXT_FIELDS or key in COUNT_FIELDS or key in PERMIT_FIELDS or key == "highlights"
        if belongs_to_a_type and key not in keep:
            del item[key]

    errors += [f"{labels[f]} is required." for f in store.missing_fields(item)]
    saves, upload_errors = _collect_uploads(request.files, item_type)
    errors += upload_errors
    if item_type == "video" and not any(kind == "video" for kind, *_ in saves) and not upload_errors:
        errors.append("Choose a video file.")
    if errors:
        return _render_queue(errors, values, 400)

    item.update(_persist_uploads(saves, item["id"]))
    with store.transaction() as queue:
        queue.append(item)
    label = item.get("title") or item.get("topic")
    message = f"Added \"{label}\" as {item['status']}."
    if item.get("scheduled_for"):
        message += f" Scheduled for {schedule.label(schedule.at(item))} (UAE time)."
    flash(message, "success")
    return redirect(url_for("queue_page", item=item["id"]))


@app.route("/queue/<item_id>/edit", methods=["POST"])
def queue_edit(item_id):
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")

    changes, clear, errors = _parse_fields(request.form, current=item)
    candidate = {**item, **changes}
    for key in clear:
        candidate.pop(key, None)
    labels = {"topic": "Topic", "title": "Title", "price": "Price", "location": "Location"}
    errors += [f"{labels[f]} can't be empty." for f in store.missing_fields(candidate)]

    new_status = request.form.get("status", "").strip()
    if new_status and new_status != item.get("status") and new_status not in store.USER_STATUSES:
        errors.append(f"'{new_status}' isn't a status you can set by hand.")
    saves, upload_errors = _collect_uploads(request.files, item["type"])
    errors += upload_errors
    if errors:
        return _fail(" ".join(errors), item_id)

    if "scheduled_for" in changes and (new_status or item.get("status")) not in schedule.STATUSES:
        del changes["scheduled_for"]  # only drafts and pending posts can wait for a time
    if new_status and new_status != item.get("status"):
        changes["status"] = new_status
        clear += ["attempts", "last_error", "claimed_at"]  # a manual status change is a fresh start
        if new_status == "pending":
            clear.append("ig_error")
    upload_fields = _persist_uploads(saves, item_id)
    if "photos" in upload_fields:
        clear.append("photo")  # superseded by the gallery list
    changes.update(upload_fields)

    try:
        store.update_item(item_id, changes, remove=clear)
    except store.QueueError as e:
        return _fail(str(e), item_id)
    flash(f"Saved {item_id}.", "success")
    saved = store.find_item(store.load_queue(), item_id) or {}
    if saved.get("status") == "pending" and (waiting := permits.problem(saved)):
        flash(f"{waiting} This ad won't be posted until it has a valid ad permit.", "info")
    if "scheduled_for" in changes and saved.get("status") == "pending":
        flash(f"Scheduled for {schedule.label(schedule.at(saved))} (UAE time). It won't go out before then.", "info")
    return redirect(url_for("queue_page", item=item_id))


@app.route("/queue/<item_id>/delete", methods=["POST"])
def queue_delete(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    with store.transaction() as queue:
        remaining = [i for i in queue if i.get("id") != item_id]
        found = len(remaining) != len(queue)
        queue[:] = remaining
    if found:
        flash(f"Deleted {item_id}.", "success")
    else:
        flash(f"{item_id} not found - nothing deleted.", "error")
    return redirect(url_for("queue_page"))


@app.route("/queue/<item_id>/duplicate", methods=["POST"])
def queue_duplicate(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    try:
        clone = store.duplicate_item(item_id)
    except store.QueueError as e:
        return _fail(str(e))
    flash(f"Made a draft copy: {clone['id']}. Check the details, then set it to pending.", "success")
    return redirect(url_for("queue_page", item=clone["id"]))


@app.route("/queue/<item_id>/move-to-front", methods=["POST"])
def queue_move_to_front(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    try:
        store.move_to_front(item_id)
    except store.QueueError as e:
        return _fail(str(e), item_id)
    flash(f"{item_id} will be the next post to go out.", "success")
    return _after("queue_page", item=item_id)


@app.route("/queue/<item_id>/approve", methods=["POST"])
def queue_approve(item_id):
    try:
        approvals.approve(item_id)
    except store.QueueError as e:
        return _fail(str(e))
    except approvals.ApprovalError as e:
        flash(f"Not approved: {e}", "error")
    else:
        flash(f"Approved {item_id}. It will go out in its turn with exactly this text and poster; "
              "change anything and it needs approving again.", "success")
    return _after("queue_page", item=item_id)


@app.route("/queue/<item_id>/revoke", methods=["POST"])
def queue_revoke(item_id):
    if approvals.revoke_many([item_id]):
        flash(f"Approval for {item_id} taken back.", "success")
    else:
        flash(f"{item_id} had no approval to take back.", "error")
    return _after("queue_page", item=item_id)


@app.route("/queue/bulk", methods=["POST"])
def queue_bulk():
    ids = [i for i in request.form.getlist("ids") if store.ID_PATTERN.match(i)]
    action = request.form.get("action", "")
    back = request.form.get("back", "")
    target = url_for("queue_page") + (f"?{back}" if back and _SAFE_QUERY.match(back) else "")
    if not ids:
        flash("Select at least one post first.", "error")
        return redirect(target)
    if action == "delete":
        done, skipped = store.bulk_delete(ids)
        verb = "Deleted"
    elif action in ("pending", "draft"):
        done, skipped = store.bulk_set_status(ids, action)
        verb = f"Set to {action}:"
    elif action == "approve":
        done, skipped = approvals.approve_many(ids)
        verb = "Approved"
    elif action == "revoke":
        done, skipped = approvals.revoke_many(ids), []
        verb = "Took back approval for"
    else:
        flash("Choose an action for the selected posts.", "error")
        return redirect(target)
    message = f"{verb} {len(done)} post(s)." if done else "Nothing changed."
    if skipped:
        message += "\nSkipped: " + "; ".join(f"{i} ({why})" for i, why in skipped)
    flash(message, "success" if done else "error")
    return redirect(target)


# --- schedule ------------------------------------------------------------------------------------

SCHEDULE_GAPS = ((1, "every day"), (2, "every 2 days"), (3, "every 3 days"), (7, "every week"))
SCHEDULE_HOUR = 18  # the suggested time of day for a new batch: early evening in the UAE


@app.route("/schedule")
def schedule_page():
    items, _ = _all_items()
    moment = schedule.now()
    first = (moment + timedelta(days=1)).replace(hour=SCHEDULE_HOUR, minute=0, second=0, microsecond=0)
    booked = [schedule.at(i) for i in schedule.upcoming(items)]
    follows = None   # the suggestion starts the day after the last scheduled post, so a new batch never double-books
    if booked:
        after_last = (max(booked) + timedelta(days=1)).replace(hour=SCHEDULE_HOUR, minute=0, second=0, microsecond=0)
        if after_last > first:
            first, follows = after_last, schedule.label(max(booked))
    return render_template(
        "schedule.html", days=schedule.days(items), stale=schedule.stale(items),
        unscheduled=schedule.unscheduled(items), summary=schedule.summary(items), gaps=SCHEDULE_GAPS,
        start=first.strftime(schedule.INPUT_FORMAT), earliest=moment.strftime(schedule.INPUT_FORMAT),
        follows=follows, now_label=f"{moment:%A} {moment.day} {moment:%B}, {moment:%H:%M}",
    )


@app.route("/schedule/spread", methods=["POST"])
def schedule_spread():
    ids = [i for i in request.form.getlist("ids") if store.ID_PATTERN.match(i)]
    if not ids:
        flash("Tick at least one post first.", "error")
        return redirect(url_for("schedule_page"))
    try:
        typed = request.form.get("start", "")
        if not typed.strip():
            raise schedule.ScheduleError("Choose when the first post should go out.")
        start = schedule.parse(schedule.clean(typed))
        try:
            every = int(request.form.get("every", ""))
        except ValueError:
            every = 0  # spread() turns this into a clear message
        done, skipped = schedule.spread(ids, start, every)
    except schedule.ScheduleError as e:
        flash(str(e), "error")
        return redirect(url_for("schedule_page"))
    if done:
        last = start + timedelta(days=every * (len(done) - 1))
        message = f"Scheduled {len(done)} post{'' if len(done) == 1 else 's'}: the first {schedule.label(start)}"
        message += f", the last {schedule.label(last)}." if len(done) > 1 else "."
    else:
        message = "Nothing scheduled."
    if skipped:
        message += "\nSkipped: " + "; ".join(f"{i} ({why})" for i, why in skipped)
    flash(message, "success" if done else "error")
    return redirect(url_for("schedule_page"))


@app.route("/schedule/clear", methods=["POST"])
def schedule_clear_all():
    cleared = schedule.clear_many([i["id"] for i in store.load_queue() if "scheduled_for" in i and i.get("id")])
    if cleared:
        flash(f"Removed the schedule from {len(cleared)} post{'' if len(cleared) == 1 else 's'}. They go out in their "
              "normal turn again.", "success")
    else:
        flash("No post had a schedule.", "error")
    return redirect(url_for("schedule_page"))


@app.route("/queue/<item_id>/unschedule", methods=["POST"])
def queue_unschedule(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    if schedule.clear_many([item_id]):
        flash(f"Schedule removed from {item_id}. It goes out in its normal turn.", "success")
    else:
        flash(f"{item_id} had no schedule to remove.", "error")
    return _after("queue_page", item=item_id)


@app.route("/queue/generate-posters", methods=["POST"])
def queue_generate_posters():
    """Write the copy and draw the poster for pending posts that don't have one, so they can be reviewed
    before they go out. Saves the copy on each post (see generate_posters.py). Posts nothing."""
    lines: list[str] = []
    try:
        summary = generate_posters.run(limit=GENERATE_BATCH, log=lines.append)
    except Exception as e:
        flash(f"Couldn't make posters: {e}", "error")
        return _after("queue_page")
    made, failed = len(summary["done"]), summary["failed"]
    if not made and not failed and not summary["skipped"]:
        flash("Every pending post already has a poster.", "success")
        return _after("queue_page")
    message = f"Made {made} poster{'' if made == 1 else 's'}."
    if failed:
        message += "\nFailed: " + "; ".join(f"{i} ({why})" for i, why in failed)
    if summary["remaining"]:
        message += f"\n{summary['remaining']} more still need one - press the button again."
    flash(message, "error" if failed else "success")
    return _after("queue_page")


@app.route("/queue/<item_id>/design", methods=["GET", "POST"])
def queue_design(item_id):
    """Poster editor: pick a template/theme/font, tweak the generated text,
    and re-render as many times as you want before it ever posts. Every
    render here also saves - post_item_now()/run() then use the saved
    copy_override instead of asking Claude again."""
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")

    def layouts_for(language: str) -> dict:
        if item["type"] == "listing":
            return poster_generator.LISTING_TEMPLATES
        return {k: v for k, v in poster_generator.TEXT_CARD_TEMPLATES.items()
                if language != "ar" or k in poster_generator.ARABIC_TEMPLATES}

    # What this post is drawn with right now (the language needs the saved copy: no Arabic headline, no Arabic poster).
    saved_copy = item.get("copy_override") or {}
    current_style = poster_generator.style_for(item, poster_generator.language_for(item, saved_copy))

    def pick(field: str, allowed):
        value = request.form.get(field)
        return value if value in allowed else current_style[field]

    if request.method == "POST":
        item["theme"] = pick("theme", poster_generator.THEMES)
        item["font"] = pick("font", poster_generator.FONT_PAIRS)
        if item["type"] in poster_generator.ARABIC_TYPES:
            asked = request.form.get("poster_language", "")
            valid = asked in poster_generator.POSTER_LANGUAGES
            item["poster_language"] = asked if valid else poster_generator.language_choice(item)

        if request.form.get("action") == "regenerate_ai":
            try:
                item["copy_override"] = content_generator.generate_copy(item)
                flash("Generated fresh copy with Claude.", "success")
            except Exception as e:
                flash(f"AI regenerate failed: {e}", "error")
        else:
            def field(name: str, limit: int) -> str:
                return request.form.get(name, "").strip()[:limit]
            tags = [h.strip().lstrip("#") for h in request.form.get("hashtags", "").split(",") if h.strip()]
            item["copy_override"] = {
                "headline": field("headline", 200),
                "body": field("body", 400),
                "caption": field("caption", 4000),
                "caption_ar": field("caption_ar", 4000),
                "hashtags": tags[:15],
                "headline_ar": field("headline_ar", 200),
                "body_ar": field("body_ar", 400),
            }

        # Now the copy is known, so is the language the poster can really be drawn in, and the layouts that suit it.
        language = poster_generator.language_for(item, item.get("copy_override") or {})
        current_style = poster_generator.style_for(item, language)
        item["template"] = pick("template", layouts_for(language))

        if (item.get("copy_override") or {}).get("headline"):
            try:
                poster_generator.generate_poster(item, item["copy_override"])
            except Exception as e:
                flash(f"Poster render failed: {e}", "error")
        else:
            flash('Add a headline (or click "Regenerate with AI") before generating a poster.', "error")

        # Only the design fields are written back, so edits made elsewhere while the
        # (slow) render ran - status, photos, other items - are not overwritten.
        store.update_item(item_id, {k: item[k] for k in ("template", "theme", "font", "poster_language") if k in item}
                          | ({"copy_override": item["copy_override"]} if "copy_override" in item else {}))

    elif not content_generator.usable_override(item) and request.headers.get("Sec-Fetch-Site") != "cross-site":
        # No usable draft yet (first visit, or a past AI-seed attempt that failed and
        # left it blank/half-filled) - seed a real AI draft so there's something to look at and tweak.
        try:
            item["copy_override"] = content_generator.generate_copy(item)
            poster_generator.generate_poster(item, item["copy_override"])
            store.update_item(item_id, {"copy_override": item["copy_override"]})
        except Exception as e:
            flash(f"Could not generate initial copy: {e}", "error")

    renders = poster_generator.renders_for(item_id)
    item["_title"] = str(item.get("title") or item.get("topic") or item_id)
    copy = item.get("copy_override") or {}
    language = poster_generator.language_for(item, copy)
    asked_arabic = poster_generator.language_choice(item) == "ar"
    return render_template(
        "design.html",
        item=item,
        copy=copy,
        poster_filename=renders[0].name if renders else None,
        style=poster_generator.style_for(item, language),
        language=language, language_choice=poster_generator.language_choice(item),
        can_choose_language=item["type"] in poster_generator.ARABIC_TYPES,
        arabic_note=poster_generator.arabic_problem(item, copy) if asked_arabic and language != "ar" else None,
        poster_languages=poster_generator.POSTER_LANGUAGES,
        layout_options=layouts_for(language),
        themes=poster_generator.THEMES,
        fonts=poster_generator.FONT_PAIRS,
    )


# --- runs --------------------------------------------------------------------

def _output(lines: list[str]) -> str:
    return "\n".join(lines)


@app.route("/run/test-instagram", methods=["POST"])
def run_test_instagram():
    try:
        ig_id = facebook_poster.get_instagram_account_id()
        flash(f"Instagram is connected — account id {ig_id}. Photo posts will also go there automatically.", "success")
    except Exception as e:
        flash(f"Instagram isn't posting yet: {e}", "error")
    return _after("settings_page")


@app.route("/run/dry-run", methods=["POST"])
def run_dry():
    lines: list[str] = []
    try:
        run_cycle.run_and_record(dry_run=True, log=lines.append)
        flash("Dry run finished:\n" + _output(lines), "success")
    except Exception as e:
        flash("Dry run failed: " + str(e) + "\n" + _output(lines), "error")
    return _after("index")


@app.route("/run/live", methods=["POST"])
def run_live():
    lines: list[str] = []
    try:
        run_cycle.run_and_record(dry_run=False, log=lines.append)
        flash("Run finished:\n" + _output(lines), "success")
    except Exception as e:
        flash("Live run failed: " + str(e) + "\n" + _output(lines), "error")
    return _after("index")


@app.route("/run/undo", methods=["POST"])
def run_undo():
    try:
        flash(undo_last_post.undo_last(), "success")
    except Exception as e:
        flash("Undo failed: " + str(e), "error")
    return _after("index")


@app.route("/run/refresh-metrics", methods=["POST"])
def run_refresh_metrics():
    lines: list[str] = []
    try:
        refresh_metrics.refresh(log=lines.append)
        flash(_output(lines) or "No posts to refresh.", "success")
    except Exception as e:
        flash("Refresh failed: " + str(e) + "\n" + _output(lines), "error")
    return _after("history_page")


@app.route("/run/sync-listings", methods=["POST"])
def run_sync_listings():
    try:
        if not (config.PMS_API_URL and config.PMS_API_KEY):
            flash("PMS sync isn't configured - set PMS_API_URL and PMS_API_KEY in .env first.", "error")
            return _after("index")
        summary = sync_listings.pull()
        flash(
            f"PMS sync: {summary['seen']} vacant unit(s) seen — {summary['added']} added, "
            f"{summary['updated']} updated, {summary['withdrawn']} withdrawn"
            + (f", {summary['reactivated']} re-activated" if summary["reactivated"] else "")
            + (f", {summary['skipped_invalid']} skipped (incomplete data)" if summary["skipped_invalid"] else "")
            + ".",
            "success",
        )
    except Exception as e:
        flash("PMS sync failed: " + str(e), "error")
    return _after("index")


@app.route("/queue/<item_id>/post-now", methods=["POST"])
def queue_post_now(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    lines: list[str] = []
    try:
        result = run_cycle.post_item_now(item_id, dry_run=False, log=lines.append)
        msg = f"Posted {item_id} to Facebook: {result['fb_post_id']}"
        if result.get("ig_post_id"):
            msg += f"\nAlso posted to Instagram: {result['ig_post_id']}"
        elif result.get("ig_error"):
            msg += f"\nInstagram post skipped: {result['ig_error']}"
        flash(msg, "success")
    except Exception as e:
        flash(f"Posting {item_id} failed: {e}", "error")
    return _after("queue_page", item=item_id)


@app.route("/queue/<item_id>/preview", methods=["POST"])
def queue_preview(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    try:
        result = run_cycle.post_item_now(item_id, dry_run=True)
        note = f" Poster: {result['poster_path'].name}" if result["poster_path"] else " (video - no poster)"
        flash(f"Preview of {item_id}:{note}\n\n{result['final_caption']}", "success")
    except Exception as e:
        flash(f"Preview of {item_id} failed: {e}", "error")
    return _after("queue_page", item=item_id)


# --- files -------------------------------------------------------------------

@app.route("/posters/<path:filename>")
def poster_file(filename):
    return send_from_directory(config.OUTPUT_DIR, filename)


@app.route("/thumbs/<path:filename>")
def thumb_file(filename):
    """Small JPEG of a poster for the queue grid (created on first request)."""
    source = safe_join(str(config.OUTPUT_DIR), filename)
    if not source or Path(source).parent != Path(config.OUTPUT_DIR) or not source.endswith(".png"):
        abort(404)
    thumb = poster_generator.ensure_thumb(Path(source))
    if thumb is None:
        abort(404)
    return send_from_directory(thumb.parent, thumb.name, max_age=300)


@app.route("/photos/<path:filename>")
def photo_file(filename):
    return send_from_directory(config.PHOTOS_DIR, filename)


@app.route("/videos/<path:filename>")
def video_file(filename):
    return send_from_directory(config.VIDEOS_DIR, filename)


@app.route("/logo.png")
def static_logo():
    return send_from_directory(config.LOGO_PATH.parent, config.LOGO_PATH.name)


if __name__ == "__main__":
    app.run(host=config.DASHBOARD_HOST, port=config.DASHBOARD_PORT, debug=config.DASHBOARD_DEBUG)
