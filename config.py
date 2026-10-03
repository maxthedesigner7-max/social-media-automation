"""Brand and environment configuration for the Swiss Properties LLC social automation."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent

# --- Brand identity (pulled from swissproperties.ae) ---
BRAND_NAME = "Swiss Properties LLC"
TAGLINE = "Real Estate Agency — Ajman, UAE"
PHONE = "+971 55 187 2442"
EMAIL = "contact@swissproperties.ae"
WEBSITE = "swissproperties.ae"
WHATSAPP_LINK = "https://wa.me/971551872442"

LOGO_PATH = BASE_DIR / "assets" / "logo.png"

# --- Brand colors (from the site's Tailwind theme) ---
COLOR_NAVY = (17, 24, 39)           # gray-900 / navy-900
COLOR_WHITE = (255, 255, 255)

# --- Poster output ---
POSTER_SIZE = (1080, 1080)
OUTPUT_DIR = BASE_DIR / "output" / "posters"
POSTERS_KEPT_PER_ITEM = 5  # older renders of the same queue item are pruned
# "rotate": posts without an explicit style get varied, curated looks; "brand": always the default look.
# Can also be changed on the dashboard's Settings page (that choice wins over this).
POSTER_STYLE_DEFAULT = os.environ.get("POSTER_STYLE", "rotate")

# --- Content queue / logging ---
CONTENT_QUEUE_PATH = BASE_DIR / "content" / "content_queue.json"
POSTED_LOG_PATH = BASE_DIR / "logs" / "posted_log.csv"
LAST_RUN_PATH = BASE_DIR / "logs" / "last_run.json"
METRICS_PATH = BASE_DIR / "logs" / "metrics_refreshed.json"  # when engagement was last fetched
PACK_UNDO_PATH = BASE_DIR / "logs" / "pack_undo.json"  # the looks posts had before the last "restyle with a pack"
SETUP_CHECK_PATH = BASE_DIR / "logs" / "setup_check.json"  # the last "Test connections" result (never holds a secret)
PMS_SYNC_PATH = BASE_DIR / "logs" / "pms_sync.json"  # how the last PMS listing sync went (never holds a secret)
JOBS_PATH = BASE_DIR / "logs" / "jobs.json"  # recent background jobs started from the dashboard (secrets redacted)
SETTINGS_PATH = BASE_DIR / "content" / "settings.json"  # choices made in the dashboard (poster style mode, ...)
WHATSAPP_PATH = BASE_DIR / "content" / "whatsapp.json"  # WhatsApp groups (git-ignored: invite links)
LEADS_PATH = BASE_DIR / "content" / "leads.json"  # the marketing CRM (git-ignored: personal details)
FB_INBOX_PATH = BASE_DIR / "content" / "fb_inbox.json"  # Facebook comments/messages/lead forms to triage (git-ignored)
LOCK_PATH = BASE_DIR / ".store.lock"
# WhatsApp link (wa_bridge/): a local-only helper process the dashboard talks to. Blank URL = feature switched off.
WA_BRIDGE_URL = os.getenv("WA_BRIDGE_URL", "http://127.0.0.1:5057").strip()
WA_TOKEN_PATH = BASE_DIR / ".wa_bridge_token"  # shared secret between the dashboard and the helper
WA_LOCK_PATH = BASE_DIR / ".wa_auto.lock"  # one automatic-sending run at a time
POSTED_LOG_FIELDS = [
    "timestamp_utc", "id", "type", "fb_post_id", "ig_post_id", "poster_path", "caption",
    "likes", "comments", "shares", "deleted_at",
    # The look the poster was drawn with, so Performance can say which looks do best (blank for videos).
    "poster_template", "poster_theme", "poster_font", "poster_language",
]
PHOTOS_DIR = BASE_DIR / "content" / "photos"
LIBRARY_DIR = BASE_DIR / "content" / "library"   # your own photos that text posters can use as backgrounds
VIDEOS_DIR = BASE_DIR / "content" / "videos"

# An item that fails to post this many times in a row is parked as "failed"
# (visible in the dashboard) instead of being retried forever.
MAX_ATTEMPTS = 3

# --- Anthropic (caption + copy generation) ---
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
# Sonnet 5 is Anthropic's documented recommendation for high-volume production
# workloads like a 24/7 posting bot; bump to claude-opus-5 in .env if you want
# higher-quality copy and don't mind ~2.5x the cost per call.
CAPTION_MODEL = os.environ.get("CAPTION_MODEL", "claude-sonnet-5")
ANTHROPIC_TIMEOUT_SECONDS = 90.0

# --- Facebook Graph API ---
FB_PAGE_ID = os.environ.get("FB_PAGE_ID")
FB_PAGE_ACCESS_TOKEN = os.environ.get("FB_PAGE_ACCESS_TOKEN")
FB_GRAPH_API_VERSION = "v25.0"
# Lead capture (fb_webhook.py): the one process that is meant to be reachable from the internet (through a tunnel).
# The app secret signs what Facebook sends; the verify token answers Facebook's one-time handshake. Both are secrets.
FB_APP_SECRET = os.environ.get("FB_APP_SECRET")
FB_WEBHOOK_VERIFY_TOKEN = os.environ.get("FB_WEBHOOK_VERIFY_TOKEN")
FB_WEBHOOK_HOST = os.environ.get("FB_WEBHOOK_HOST", "127.0.0.1")
FB_WEBHOOK_PORT = int(os.environ.get("FB_WEBHOOK_PORT", "5060"))

# --- Dashboard ---
# Auth is optional (unset = no login prompt, fine for localhost-only use).
DASHBOARD_USERNAME = os.environ.get("DASHBOARD_USERNAME")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD")
DASHBOARD_SECRET_KEY = os.environ.get("DASHBOARD_SECRET_KEY")  # unset -> generated once, see dashboard_app
DASHBOARD_SECRET_KEY_PATH = BASE_DIR / ".dashboard_secret"
DASHBOARD_HOST = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
DASHBOARD_PORT = int(os.environ.get("DASHBOARD_PORT", "5055"))
# The Werkzeug debugger allows remote code execution - off unless explicitly asked for.
DASHBOARD_DEBUG = os.environ.get("DASHBOARD_DEBUG", "").lower() in ("1", "true", "yes")
# Extra Host header values to accept (comma-separated), for when the dashboard
# sits behind a reverse proxy on a real domain. localhost/127.0.0.1/[::1] are always allowed.
DASHBOARD_ALLOWED_HOSTS = [
    h.strip().lower() for h in os.environ.get("DASHBOARD_ALLOWED_HOSTS", "").split(",") if h.strip()
]
DASHBOARD_MAX_UPLOAD_MB = 512

# --- PMS listings feed (optional - unset means listings stay fully manual) ---
PMS_API_URL = os.environ.get("PMS_API_URL", "").rstrip("/")
PMS_API_KEY = os.environ.get("PMS_API_KEY")


def require_env(*names: str) -> None:
    """Fail fast and clearly if required secrets are missing from .env."""
    # Read the module-level values (loaded from .env at import) so overrides
    # made on this module - including in tests - are honored.
    missing = [n for n in names if not globals().get(n)]
    if missing:
        raise RuntimeError(
            f"Missing required environment variable(s): {', '.join(missing)}. "
            f"Copy .env.example to .env and fill them in."
        )
