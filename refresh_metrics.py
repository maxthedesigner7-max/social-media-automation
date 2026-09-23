"""Pulls current like/comment/share counts for the most recent logged Facebook
posts and updates logs/posted_log.csv. Run standalone or from the dashboard's
"Refresh engagement" button.

The API calls happen first, with no lock held; the log is then re-read and
patched in one atomic step, so a post logged in the meantime is never lost.
"""
from __future__ import annotations

from collections.abc import Callable

import analytics
import facebook_poster
import store

MAX_POSTS = 50            # engagement settles within days - no need to re-poll years of history
MAX_CONSECUTIVE_ERRORS = 3  # e.g. an expired token: stop instead of hammering the API


def refresh(log: Callable[[str], None] = print) -> int:
    rows = [r for r in store.read_log() if r.get("fb_post_id") and not r.get("deleted_at")][-MAX_POSTS:]
    if not rows:
        log("No posts to refresh.")
        return 0

    metrics: dict[str, dict] = {}
    errors_in_a_row = 0
    for row in reversed(rows):  # newest first - they matter most if we bail out early
        try:
            metrics[row["fb_post_id"]] = facebook_poster.get_post_metrics(row["fb_post_id"])
            errors_in_a_row = 0
        except Exception as e:
            log(f"Skipped {row['fb_post_id']}: {e}")
            errors_in_a_row += 1
            if errors_in_a_row >= MAX_CONSECUTIVE_ERRORS:
                log("Stopping early - several requests in a row failed. Check the Facebook token.")
                break

    updated = store.update_log_metrics(metrics)
    if updated:
        analytics.record_refresh(updated)
    log(f"Refreshed {updated} post(s).")
    return updated


if __name__ == "__main__":
    refresh()
