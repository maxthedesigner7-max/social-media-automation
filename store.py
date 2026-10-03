"""The one place that reads and writes the content queue and the posted log.

Why this exists: the scheduled run, the dashboard (which is threaded) and the
metrics refresh can all touch the same two files at once. Plain
open()/json.dump() lets one writer clobber another's changes - or leave a
half-written queue behind if the process dies mid-write. Everything here goes
through a cross-process file lock and atomic replace-on-write instead.

Item lifecycle:

    draft --(you flip it)--> pending --claim()--> posting --record_posted()--> posted
                                 ^                   |
                                 +---- release() ----+  (failed before anything went out)
                                                     +-> failed (after config.MAX_ATTEMPTS)

An item is marked "posting" BEFORE any network call and only goes back to
"pending" if the failure happened before Facebook accepted the post. If the
process dies in the tiny window after Facebook accepted it but before the
result was recorded, the item stays "posting" and is flagged for a human to
look at - it is never auto-retried, because retrying could double-post.
"""
from __future__ import annotations

import contextlib
import copy as _copy
import csv
import io
import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone

import config

try:
    import fcntl
except ImportError:  # Windows: in-process lock only
    fcntl = None  # type: ignore[assignment]

VALID_TYPES = ("tip", "awareness", "listing", "promotion", "video")
USER_STATUSES = ("draft", "pending", "posted")          # what a person may set by hand
ALL_STATUSES = USER_STATUSES + ("posting", "failed")    # "posting"/"failed" are set by the system
ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
STUCK_AFTER_MINUTES = 15

REQUIRED_FIELDS = {
    "tip": ("topic",),
    "awareness": ("topic",),
    "listing": ("title", "price", "location"),
    "promotion": ("title",),
    "video": ("title",),
}


class QueueError(RuntimeError):
    """The queue file is unreadable, or a requested queue operation isn't valid."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- locking + atomic writes -------------------------------------------------

_thread_lock = threading.Lock()
_local = threading.local()


@contextlib.contextmanager
def file_lock() -> Iterator[None]:
    """Exclusive lock across threads AND processes. Re-entrant within a thread."""
    depth = getattr(_local, "depth", 0)
    if depth:
        _local.depth = depth + 1
        try:
            yield
        finally:
            _local.depth -= 1
        return

    with _thread_lock:
        config.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(config.LOCK_PATH, "a+") as handle:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_EX)
            _local.depth = 1
            try:
                yield
            finally:
                _local.depth = 0
                if fcntl:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def atomic_write(path, text: str) -> None:
    """Write to a temp file in the same directory, fsync, then rename over the
    target - readers see the old file or the new one, never a torn one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# --- queue -------------------------------------------------------------------

def load_queue() -> list[dict]:
    path = config.CONTENT_QUEUE_PATH
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as e:
        raise QueueError(
            f"{path.name} is not valid JSON ({e}). Nothing was changed - fix or restore the file first."
        ) from e
    if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
        raise QueueError(f"{path.name} must contain a JSON list of items.")
    return data


def save_queue(queue: list[dict]) -> None:
    with file_lock():
        atomic_write(config.CONTENT_QUEUE_PATH, json.dumps(queue, indent=2, ensure_ascii=False) + "\n")


@contextlib.contextmanager
def transaction() -> Iterator[list[dict]]:
    """Exclusive read-modify-write of the queue. Changes are saved only if the
    body finishes without raising. Keep the body short - no network calls."""
    with file_lock():
        queue = load_queue()
        before = json.dumps(queue, sort_keys=True)
        yield queue
        if json.dumps(queue, sort_keys=True) != before:  # don't touch the file (or git) for no-op passes
            save_queue(queue)


def find_item(queue: list[dict], item_id: str) -> dict | None:
    return next((i for i in queue if i.get("id") == item_id), None)


def update_item(item_id: str, changes: dict | None = None, remove: Iterable[str] = ()) -> dict:
    """Merge `changes` into one item (and drop the `remove` keys). Only the
    touched keys are written, so a concurrent edit to other fields survives."""
    with transaction() as queue:
        item = find_item(queue, item_id)
        if item is None:
            raise QueueError(f"{item_id} not found.")
        item.update(changes or {})
        for key in remove:
            item.pop(key, None)
        return _copy.deepcopy(item)


def missing_fields(item: dict) -> list[str]:
    return [f for f in REQUIRED_FIELDS.get(item.get("type", ""), ()) if not str(item.get(f) or "").strip()]


def is_stuck(item: dict) -> bool:
    """A 'posting' item nobody has finished for a while - the process probably died mid-post."""
    if item.get("status") != "posting":
        return False
    try:
        claimed = datetime.fromisoformat(item["claimed_at"])
    except (KeyError, ValueError, TypeError):
        return True
    return (datetime.now(timezone.utc) - claimed).total_seconds() > STUCK_AFTER_MINUTES * 60


def _pick_next(queue: list[dict], eligible=None) -> dict | None:
    """Fewest failed attempts first - so one item that keeps failing can never block everything behind it - then
    posts with a scheduled time (the earliest first) ahead of the rest, then queue order. `eligible(item)` lets the
    caller skip pending items that must not go out yet (an ad without a permit, a post not yet approved, a post
    whose scheduled time hasn't come). Scheduled times are stored as ISO strings in one offset, so they sort as text."""
    pending = [i for i in queue if i.get("status") == "pending" and (eligible is None or eligible(i))]
    return min(pending, key=lambda i: (i.get("attempts", 0), str(i.get("scheduled_for") or "~"))) if pending else None


def pick_next(queue: list[dict], eligible=None) -> dict | None:
    """The post that would go out next from this queue (the same choice claim() makes), without touching any file."""
    return _pick_next(queue, eligible)


def peek_next(eligible=None) -> dict | None:
    """What claim() would pick, without changing anything (used by dry runs)."""
    item = _pick_next(load_queue(), eligible)
    return _copy.deepcopy(item) if item else None


def claim(item_id: str | None = None, eligible=None) -> dict | None:
    """Atomically mark the next pending item (or one specific pending item) as
    'posting' and return a snapshot of it. Returns None if nothing is pending
    (or nothing pending is `eligible`)."""
    with transaction() as queue:
        if item_id is None:
            item = _pick_next(queue, eligible)
            if item is None:
                return None
        else:
            item = find_item(queue, item_id)
            if item is None:
                raise QueueError(f"{item_id} not found in the queue.")
            if item.get("status") != "pending":
                raise QueueError(f"{item_id} is '{item.get('status')}', not 'pending' - flip its status first.")
        item["status"] = "posting"
        item["attempts"] = item.get("attempts", 0) + 1
        item["claimed_at"] = now_iso()
        return _copy.deepcopy(item)


def release(item_id: str, error: str) -> str:
    """Nothing went out: put the item back to 'pending' for a later retry, or
    park it as 'failed' once it has used up config.MAX_ATTEMPTS. Returns the new status."""
    with transaction() as queue:
        item = find_item(queue, item_id)
        if item is None or item.get("status") != "posting":
            return ""
        item["last_error"] = error[:500]
        item.pop("claimed_at", None)
        item["status"] = "failed" if item.get("attempts", 0) >= config.MAX_ATTEMPTS else "pending"
        return item["status"]


def record_posted(item: dict, copy: dict, poster_path, fb_post_id: str, look: dict | None = None) -> None:
    """Durably record a successful Facebook post. Log row first (it is what
    Undo and engagement tracking read), then the queue item. `look` is the
    poster's {"template", "theme", "font", "language"} (None for a video)."""
    look = look or {}
    with file_lock():
        append_log({
            "timestamp_utc": now_iso(),
            "id": item["id"],
            "type": item["type"],
            "fb_post_id": fb_post_id,
            "ig_post_id": "",
            "poster_path": str(poster_path) if poster_path else "",
            "caption": copy.get("caption", ""),
            **{f"poster_{key}": look.get(key, "") for key in ("template", "theme", "font", "language")},
        })
        with transaction() as queue:
            queued = find_item(queue, item["id"])  # None if it was deleted mid-post - the log row still stands
            if queued is not None:
                queued.update(status="posted", posted_at=now_iso(), fb_post_id=fb_post_id)
                for key in ("attempts", "claimed_at", "last_error", "scheduled_for"):  # the schedule is used up
                    queued.pop(key, None)


def record_instagram(item_id: str, fb_post_id: str, ig_post_id: str = "", ig_error: str = "") -> None:
    """Attach the outcome of the best-effort Instagram cross-post to the already-recorded item + log row."""
    with file_lock():
        with transaction() as queue:
            queued = find_item(queue, item_id)
            if queued is not None:
                queued.pop("ig_post_id", None)
                queued.pop("ig_error", None)
                if ig_post_id:
                    queued["ig_post_id"] = ig_post_id
                elif ig_error:
                    queued["ig_error"] = ig_error[:300]
        if ig_post_id:
            update_log_row(fb_post_id, {"ig_post_id": ig_post_id})


# --- posted log --------------------------------------------------------------

def read_log() -> list[dict]:
    path = config.POSTED_LOG_PATH
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _rows_to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=config.POSTED_LOG_FIELDS, lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in config.POSTED_LOG_FIELDS})
    return buf.getvalue()


def _log_header(path) -> list[str] | None:
    """The column names the log file was written with (None if there is no file yet)."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    with open(path, newline="", encoding="utf-8") as handle:
        return next(csv.reader(handle), None)


def append_log(row: dict) -> None:
    with file_lock():
        path = config.POSTED_LOG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        header = _log_header(path)
        if header is not None and header != config.POSTED_LOG_FIELDS:
            # Written before a column was added: appending would misalign every new row, so rewrite it with the
            # current columns (old rows keep their values, the new columns start blank).
            atomic_write(path, _rows_to_csv([*read_log(), row]))
            return
        is_new = header is None
        with open(path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=config.POSTED_LOG_FIELDS, lineterminator="\r\n")
            if is_new:
                writer.writeheader()
            writer.writerow({k: row.get(k, "") for k in config.POSTED_LOG_FIELDS})


def update_log_row(fb_post_id: str, changes: dict) -> bool:
    """Patch the row for one Facebook post. Re-reads under the lock, so a row
    appended by a concurrent run is never lost. Returns whether a row matched."""
    with file_lock():
        rows = read_log()
        hit = False
        for row in rows:
            if row.get("fb_post_id") == fb_post_id:
                row.update(changes)
                hit = True
        if hit:
            atomic_write(config.POSTED_LOG_PATH, _rows_to_csv(rows))
        return hit


def update_log_metrics(metrics_by_fb_id: dict[str, dict]) -> int:
    """Apply {fb_post_id: {"likes", "comments", "shares"}} in one atomic rewrite."""
    with file_lock():
        rows = read_log()
        updated = 0
        for row in rows:
            metrics = metrics_by_fb_id.get(row.get("fb_post_id", ""))
            if metrics:
                row.update({k: metrics[k] for k in ("likes", "comments", "shares")})
                updated += 1
        if updated:
            atomic_write(config.POSTED_LOG_PATH, _rows_to_csv(rows))
        return updated


def last_live_row() -> dict:
    """The most recent logged post that hasn't been removed with Undo."""
    rows = [r for r in read_log() if not r.get("deleted_at")]
    if not rows:
        raise RuntimeError("Nothing to undo - posted_log.csv has no live posts.")
    return rows[-1]


def mark_undone(fb_post_id: str) -> None:
    """Record that a post was taken down: stamp its log row, and park its queue
    item as a draft so it can be fixed and re-posted deliberately (never automatically)."""
    with file_lock():
        update_log_row(fb_post_id, {"deleted_at": now_iso()})
        with transaction() as queue:
            for item in queue:
                if item.get("fb_post_id") == fb_post_id:
                    item["status"] = "draft"
                    item["note"] = "Removed from Facebook with Undo - fix it, then set it to pending to post again."
                    for key in ("fb_post_id", "ig_post_id", "posted_at", "ig_error", "scheduled_for"):
                        item.pop(key, None)


# --- queue management helpers used by the dashboard ---------------------------------

_RUNTIME_KEYS = (
    "fb_post_id", "ig_post_id", "ig_error", "posted_at", "attempts", "claimed_at", "last_error",
    "source", "pms_unit_id", "pms_facts", "auto_withdrawn", "vacant_since", "scheduled_for",
)


def move_to_front(item_id: str) -> None:
    """Make a pending item the next one to post (a manual override of queue order).
    Its failed-attempt history is cleared, otherwise fewest-attempts-first could still put it behind others."""
    with transaction() as queue:
        item = find_item(queue, item_id)
        if item is None:
            raise QueueError(f"{item_id} not found.")
        if item.get("status") != "pending":
            raise QueueError(f"{item_id} is '{item.get('status')}' - only pending posts can be moved up the queue.")
        for key in ("attempts", "last_error", "claimed_at"):
            item.pop(key, None)
        queue.remove(item)
        first_pending = next((i for i, other in enumerate(queue) if other.get("status") == "pending"), len(queue))
        queue.insert(first_pending, item)


def duplicate_item(item_id: str) -> dict:
    """A draft copy of an item (same facts, photos and approved copy; none of its posting history)."""
    with transaction() as queue:
        source = find_item(queue, item_id)
        if source is None:
            raise QueueError(f"{item_id} not found.")
        clone = _copy.deepcopy(source)
        for key in _RUNTIME_KEYS:
            clone.pop(key, None)
        clone["id"] = f"{source.get('type', 'post')}-{uuid.uuid4().hex[:8]}"
        clone["status"] = "draft"
        clone["note"] = f"Copy of {item_id}. Check every fact, then set it to pending."
        queue.insert(queue.index(source) + 1, clone)
        return _copy.deepcopy(clone)


def bulk_set_status(ids: Iterable[str], status: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Set many items to 'pending' or 'draft'. Returns (changed ids, [(id, reason skipped)])."""
    wanted = set(ids)
    changed: list[str] = []
    skipped: list[tuple[str, str]] = []
    with transaction() as queue:
        for item in queue:
            item_id = item.get("id")
            if item_id not in wanted or item.get("status") == status:
                continue
            if item.get("status") == "posting":
                skipped.append((item_id, "it is being posted right now"))
            elif status == "pending" and item.get("status") == "posted":
                skipped.append((item_id, "it was already posted - duplicate it to post it again"))
            elif status == "pending" and (missing := missing_fields(item)):
                skipped.append((item_id, "missing " + ", ".join(missing)))
            else:
                item["status"] = status
                for key in ("attempts", "last_error", "claimed_at"):
                    item.pop(key, None)
                changed.append(item_id)
    return changed, skipped


def bulk_delete(ids: Iterable[str]) -> tuple[list[str], list[tuple[str, str]]]:
    wanted = set(ids)
    removed: list[str] = []
    skipped: list[tuple[str, str]] = []
    with transaction() as queue:
        kept = []
        for item in queue:
            if item.get("id") in wanted:
                if item.get("status") == "posting":
                    skipped.append((item["id"], "it is being posted right now"))
                    kept.append(item)
                else:
                    removed.append(item["id"])
            else:
                kept.append(item)
        queue[:] = kept
    return removed, skipped


# --- small persisted settings (choices made on the dashboard's Settings page) ----------

def _read_settings() -> dict:
    try:
        with open(config.SETTINGS_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def get_setting(key: str, default=None):
    return _read_settings().get(key, default)


def set_setting(key: str, value) -> None:
    with file_lock():
        data = _read_settings()
        data[key] = value
        atomic_write(config.SETTINGS_PATH, json.dumps(data, indent=2) + "\n")
