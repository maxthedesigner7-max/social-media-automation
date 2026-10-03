"""One full posting cycle: pick the next queued item, generate copy + poster,
post to Facebook (and Instagram), log the result. Meant to be run on a
schedule (cron / GitHub Actions) - see README.md.

Posting is autonomous by default (approval before posting is an opt-in setting),
matching the "review after posting" workflow: everything is logged to
logs/posted_log.csv, and undo_last_post.py can pull a bad post down immediately
after the fact. A post can also carry a scheduled time (schedule.py): it isn't
posted before then, and `--scheduled-only` (for a job every 15 minutes) posts
only such posts once their time has come.

Safety properties (see store.py for the mechanics):
- The item is claimed ('posting') before anything goes out, so two overlapping
  runs can never pick the same item.
- The Facebook result is written to disk the instant Facebook accepts the
  post - before the Instagram attempt - so a later hiccup can't make the next
  run post it again.
- An item that fails is retried after the others, and parked as 'failed'
  after config.MAX_ATTEMPTS - one bad item can't block the queue.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import alerts
import config
import content_generator
import facebook_poster
import gates
import permits
import photos
import poster_generator
import schedule
import store
import sync_listings
import topic_refill

Log = Callable[[str], None]


def build_final_caption(copy: dict, permit_lines: str = "") -> str:
    """The post text: caption, Arabic caption, the ad-permit line(s) if any, then the hashtags."""
    parts = [copy["caption"]]
    if copy.get("caption_ar"):
        parts.append(copy["caption_ar"])
    if permit_lines:
        parts.append(permit_lines)
    hashtags = " ".join(f"#{h}" for h in copy.get("hashtags", []))
    if hashtags:
        parts.append(hashtags)
    return "\n\n".join(parts).strip()


def final_caption(item: dict, copy: dict) -> str:
    """Exactly the text a post goes out with: its saved copy plus the ad-permit line(s) this post needs."""
    permit = permits.caption_lines(permits.number_to_print(item), "both" if copy.get("caption_ar") else "en")
    return build_final_caption(copy, permit)


def gallery_extras(item: dict) -> list[Path]:
    """Extra gallery photos beyond the cover image, for a listing carousel post."""
    paths = [config.BASE_DIR / p for p in (item.get("photos") or [])[1:]]
    return [p for p in paths if p.is_file()]


def _write_last_run(status: str, message: str) -> None:
    store.atomic_write(
        config.LAST_RUN_PATH,
        json.dumps({"status": status, "message": message.strip()[:500], "at": store.now_iso()}, indent=2) + "\n",
    )


def _notify_macos(title: str, message: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        # Inside an AppleScript string literal a quote or backslash would break out of it.
        safe_message = message.replace('"', "'").replace("\\", "/").replace("\n", " ")[:200]
        subprocess.run(["osascript", "-e", f'display notification "{safe_message}" with title "{title}"'], timeout=5)
    except Exception:
        pass  # best-effort - never let a notification failure break the run


def preview(item: dict) -> dict:
    """Generate copy + poster for an item without posting anything.

    A complete saved override (from the dashboard's poster editor) means this
    item's text was already generated and approved - use it as-is instead of
    asking Claude for fresh copy that nobody saw. An incomplete one (no caption,
    or no headline) is ignored - see content_generator.usable_override.
    """
    copy = content_generator.usable_override(item) or content_generator.generate_copy(item)
    has_poster = item["type"] != "video"
    poster_path = poster_generator.generate_poster(item, copy) if has_poster else None
    return {"copy": copy, "final_caption": final_caption(item, copy), "poster_path": poster_path,
            "look": poster_generator.look_for(item, copy) if has_poster else None}


def _publish_to_facebook(item: dict, poster_path, caption: str) -> str:
    if item["type"] == "video":
        video_path = config.BASE_DIR / item.get("video_path", "")
        if not video_path.is_file():
            raise RuntimeError(f"Video file not found: {video_path}")
        return facebook_poster.post_video(video_path, caption)
    if item["type"] == "listing" and (gallery := gallery_extras(item)):
        with photos.publishable(gallery, improve=poster_generator.photo_mode() == "auto") as ready:
            return facebook_poster.post_carousel([poster_path, *ready], caption)
    return facebook_poster.post_photo(poster_path, caption)


def _post_claimed(item: dict, log: Log) -> dict:
    """Take an item that store.claim() marked 'posting' all the way through.

    Whatever happens, the item does not stay 'posting' unless there is a real
    chance the post went out (see the ambiguous case below).
    """
    fb_post_id = None
    try:
        result = preview(item)
        fb_post_id = _publish_to_facebook(item, result["poster_path"], result["final_caption"])
    except Exception as e:
        if getattr(e, "ambiguous", False):
            # The connection dropped after the request was sent, so Facebook may have
            # published it. Leave the item 'posting' for a human - retrying could double-post.
            raise RuntimeError(
                f"{e} The post may or may not have gone out - check the Facebook Page, then set "
                f"{item['id']} to 'posted' or back to 'pending' in the dashboard."
            ) from e
        store.release(item["id"], str(e))
        raise

    store.record_posted(item, result["copy"], result["poster_path"], fb_post_id, look=result["look"])
    log(f"Posted to Facebook: {fb_post_id}")
    result.update(fb_post_id=fb_post_id, ig_post_id=None, ig_error=None)

    # Instagram is a best-effort bonus on top of the Facebook post, not a second
    # critical path - a linked-account hiccup mustn't undo an already-successful
    # Facebook post. A listing with extra photos goes as a carousel (Instagram takes
    # at most 10 images); everything else as a single image. Never video.
    if item["type"] != "video":
        try:
            gallery = gallery_extras(item) if item["type"] == "listing" else []
            if gallery:
                extras = gallery[:facebook_poster.IG_CAROUSEL_MAX - 1]
                with photos.publishable(extras, improve=poster_generator.photo_mode() == "auto") as ready:
                    images = [result["poster_path"], *ready]
                    result["ig_post_id"] = facebook_poster.post_instagram_carousel(images, result["final_caption"])
            else:
                result["ig_post_id"] = facebook_poster.post_instagram_photo(result["poster_path"],
                                                                            result["final_caption"])
            store.record_instagram(item["id"], fb_post_id, ig_post_id=result["ig_post_id"])
            log(f"Posted to Instagram: {result['ig_post_id']}")
        except Exception as e:
            result["ig_error"] = str(e)
            store.record_instagram(item["id"], fb_post_id, ig_error=str(e))
            log(f"Instagram post skipped: {e}")
    return result


def _sync_from_pms(log: Log) -> None:
    if not (config.PMS_API_URL and config.PMS_API_KEY):
        return
    try:
        summary = sync_listings.pull()
        log(
            f"PMS sync: {summary['seen']} vacant unit(s) seen, {summary['added']} added, "
            f"{summary['updated']} updated, {summary['withdrawn']} withdrawn."
        )
    except Exception as e:
        log(f"PMS listing sync skipped ({e}); continuing with existing queue.")


def _refill_topics(log: Log) -> None:
    try:
        snapshot = store.load_queue()
        if not topic_refill.needs_refill(snapshot):
            return
        topics = topic_refill.generate_topics(snapshot)  # network first, lock second
        with store.transaction() as queue:
            added = topic_refill.add_topics(queue, topics) if topic_refill.needs_refill(queue) else 0
        if added:
            log(f"Topic queue was low - added {added} new evergreen topic(s).")
    except Exception as e:
        log(f"Topic refill skipped ({e}); continuing with existing queue.")


def _require_credentials(item: dict) -> None:
    """Stop BEFORE claiming a post when a setting it can't go out without is missing: the Facebook Page settings,
    and the Claude key only if this post has no saved text for Claude to write. Claiming first would fail the run
    after the claim and count it against the post, and three failed attempts park a post as 'failed', so a missing
    key would quietly use up your posts one scheduled run at a time."""
    missing = [name for name in ("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN") if not getattr(config, name)]
    if not config.ANTHROPIC_API_KEY and content_generator.usable_override(item) is None:
        missing.append("ANTHROPIC_API_KEY")
    if missing:
        config.require_env(*missing)


def _names(items: list[dict]) -> str:
    return ", ".join(str(i.get("title") or i.get("topic") or i.get("id")) for i in items[:5])


def _schedule_sentences(held: dict) -> list[str]:
    """What the schedule is doing to pending posts: some wait for their time, some missed it."""
    waiting = [i for i in held["schedule"] if schedule.state(i) == "waiting"]
    missed = [i for i in held["schedule"] if schedule.state(i) == "missed"]
    unreadable = [i for i in held["schedule"] if schedule.state(i) == "invalid"]
    sentences = []
    if waiting:
        noun = "post is" if len(waiting) == 1 else "posts are"
        soonest = min((when for i in waiting if (when := schedule.at(i)) is not None), default=None)
        sentences.append(f"{len(waiting)} pending {noun} scheduled for later "
                         f"(next: {schedule.label(soonest)}, UAE time).")
    if missed:
        many = len(missed) != 1
        sentences.append(f"{len(missed)} scheduled post{'s' if many else ''} missed {'their' if many else 'its'} time "
                         f"and {'were' if many else 'was'} not posted late ({_names(missed)}). Set a new time or "
                         "remove the schedule on the dashboard's Schedule page, or use Post now.")
    if unreadable:
        many = len(unreadable) != 1
        sentences.append(f"{len(unreadable)} pending post{'s have' if many else ' has'} a scheduled time that can't "
                         f"be read ({_names(unreadable)}). Set it again or remove it on the dashboard's Schedule page.")
    return sentences


def _nothing_to_post(log: Log) -> None:
    """Say why nothing was picked: an empty queue, or posts held back (no valid ad permit, not yet approved,
    scheduled for later)."""
    held = gates.held(store.load_queue())
    sentences = []
    if held["permit"]:
        noun = "ad is" if len(held["permit"]) == 1 else "ads are"
        sentences.append(f"{len(held['permit'])} pending property {noun} waiting for a valid ad permit "
                         f"({_names(held['permit'])}). Add the permit number and expiry in the dashboard, "
                         "or change the rule in Settings.")
    if held["approval"]:
        noun = "post is" if len(held["approval"]) == 1 else "posts are"
        sentences.append(f"{len(held['approval'])} pending {noun} waiting for your approval "
                         f"({_names(held['approval'])}). Approve {'it' if len(held['approval']) == 1 else 'them'} "
                         "in the dashboard's Queue, or change the approval setting in Settings.")
    sentences += _schedule_sentences(held)
    if sentences:
        log("Nothing posted: " + " ".join(sentences))
    else:
        log("No pending content in the queue. Add more items in the dashboard or content/content_queue.json.")


def _nothing_due(log: Log) -> None:
    """--scheduled-only found nothing to post. Quiet unless a scheduled post was missed."""
    missed = [i for i in gates.held(store.load_queue())["schedule"] if schedule.state(i) != "waiting"]
    message = "No scheduled post is due."
    if missed:
        message += " " + " ".join(_schedule_sentences({"schedule": missed}))
    log(message)


def run(dry_run: bool = False, log: Log = print, scheduled_only: bool = False) -> int:
    """One cycle. With scheduled_only it posts only a scheduled post whose time has come, and does nothing else (no
    PMS sync, no topic top-up), so it is cheap enough to run every few minutes."""
    if not scheduled_only:
        _sync_from_pms(log)
        _refill_topics(log)
    eligible = gates.due_scheduled if scheduled_only else gates.eligible
    nothing = _nothing_due if scheduled_only else _nothing_to_post

    if dry_run:
        item = store.peek_next(eligible=eligible)
        if item is None:
            nothing(log)
            return 0
        log(f"Selected: {item['id']} ({item['type']})")
        result = preview(item)
        if result["copy"].get("headline"):
            log(f"Headline: {result['copy']['headline']}")
        if result["poster_path"]:
            log(f"Poster saved: {result['poster_path']}")
        log("--dry-run set: skipping the actual Facebook post.")
        log(f"Caption would be:\n{result['final_caption']}")
        return 0

    upcoming = store.peek_next(eligible=eligible)
    if upcoming is not None:
        _require_credentials(upcoming)      # before the claim: a missing key must not cost the post an attempt
    item = store.claim(eligible=eligible)
    if item is None:
        nothing(log)
        return 0
    log(f"Selected: {item['id']} ({item['type']})")
    _post_claimed(item, log)
    return 0


def post_item_now(item_id: str, dry_run: bool = False, log: Log = print) -> dict:
    """Posts (or, if dry_run, just previews) one SPECIFIC queue item out of
    FIFO order - used by the dashboard's per-card Post now / Preview buttons.
    Still requires the item to be 'pending' - same safety gate as run().
    """
    if dry_run:
        item = store.find_item(store.load_queue(), item_id)
        if item is None:
            raise store.QueueError(f"{item_id} not found in the queue.")
        if item.get("status") != "pending":
            raise store.QueueError(f"{item_id} is '{item.get('status')}', not 'pending' - flip its status first.")
        return preview(item)
    waiting = permits.problem(store.find_item(store.load_queue(), item_id) or {})
    if waiting:
        raise store.QueueError(f"{item_id} can't be posted: {waiting} Add the permit in Edit details, or change the "
                               "permit rule in Settings.")
    target = store.find_item(store.load_queue(), item_id)
    if target is not None and target.get("status") == "pending":
        _require_credentials(target)        # before the claim, as in run()
    claimed = store.claim(item_id)
    if claimed is None:
        raise store.QueueError(f"{item_id} is no longer pending.")
    return _post_claimed(claimed, log)


def summarize(lines: list[str], dry_run: bool) -> str:
    """One line for a run's log: what it posted, that there was nothing to post, or what it picked."""
    for prefix in ("Posted to Facebook", "No pending content"):
        hit = next((line for line in reversed(lines) if line.startswith(prefix)), None)
        if hit:
            return hit
    selected = next((line for line in reversed(lines) if line.startswith("Selected")), "OK")
    return f"Dry run - {selected}" if dry_run else selected


def run_and_record(dry_run: bool = False, log: Log = print, notify: bool = False,
                   scheduled_only: bool = False) -> int:
    """run() plus bookkeeping for the dashboard's "Last run" chip. Only live
    runs are recorded - a dry run succeeding must not hide that the last real
    run failed. notify=True (the scheduled command-line runs) also raises a desktop notification on failure and
    tells the WhatsApp alert group, if one is chosen (alerts.py).
    A --scheduled-only run that found nothing due is not recorded either: it runs every few minutes, and
    "nothing was due" would keep replacing the last run that actually did something."""
    lines: list[str] = []

    def tee(message: str) -> None:
        lines.append(message)
        log(message)

    try:
        code = run(dry_run=dry_run, log=tee, scheduled_only=scheduled_only)
    except Exception as e:
        if not dry_run:
            _write_last_run("error", str(e))
            if notify:
                _notify_macos("Swiss Properties automation failed", str(e))
                alerts.notify_failure(str(e), log=log)
        raise
    if not dry_run and (not scheduled_only or any(line.startswith("Selected") for line in lines)):
        _write_last_run("success", summarize(lines, dry_run))
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one Swiss Properties social posting cycle.")
    parser.add_argument("--dry-run", action="store_true", help="Generate poster + caption but don't post to Facebook.")
    parser.add_argument("--scheduled-only", action="store_true",
                        help="Post only a scheduled post whose time has come, and do nothing else. For a job that "
                             "runs every 15 minutes, so scheduled posts go out on time.")
    args = parser.parse_args(argv)
    try:
        return run_and_record(dry_run=args.dry_run, log=lambda m: print(m, flush=True), notify=True,
                              scheduled_only=args.scheduled_only)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
