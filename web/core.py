"""The Flask app itself: its settings, the security every request goes through (Host check, CSRF, sign-in,
headers), error pages, what every template can use, and the sign-in pages."""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for
from markupsafe import Markup, escape
from werkzeug.exceptions import NotFound, RequestEntityTooLarge

import arabic
import config
import replies
import fb_inbox
import leads
import store

from web.common import load_last_run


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

# templates/ and static/ are in the project folder, one level up from this package.
app = Flask(__name__, root_path=str(Path(__file__).resolve().parent.parent))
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


# --- text and buttons in templates -----------------------------------------------------------------

def text_attrs(value) -> Markup:
    """For text someone typed or Claude wrote: dir="auto", so Arabic runs right to left with its punctuation where it
    belongs, and lang="ar" when it is mostly Arabic, so a screen reader reads it with an Arabic voice."""
    return Markup(' dir="auto" lang="ar"' if arabic.mostly_arabic(value) else ' dir="auto"')


# Buttons whose action takes a while (Claude, Facebook, the property system, the WhatsApp helper, drawing a poster):
# what the button says while it works, and what a screen reader is told. The page reloads with the result.
# Keyed by endpoint, or "endpoint:variant" where one endpoint does different things.
BUSY = {
    "run_dry": ("Running…", "Doing a dry run. Nothing is posted; the result appears here when it is done."),
    "run_live": ("Posting…", "Posting to Facebook and Instagram. This can take up to a minute."),
    "queue_post_now": ("Posting…", "Posting to Facebook and Instagram. This can take up to a minute."),
    "run_undo": ("Deleting…", "Deleting the last post from Facebook and Instagram."),
    "run_sync_listings": ("Syncing…", "Fetching vacant units from the property system."),
    "run_test_instagram": ("Testing…", "Checking the Instagram connection."),
    "run_refresh_metrics": ("Fetching…", "Fetching likes, comments and shares from Facebook. This can take a while."),
    "queue_preview": ("Preparing…", "Preparing the preview. Nothing is posted."),
    "queue_generate_posters": ("Making posters…",
                               "Writing the copy and drawing the posters. This can take a minute or two."),
    "setup_test": ("Testing…", "Testing the connections to Claude, Facebook and Instagram."),
    "queue_set_style": ("Applying…", "Redrawing the poster in this look."),
    "queue_design:update": ("Drawing…", "Redrawing the poster."),
    "queue_design:regenerate_ai": ("Writing…", "Asking Claude for a new draft. This can take a few seconds."),
    "whatsapp_link_start": ("Starting…", "Starting the WhatsApp link. The QR code appears in a few seconds."),
    "whatsapp_auto_run:live": ("Starting…", "Starting to send to the chosen groups."),
    "whatsapp_auto_run:dry": ("Checking…", "Working out what would be sent. Nothing is sent."),
    "whatsapp_alert_test": ("Sending…", "Sending a test alert to the group."),
    "leads_import": ("Importing…", "Importing the leads from the file."),
    "inbox_fetch": ("Fetching…", "Fetching the details from Facebook."),
    "queue_move": ("Moving…", "Moving the post to its new day and time."),
}


def busy_attrs(action: str) -> Markup:
    """data-busy and data-busy-note for a slow action's submit button (nothing for a quick one); app.js uses them."""
    found = BUSY.get(action)
    return Markup(' data-busy="%s" data-busy-note="%s"') % found if found else Markup("")


app.jinja_env.globals.update(text_attrs=text_attrs, busy_attrs=busy_attrs, whatsapp_link=replies.whatsapp_link,
                              reply_languages=replies.LANGUAGES)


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
            version = int((Path(app.static_folder or "") / path).stat().st_mtime)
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
        "attention_count": attention, "shell_last_run": load_last_run(),
        "pending_count": statuses.count("pending"), "nav": section_nav(request.endpoint),
    }


# --- navigation ----------------------------------------------------------------------------------

# Five sections across the top, each with its own tabs. (key, label, where the section's
# tab goes, its tabs as (label, endpoint)). Every page is placed by its endpoint.
NAV_SECTIONS = (
    ("home", "Home", "index", ()),
    ("posts", "Posts", "queue_page", (("Queue", "queue_page"), ("Calendar", "schedule_page"),
                                      ("Looks", "styles_page"), ("Packs", "packs_page"), ("Photos", "photos_page"))),
    ("leads", "Leads", "leads_page", (("Pipeline", "leads_page"), ("Facebook inbox", "leads_inbox"),
                                      ("Import", "leads_import"))),
    ("performance", "Performance", "analytics_page", (("Numbers", "analytics_page"), ("Posted posts", "history_page"))),
    ("settings", "Settings", "setup_page", (("Setup check", "setup_page"), ("Posting rules", "settings_page"),
                                           ("Channels", "channels_page"), ("Brand & display", "settings_display"))),
)
# Pages that aren't tabs themselves, and the tab they belong under (a post's editor under Queue, and so on).
NAV_PLACES = {
    "queue_design": "queue_page", "queue_preview_page": "queue_page", "whatsapp_send": "queue_page",
    "pack_page": "packs_page",
    "lead_detail": "leads_page", "lead_new": "leads_page",
    "whatsapp_page": "channels_page", "whatsapp_import": "channels_page",
    "jobs_page": "index", "job_page": "index",
}


def section_nav(endpoint: str | None) -> dict:
    """The top tabs and the current section's tabs, each marked current or not, for the page at `endpoint`."""
    tab = NAV_PLACES.get(endpoint or "", endpoint)
    here = next((key for key, _, first, tabs in NAV_SECTIONS
                 if tab == first or any(tab == ep for _, ep in tabs)), None)
    # A section with its own tabs is the current *item* ("true"); the page itself is its current tab ("page"). A
    # tab-less section is the current page only on its own page; on a page placed under it, it's the current item.
    sections = [{"key": key, "label": label, "endpoint": first,
                 "current": ("true" if tabs or endpoint != first else "page") if key == here else None}
                for key, label, first, tabs in NAV_SECTIONS]
    section = next((s for s in NAV_SECTIONS if s[0] == here), None)
    tabs = [{"label": label, "endpoint": ep, "current": ep == tab} for label, ep in (section[3] if section else ())]
    return {"sections": sections, "tabs": tabs, "section": section[1] if section else ""}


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
