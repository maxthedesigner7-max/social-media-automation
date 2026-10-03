"""The run buttons (dry run, live run, post now, undo, refresh, sync, test Instagram) and the files the
dashboard serves (posters, thumbnails, photos, videos, logo)."""
from __future__ import annotations

from pathlib import Path

from flask import abort, flash, send_from_directory, url_for
from werkzeug.utils import safe_join

import config
import facebook_poster
import jobs
import poster_generator
import refresh_metrics
import run_cycle
import store
import sync_listings
import undo_last_post

from web.core import app
from web.common import _after, _output
from web.job_pages import CHECKS, POSTERS, PUBLISH, SYNC, start_job


# --- runs --------------------------------------------------------------------
# Each button starts a background job (web/job_pages.py) and returns at once; the page shows the job's progress, then
# its result. The work functions below run on the job's thread: they return what the person is told, and must not
# touch the request (no flash, session or url_for in them).

def _teed(log: jobs.Log) -> tuple[list[str], jobs.Log]:
    """A log that also keeps every line, for a message that quotes them."""
    lines: list[str] = []

    def tee(message: str) -> None:
        lines.append(message)
        log(message)
    return lines, tee


def _test_instagram(log: jobs.Log) -> jobs.Outcome:
    try:
        ig_id = facebook_poster.get_instagram_account_id()
    except Exception as e:
        return jobs.Outcome(f"Instagram isn't posting yet: {e}", "error")
    return jobs.Outcome(f"Instagram is connected — account id {ig_id}. Photo posts will also go there automatically.")


@app.route("/run/test-instagram", methods=["POST"])
def run_test_instagram():
    return start_job("test_instagram", _test_instagram, label="Instagram test", lane=CHECKS, back="channels_page")


def _cycle(dry_run: bool) -> jobs.Work:
    def work(log: jobs.Log) -> jobs.Outcome:
        lines, tee = _teed(log)
        failed = "Dry run failed: " if dry_run else "Live run failed: "
        try:
            run_cycle.run_and_record(dry_run=dry_run, log=tee)
        except Exception as e:
            return jobs.Outcome(failed + str(e) + "\n" + _output(lines), "error", summary=failed + str(e))
        return jobs.Outcome(("Dry run finished:\n" if dry_run else "Run finished:\n") + _output(lines),
                            summary=run_cycle.summarize(lines, dry_run))
    return work


@app.route("/run/dry-run", methods=["POST"])
def run_dry():
    return start_job("dry_run", _cycle(dry_run=True), label="Dry run", lane=PUBLISH, back="index")


@app.route("/run/live", methods=["POST"])
def run_live():
    return start_job("live_run", _cycle(dry_run=False), label="Live run", lane=PUBLISH, back="index")


def _undo(log: jobs.Log) -> jobs.Outcome:
    try:
        return jobs.Outcome(undo_last_post.undo_last())
    except Exception as e:
        return jobs.Outcome("Undo failed: " + str(e), "error")


@app.route("/run/undo", methods=["POST"])
def run_undo():
    return start_job("undo", _undo, label="Undo last post", lane=PUBLISH, back="index")


def _refresh_metrics(log: jobs.Log) -> jobs.Outcome:
    lines, tee = _teed(log)
    try:
        refresh_metrics.refresh(log=tee)
    except Exception as e:
        return jobs.Outcome("Refresh failed: " + str(e) + "\n" + _output(lines), "error")
    return jobs.Outcome(_output(lines) or "No posts to refresh.")


@app.route("/run/refresh-metrics", methods=["POST"])
def run_refresh_metrics():
    return start_job("refresh_metrics", _refresh_metrics, label="Engagement refresh", lane=SYNC, back="history_page")


def _sync_listings(log: jobs.Log) -> jobs.Outcome:
    try:
        summary = sync_listings.pull()
    except Exception as e:
        return jobs.Outcome("PMS sync failed: " + str(e), "error")
    return jobs.Outcome(
        f"PMS sync: {summary['seen']} vacant unit(s) seen — {summary['added']} added, "
        f"{summary['updated']} updated, {summary['withdrawn']} withdrawn"
        + (f", {summary['reactivated']} re-activated" if summary["reactivated"] else "")
        + (f", {summary['skipped_invalid']} skipped (incomplete data)" if summary["skipped_invalid"] else "")
        + ".")


@app.route("/run/sync-listings", methods=["POST"])
def run_sync_listings():
    if not (config.PMS_API_URL and config.PMS_API_KEY):          # said at once: there is nothing to run
        flash("PMS sync isn't configured - set PMS_API_URL and PMS_API_KEY in .env first.", "error")
        return _after("index")
    return start_job("sync_listings", _sync_listings, label="Listing sync", lane=SYNC, back="index")


def _post_now(item_id: str) -> jobs.Work:
    def work(log: jobs.Log) -> jobs.Outcome:
        try:
            result = run_cycle.post_item_now(item_id, dry_run=False, log=log)
        except Exception as e:
            return jobs.Outcome(f"Posting {item_id} failed: {e}", "error")
        msg = f"Posted {item_id} to Facebook: {result['fb_post_id']}"
        if result.get("ig_post_id"):
            msg += f"\nAlso posted to Instagram: {result['ig_post_id']}"
        elif result.get("ig_error"):
            msg += f"\nInstagram post skipped: {result['ig_error']}"
        return jobs.Outcome(msg)
    return work


@app.route("/queue/<item_id>/post-now", methods=["POST"])
def queue_post_now(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    return start_job("post_now", _post_now(item_id), label=f"Post {item_id} now", lane=PUBLISH,
                     key=f"post_now:{item_id}", back="queue_page", item=item_id)


def _preview(item_id: str, ready_url: str) -> jobs.Work:
    def work(log: jobs.Log) -> jobs.Outcome:
        try:
            run_cycle.post_item_now(item_id, dry_run=True, log=log)  # saved text or a new draft, and the poster
        except Exception as e:
            return jobs.Outcome(f"Preview of {item_id} failed: {e}", "error")
        return jobs.Outcome(f"The preview of {item_id} is ready: its text is written and its poster drawn. "
                            "Nothing was posted.", redirect=ready_url)
    return work


@app.route("/queue/<item_id>/preview", methods=["POST"])
def queue_preview(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    return start_job("preview", _preview(item_id, url_for("queue_preview_page", item_id=item_id)),
                     label=f"Preview of {item_id}", lane=POSTERS, key=f"preview:{item_id}",
                     back="queue_preview_page", item_id=item_id)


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
