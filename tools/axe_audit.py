"""Audit every dashboard page with axe-core, the standard automated accessibility checker.

    .venv/bin/python tools/axe_audit.py --axe /path/to/axe-core/axe.min.js

then open http://127.0.0.1:5098/__audit in a browser. It checks each page against WCAG 2.2 A/AA and axe's best
practices, at desktop and phone width, in the light, dark and high-contrast themes, and lists what it finds.

It runs a throwaway copy of the dashboard: a COPY of content/, output/ and logs/ in a temporary folder, with a
sample lead, Facebook inbox items and a WhatsApp group added so their pages have something to show, no keys, and
the WhatsApp helper off. Nothing in the project changes. axe-core isn't part of the project (it is a development
tool); point --axe (or AXE_CORE) at an axe.min.js, e.g. from `npm install axe-core` in any folder. It is served
from the copy itself, so the dashboard's Content-Security-Policy lets it load.

This doesn't replace trying the dashboard with a screen reader (VoiceOver: Cmd+F5 on a Mac) and a keyboard alone.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
PORT = 5098

# Every GET page of the dashboard is audited, or listed here with why it isn't (tests keep this list honest).
NOT_PAGES = {
    "history_export": "a CSV download", "leads_export": "a CSV download", "leads_template": "a CSV download",
    "static_logo": "an image", "photo_file": "a file", "poster_file": "a file", "thumb_file": "a file",
    "video_file": "a file", "static": "a file", "style_preview": "an image",
    "queue_look_thumbnail": "an image", "queue_font_sample": "an image", "library_thumb": "an image",
    "library_file": "a file",
    "whatsapp_link_status": "JSON for the page's own script", "job_status": "JSON for the page's own script",
    "whatsapp_import": "needs the WhatsApp helper running; without it, it goes back to the WhatsApp page",
}


def audit_pages(post_id: str, lead_id: str, job_id: str) -> list[str]:
    """The pages to audit, with the sample post, lead and background job filled in."""
    return [
        "/jobs", f"/jobs/{job_id}",
        "/", "/queue", "/queue?view=list", f"/queue?item={post_id}", "/queue?new=1", f"/queue/{post_id}/design",
        f"/queue/{post_id}/preview", "/schedule", "/styles", f"/styles?post={post_id}", "/packs", "/packs/luxury",
        "/library", "/leads", "/leads?view=list",
        f"/leads/{lead_id}", "/leads/new", "/leads/inbox", "/leads/import", "/analytics", "/history", "/setup",
        "/settings", "/settings/display", "/channels", "/whatsapp", f"/whatsapp/send/{post_id}", "/search?q=ajman",
        "/search?q=nothing-matches-this", "/login?preview=1", "/no-such-page",
    ]


def use_copy(tmp: Path) -> None:
    """Point the dashboard at a copy of the project's data in `tmp`, with no keys and the WhatsApp helper off."""
    import config
    for folder in ("content", "output", "logs"):
        if (PROJECT / folder).exists():
            shutil.copytree(PROJECT / folder, tmp / folder, dirs_exist_ok=True)
    config.BASE_DIR = tmp
    for name, rel in {"CONTENT_QUEUE_PATH": "content/content_queue.json", "POSTED_LOG_PATH": "logs/posted_log.csv",
                      "LAST_RUN_PATH": "logs/last_run.json", "METRICS_PATH": "logs/metrics_refreshed.json",
                      "SETUP_CHECK_PATH": "logs/setup_check.json", "PMS_SYNC_PATH": "logs/pms_sync.json",
                      "JOBS_PATH": "logs/jobs.json",
                      "SETTINGS_PATH": "content/settings.json", "WHATSAPP_PATH": "content/whatsapp.json",
                      "LEADS_PATH": "content/leads.json", "FB_INBOX_PATH": "content/fb_inbox.json",
                      "WA_TOKEN_PATH": ".wa_bridge_token", "WA_LOCK_PATH": ".wa_auto.lock", "LOCK_PATH": ".store.lock",
                      "OUTPUT_DIR": "output/posters", "PHOTOS_DIR": "content/photos", "VIDEOS_DIR": "content/videos",
                      "LIBRARY_DIR": "content/library", "PACK_UNDO_PATH": "logs/pack_undo.json",
                      "DASHBOARD_SECRET_KEY_PATH": ".dashboard_secret"}.items():
        setattr(config, name, tmp / rel)
    for name in ("ANTHROPIC_API_KEY", "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN", "FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN",
                 "PMS_API_KEY", "DASHBOARD_USERNAME", "DASHBOARD_PASSWORD"):
        setattr(config, name, None)
    config.PMS_API_URL, config.WA_BRIDGE_URL = "", ""


def _sample_photo(width: int, height: int, level: int) -> bytes:
    """A plain picture with some texture, as the bytes of a JPEG: `level` sets how bright it is."""
    import io
    import random

    from PIL import Image, ImageDraw
    rng = random.Random(level)
    image = Image.new("RGB", (width, height), (level, level, min(255, level + 20)))
    draw = ImageDraw.Draw(image)
    for _ in range(120):
        x, y = rng.randrange(width), rng.randrange(height)
        shade = max(0, min(255, level + rng.randint(-40, 40)))
        draw.rectangle([x, y, x + rng.randint(10, 80), y + rng.randint(10, 60)], fill=(shade, shade, shade))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def seed() -> tuple[str, str, str]:
    """Sample data for the pages that would otherwise be empty. Returns (a post id, a lead id, a job id)."""
    import config
    import jobs
    import leads
    import photo_library
    import store
    import whatsapp
    queue = store.load_queue()
    if not queue:
        store.save_queue([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "Renting in Ajman",
                           "copy_override": {"headline": "Renting in Ajman", "body": "What to check",
                                             "caption": "A caption.", "caption_ar": "تعليق.", "hashtags": ["ajman"]}}])
        queue = store.load_queue()
    post_id = next((i["id"] for i in queue if i.get("status") == "pending"), queue[0]["id"])
    lead = leads.add_lead({"name": "Fatima Noor", "phone": "0551234567", "language": "ar", "post_id": post_id,
                           "details": "Wants a studio near the Corniche", "follow_up": "2026-01-01"})
    leads.add_note(lead["id"], "call", "Called; she will view on Saturday.")
    leads.add_lead({"name": "Omar Khan", "email": "omar@example.com", "source": "call"})
    whatsapp.add_group("Ajman tenants", "https://chat.whatsapp.com/AbCdEfGhIjKlMn", "both", "Weekly posts")
    if not photo_library.count():                       # so the Photos page shows cards, one good and one weak
        photo_library.add(_sample_photo(1280, 960, 150), "Sample street")
        photo_library.add(_sample_photo(400, 300, 30), "Sample dark room")
    now = store.now_iso()
    common = {"fb_post_id": "", "post_item": post_id, "at": now, "received_at": now, "status": "new"}
    store.atomic_write(config.FB_INBOX_PATH, json.dumps({"items": [
        {"id": "f00000001", "kind": "leadform", "ext_id": "444", "from_id": "9", "from_name": "Omar Khan", "text": "",
         "needs_details": False, "fields": {"full_name": "Omar Khan", "phone_number": "0509876543"}, **common},
        {"id": "f00000002", "kind": "comment", "ext_id": "111_222", "from_id": "8", "from_name": "Layla",
         "text": "كم السعر؟", **common}], "last_delivery_at": now}))

    def sample_run(log):
        log(f"Selected: {post_id} (tip)")
        log("--dry-run set: skipping the actual Facebook post.")
        return jobs.Outcome(f"Dry run finished:\nSelected: {post_id} (tip)")
    job, _ = jobs.submit("dry_run", sample_run, label="Dry run", lane="audit")
    jobs.wait(job["id"], 30)
    return post_id, lead["id"], job["id"]


def add_audit_routes(app, axe: Path, pages: list[str]) -> None:
    from flask import Response, jsonify, send_file
    here = Path(__file__).resolve().parent

    @app.route("/__axe.js")
    def audit_axe():
        return send_file(axe, mimetype="application/javascript")

    @app.route("/__audit.js")
    def audit_script():
        return send_file(here / "axe_audit.js", mimetype="application/javascript")

    @app.route("/__audit/pages.json")
    def audit_pages_json():
        return jsonify(pages)

    @app.route("/__audit")
    def audit_page():
        return Response('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Accessibility audit</title>'
                        '<link rel="stylesheet" href="/static/css/studio.css"></head>'
                        '<body><main id="main" class="page"><h1>Accessibility audit (axe-core)</h1>'
                        '<p id="progress" role="status">Starting...</p>'
                        '<div id="report"></div></main><script src="/__audit.js"></script></body>'
                        '</html>', mimetype="text/html")


def find_axe(given: str | None) -> Path | None:
    for candidate in (given, os.environ.get("AXE_CORE"), PROJECT / "tools/node_modules/axe-core/axe.min.js",
                      PROJECT / "node_modules/axe-core/axe.min.js"):
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--axe", help="path to axe.min.js (or set AXE_CORE)")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    axe = find_axe(args.axe)
    if axe is None:
        sys.exit("axe-core not found. Run `npm install axe-core` in tools/ (or anywhere) and pass --axe "
                 "path/to/node_modules/axe-core/axe.min.js.")
    sys.path.insert(0, str(PROJECT))
    tmp = Path(tempfile.mkdtemp(prefix="sp-axe-"))
    use_copy(tmp)
    import dashboard_app
    post_id, lead_id, job_id = seed()
    add_audit_routes(dashboard_app.app, axe, audit_pages(post_id, lead_id, job_id))
    print(f"Audit copy in {tmp} (deleted when you stop this). Open http://127.0.0.1:{args.port}/__audit", flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))      # stopped from outside: still delete the copy
    try:
        dashboard_app.app.run(host="127.0.0.1", port=args.port)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
