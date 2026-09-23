"""Safety-net script: pulls down the most recently auto-posted Facebook post
(and its Instagram copy, if there is one).

Run this after reviewing logs/posted_log.csv and deciding a post shouldn't
have gone out. The CLI asks for confirmation; the dashboard's "Undo last post"
button has its own confirm dialog. Never called automatically.
"""
from __future__ import annotations

import argparse
import sys

import facebook_poster
import store


def undo_row(row: dict) -> str:
    """Take one logged post down from Facebook (+ Instagram) and record that it's gone."""
    facebook_poster.delete_post(row["fb_post_id"])
    message = f"Deleted Facebook post {row['fb_post_id']} ({row['id']})."
    if row.get("ig_post_id"):
        try:
            facebook_poster.delete_instagram_post(row["ig_post_id"])
            message += " Also deleted from Instagram."
        except Exception as e:
            message += f" Instagram delete failed ({e}) - remove it in the Instagram app."
    store.mark_undone(row["fb_post_id"])
    return message


def undo_last() -> str:
    return undo_row(store.last_live_row())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Delete the most recent auto-posted Facebook post.")
    parser.add_argument(
        "--already-deleted", action="store_true",
        help="Only mark the last post as removed in the log (you already deleted it on Facebook yourself).",
    )
    args = parser.parse_args(argv)

    row = store.last_live_row()
    print(f"Most recent post: {row['id']} ({row['type']}) posted at {row['timestamp_utc']}")
    print(f"Facebook post id: {row['fb_post_id']}")
    if row.get("ig_post_id"):
        print(f"Instagram post id: {row['ig_post_id']}")
    print(f"Caption:\n{row['caption']}\n")

    if args.already_deleted:
        store.mark_undone(row["fb_post_id"])
        print("Marked as removed in the log.")
        return 0

    confirm = input("Delete this post from Facebook (and Instagram, if posted there)? [y/N] ").strip().lower()
    if confirm != "y":
        print("Cancelled.")
        return 0
    print(undo_row(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
