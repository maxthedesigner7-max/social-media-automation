"""Every test runs against a throwaway copy of the project layout with no
credentials and no network - a test can never touch real data or post anything."""
import os

# Must be set before `config` (and therefore dashboard_app) is first imported.
os.environ["DASHBOARD_SECRET_KEY"] = "test-secret-key"

import json
from types import SimpleNamespace

import pytest
from PIL import Image

import config


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    for name, rel in {
        "CONTENT_QUEUE_PATH": "content/content_queue.json",
        "POSTED_LOG_PATH": "logs/posted_log.csv",
        "LAST_RUN_PATH": "logs/last_run.json",
        "METRICS_PATH": "logs/metrics_refreshed.json",
        "PACK_UNDO_PATH": "logs/pack_undo.json",
        "SETUP_CHECK_PATH": "logs/setup_check.json",
        "PMS_SYNC_PATH": "logs/pms_sync.json",
        "JOBS_PATH": "logs/jobs.json",
        "SETTINGS_PATH": "content/settings.json",
        "WHATSAPP_PATH": "content/whatsapp.json",
        "LEADS_PATH": "content/leads.json",
        "FB_INBOX_PATH": "content/fb_inbox.json",
        "WA_TOKEN_PATH": ".wa_bridge_token",
        "WA_LOCK_PATH": ".wa_auto.lock",
        "LOCK_PATH": ".store.lock",
        "OUTPUT_DIR": "output/posters",
        "PHOTOS_DIR": "content/photos",
        "LIBRARY_DIR": "content/library",
        "VIDEOS_DIR": "content/videos",
        "DASHBOARD_SECRET_KEY_PATH": ".dashboard_secret",
    }.items():
        monkeypatch.setattr(config, name, tmp_path / rel)
    for name in ("ANTHROPIC_API_KEY", "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN", "FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN",
                 "PMS_API_URL", "PMS_API_KEY",
                 "DASHBOARD_USERNAME", "DASHBOARD_PASSWORD"):
        monkeypatch.setattr(config, name, "" if name.startswith("PMS_API_URL") else None)
    monkeypatch.setattr(config, "DASHBOARD_ALLOWED_HOSTS", [])
    monkeypatch.setattr(config, "WA_BRIDGE_URL", "")  # the WhatsApp helper is off in tests unless a test turns it on
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "brand")  # deterministic looks; rotation is tested explicitly
    return tmp_path


@pytest.fixture(autouse=True)
def jobs_inline(isolated_project):
    """Background jobs run at once, in the request, so a test sees a button's result on the next page. The tests of
    the job runner itself (test_jobs*.py) switch INLINE off to exercise the real worker threads."""
    import jobs
    jobs.reset()
    jobs.INLINE = True
    yield
    jobs.INLINE = True
    jobs.reset()


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to make a real network request")
    monkeypatch.setattr("requests.sessions.Session.request", refuse)


@pytest.fixture
def queue_file(isolated_project):
    """Helpers to seed and read back the queue."""
    def write(items):
        config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True, exist_ok=True)
        config.CONTENT_QUEUE_PATH.write_text(json.dumps(items), encoding="utf-8")

    def read():
        return json.loads(config.CONTENT_QUEUE_PATH.read_text(encoding="utf-8"))

    return SimpleNamespace(write=write, read=read)


@pytest.fixture
def tip():
    def make(item_id="tip-1", **extra):
        return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic for {item_id}", **extra}
    return make


@pytest.fixture
def png_bytes():
    import io
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()

