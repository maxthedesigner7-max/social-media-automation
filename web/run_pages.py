"""The run buttons (dry run, live run, post now, undo, refresh, sync, test Instagram) and the files the
dashboard serves (posters, thumbnails, photos, videos, logo)."""
from __future__ import annotations

from pathlib import Path

from flask import abort, flash, send_from_directory
from werkzeug.utils import safe_join

import config
import facebook_poster
import poster_generator
import refresh_metrics
import run_cycle
import store
import sync_listings
import undo_last_post

from web.core import app
from web.common import _after, _output


# --- runs --------------------------------------------------------------------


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
