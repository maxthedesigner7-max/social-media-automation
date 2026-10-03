"""Make the posters for pending posts ahead of time, so you can look at them
(and fix them in the poster editor) before they ever go out.

For each pending post with no complete saved copy, this asks Claude for the
headline, caption, Arabic caption and hashtags, SAVES them on the post, and
renders the poster. Saved copy is what gets posted - the scheduled run uses it
as-is instead of asking Claude again - so what you review here is exactly what
goes out. A pending post that already has approved copy but no poster on disk
just gets its poster re-drawn (no Claude request).

Videos have no poster and are skipped. Nothing is posted.

    .venv/bin/python generate_posters.py              # every pending post that needs one
    .venv/bin/python generate_posters.py --limit 5    # at most 5 (each is one Claude request)
    .venv/bin/python generate_posters.py --id tip-004 --id tip-005
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

import config
import content_generator
import poster_generator
import store

Log = Callable[[str], None]
MAX_CONSECUTIVE_FAILURES = 3  # e.g. a bad key or rate limit: stop instead of failing the same way for every post


def work_needed(item: dict, renders: dict[str, Path]) -> str | None:
    """"copy" = needs Claude then a poster, "poster" = just re-draw it, None = nothing to do."""
    if item.get("status") != "pending" or item.get("type") not in store.VALID_TYPES or item.get("type") == "video":
        return None
    if content_generator.usable_override(item) is None:
        return "copy"
    return None if item.get("id") in renders else "poster"


def pending_work(queue: list[dict]) -> dict:
    """Counts for the whole queue, used by the dashboard to offer the button.

    Keys are deliberately not "copy"/"items"/...: a dict key that shadows a dict method (dict.copy) reads
    as the method, not the value, in a Jinja template.
    """
    renders = poster_generator.latest_renders()
    kinds = [work_needed(i, renders) for i in queue]
    return {
        "needs_copy": kinds.count("copy"),
        "needs_poster": kinds.count("poster"),
        "total": sum(1 for k in kinds if k),
    }


def run(limit: int | None = None, ids: list[str] | None = None, log: Log = print) -> dict:
    """Generate up to `limit` posters.

    Returns {"done": [ids], "failed": [(id, why)], "skipped": [ids], "remaining": n still to do}.
    """
    queue = store.load_queue()
    renders = poster_generator.latest_renders()
    todo = [
        (i, kind) for i in queue
        if (kind := work_needed(i, renders)) and (not ids or i.get("id") in ids)
    ]
    remaining_after = max(0, len(todo) - limit) if limit else 0
    if limit:
        todo = todo[:limit]

    summary: dict = {"done": [], "failed": [], "skipped": [], "remaining": remaining_after}
    if not todo:
        log("Nothing to do: every pending post already has a poster.")
        return summary
    if any(kind == "copy" for _, kind in todo):
        config.require_env("ANTHROPIC_API_KEY")  # one clear message up front, not one per post

    log(f"Making {len(todo)} poster(s)...")
    in_a_row = 0
    for item, kind in todo:
        item_id = item["id"]
        try:
            copy = content_generator.generate_copy(item) if kind == "copy" else content_generator.usable_override(item)
            if copy is None:
                raise ValueError("its saved text is no longer usable - open Design and check it")
            poster_generator.generate_poster(item, copy)
            if kind == "copy":
                # Save the copy AND the look it was drawn in, so what was reviewed is exactly what posts even if
                # the style setting changes later. Short lock, only these keys written: edits made meanwhile survive.
                language = poster_generator.language_for(item, copy)
                look = {k: v for k, v in poster_generator.style_for(item, language).items() if not item.get(k)}
                if item.get("type") in poster_generator.ARABIC_TYPES and not item.get("poster_language"):
                    look["poster_language"] = language  # reviewed = posted, whatever Settings says later
                store.update_item(item_id, {"copy_override": copy, **look})
            summary["done"].append(item_id)
            in_a_row = 0
            log(f"  {item_id}: {copy.get('headline') or 'done'}")
        except store.QueueError:
            summary["skipped"].append(item_id)  # deleted while we were working
            log(f"  {item_id}: skipped (it was removed from the queue)")
        except Exception as e:
            summary["failed"].append((item_id, str(e)))
            in_a_row += 1
            log(f"  {item_id}: FAILED - {e}")
            if in_a_row >= MAX_CONSECUTIVE_FAILURES:
                left = len(todo) - len(summary["done"]) - len(summary["failed"]) - len(summary["skipped"])
                summary["remaining"] += left
                log(f"Stopping: {in_a_row} failures in a row. Fix the problem above, then run this again.")
                break

    log(f"Done: {len(summary['done'])} made, {len(summary['failed'])} failed"
        + (f", {summary['remaining']} still to do." if summary["remaining"] else "."))
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-generate copy and posters for pending posts (posts nothing).")
    parser.add_argument("--limit", type=int, help="make at most this many (each needing copy is one Claude request)")
    parser.add_argument("--id", action="append", dest="ids", help="only this post (repeatable)")
    args = parser.parse_args(argv)
    try:
        summary = run(limit=args.limit, ids=args.ids)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 1 if summary["failed"] and not summary["done"] else 0


if __name__ == "__main__":
    sys.exit(main())
