"""Background jobs: slow work runs off the web request, so the dashboard answers at once and shows progress.

Posting, dry runs, making posters, syncing listings, fetching engagement and testing connections wait on Claude,
Facebook or the property system, sometimes for minutes. Done inside the request, the page hangs, and a browser can
give up while the work carries on unseen. Instead the request starts a job and returns at once; the job runs on a
worker thread, and its record (status, progress lines, outcome) is what the pages show.

- Lanes: a job runs in a lane, one at a time and in the order they were started; different lanes run side by side.
  Everything that posts, or decides what posts next, shares one lane, so two of those can never interleave.
- Starting a job while one with the same key is waiting or running returns that job instead of a second one: a
  double click, or the same button in two tabs, does the work once.
- Records live in memory, and the newest HISTORY are saved to logs/jobs.json so the Activity page survives a
  restart. A job still waiting or running when the dashboard stopped is marked "interrupted" and is never re-run by
  itself: re-running a post could post it twice. (An item left "posting" is still flagged in the queue; store.py.)
- Stopping the dashboard (stop(), called once its server returns) lets a running job finish and record its result:
  worker threads are joined before the process exits. Jobs still waiting are marked interrupted, never started.
- Every line and message passes through setup_check.redact, so no configured secret is kept or shown.

INLINE (the tests set it) runs each job at once, in the caller's thread.
"""
from __future__ import annotations

import copy
import json
import secrets
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import NamedTuple

import config
import store

Log = Callable[[str], None]

ACTIVE = ("queued", "running")
FINISHED = ("done", "failed", "cancelled", "interrupted")
REQUIRED = ("id", "kind", "key", "label", "lane", "status")   # what a saved record must have to be read back
HISTORY = 50          # records kept (in memory and on disk); waiting and running ones are always kept
MAX_LINES = 400       # progress lines kept per job (the newest)
MAX_TEXT = 4000       # characters kept per line or message
SAVE_EVERY = 1.0      # seconds between saves while a running job only adds progress lines
INLINE = False


class Outcome(NamedTuple):
    """What a job tells the person when it is done."""
    message: str
    level: str = "success"   # "success" or "error"
    redirect: str = ""       # a path on this site to go to once it is done ("" = stay on the page)
    summary: str = ""        # one line for the Activity list ("" = the message's first line)


Work = Callable[[Log], "Outcome | str | None"]

_lock = threading.RLock()
_jobs: dict[str, dict] = {}                     # id -> record, oldest first
_finished_events: dict[str, threading.Event] = {}
_lanes: dict[str, ThreadPoolExecutor] = {}
_loaded = False
_stopping = False
_last_save = 0.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean(text) -> str:
    import setup_check  # here, not at the top: it reads much of the project, and only redact is needed
    return setup_check.redact(text)[:MAX_TEXT]


def _safe_path(path: str) -> str:
    """Only a path on this site: the browser is sent there when the job is done. ("/\\host" is refused too: browsers
    read it as "//host", another site.)"""
    ok = (isinstance(path, str) and path.startswith("/") and not path.startswith("//") and "\\" not in path
          and path.isprintable())
    return path if ok else ""


# --- the saved records ---------------------------------------------------------------------------

def _save() -> None:
    """Write the newest records. Best effort: the records in memory stay right even if the disk is full."""
    global _last_save
    with _lock:
        _last_save = time.monotonic()
        text = json.dumps(list(_jobs.values())[-HISTORY:], ensure_ascii=False, indent=1) + "\n"
        try:
            store.atomic_write(config.JOBS_PATH, text)
        except OSError as e:
            print(f"jobs: could not save {config.JOBS_PATH.name}: {e}", file=sys.stderr)


def _ensure_loaded() -> None:
    """Read the saved records once per process. One left waiting or running was cut off when the dashboard stopped."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        saved = json.loads(config.JOBS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = []
    cut_off = False
    for record in saved if isinstance(saved, list) else []:
        whole = isinstance(record, dict) and all(isinstance(record.get(k), str) for k in REQUIRED)
        if not whole or record["id"] in _jobs:
            continue                                            # a damaged entry is left out, not trusted
        if not isinstance(record.get("lines"), list):
            record["lines"] = []
        if record.get("status") in ACTIVE:
            record.update(status="interrupted", level="error", finished_at=_now(), redirect="",
                          message=f"{record.get('label') or 'This job'} was cut off: the dashboard stopped before it "
                                  "finished. Nothing is retried by itself, so check the result before running it "
                                  "again.")
            cut_off = True
        _jobs[record["id"]] = record
    if cut_off:
        _save()


def _trim() -> None:
    finished = [job_id for job_id, record in _jobs.items() if record["status"] not in ACTIVE]
    for job_id in finished[:max(0, len(_jobs) - HISTORY)]:
        del _jobs[job_id]


# --- running ---------------------------------------------------------------------------------------

def _lane(name: str) -> ThreadPoolExecutor:
    with _lock:
        pool = _lanes.get(name)
        if pool is None:
            pool = _lanes[name] = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"job-{name}")
        return pool


def submit(kind: str, work: Work, *, label: str, lane: str, key: str | None = None) -> tuple[dict, bool]:
    """Start `work` as a job; returns (a copy of its record, whether it is a new one).

    `work(log)` reports progress through `log` and returns what to tell the person (an Outcome, or a plain message
    for success); raising an exception counts as failing. While a job with the same `key` (by default the kind) is
    waiting or running, that job is returned and nothing new starts."""
    key = key or kind
    with _lock:
        _ensure_loaded()
        current = next((r for r in _jobs.values() if r["key"] == key and r["status"] in ACTIVE), None)
        if current is not None:
            return copy.deepcopy(current), False
        job_id = secrets.token_hex(8)
        _jobs[job_id] = {"id": job_id, "kind": kind, "key": key, "label": label, "lane": lane, "status": "queued",
                         "created_at": _now(), "started_at": "", "finished_at": "", "lines": [], "dropped": 0,
                         "message": "", "summary": "", "level": "", "redirect": ""}
        _finished_events[job_id] = threading.Event()
        _trim()
        _save()
        queued = copy.deepcopy(_jobs[job_id])
    if INLINE:
        _execute(job_id, work)
    else:
        _lane(lane).submit(_execute, job_id, work)
    return get(job_id) or queued, True


def _execute(job_id: str, work: Work) -> None:
    with _lock:
        record = _jobs.get(job_id)
        if record is None or record["status"] != "queued":
            return                                              # cancelled while it waited (or forgotten)
        label = record["label"]
        if _stopping:                                           # the dashboard is stopping: never start it now
            record.update(status="interrupted", level="error", finished_at=_now(),
                          message=f"{label} didn't start: the dashboard was stopping.")
            _save()
            _signal(job_id)
            return
        record.update(status="running", started_at=_now())
        _save()
    outcome = Outcome(f"{label} stopped unexpectedly.", "error")
    try:
        result = work(lambda line: _add_line(job_id, line))
        outcome = result if isinstance(result, Outcome) else Outcome(str(result) if result else f"{label}: done.")
    except Exception as e:  # noqa: BLE001 - whatever went wrong is the job's result, shown to the person
        outcome = Outcome(f"{label} failed: {e or type(e).__name__}", "error")
    finally:
        _finish(job_id, outcome)


def _add_line(job_id: str, line) -> None:
    text = _clean(line)
    with _lock:
        record = _jobs.get(job_id)
        if record is None:
            return
        record["lines"].append(text)
        over = len(record["lines"]) - MAX_LINES
        if over > 0:                        # keep the newest; count the rest, so line numbers stay the same
            del record["lines"][:over]
            record["dropped"] = record.get("dropped", 0) + over
        if time.monotonic() - _last_save >= SAVE_EVERY:
            _save()


def _finish(job_id: str, outcome: Outcome) -> None:
    error = outcome.level == "error"
    message = _clean(outcome.message)       # before taking the lock: page requests must never wait on this
    summary = _clean(outcome.summary)[:300]
    with _lock:
        record = _jobs.get(job_id)
        if record is None:
            return
        record.update(status="failed" if error else "done", level="error" if error else "success",
                      finished_at=_now(), message=message, summary=summary, redirect=_safe_path(outcome.redirect))
        _save()
        _signal(job_id)


def _signal(job_id: str) -> None:
    event = _finished_events.pop(job_id, None)
    if event is not None:
        event.set()


# --- reading and managing ----------------------------------------------------------------------------

def get(job_id: str) -> dict | None:
    """A copy of one job's record, or None."""
    with _lock:
        _ensure_loaded()
        record = _jobs.get(job_id)
        return copy.deepcopy(record) if record is not None else None


def recent(limit: int = HISTORY) -> list[dict]:
    """Copies of the newest records, newest first."""
    with _lock:
        _ensure_loaded()
        return [copy.deepcopy(r) for r in reversed(list(_jobs.values()))][:limit]


def cancel(job_id: str) -> bool:
    """Cancel a job that hasn't started. A running one can't be stopped half way: a post may already be out."""
    with _lock:
        _ensure_loaded()
        record = _jobs.get(job_id)
        if record is None or record["status"] != "queued":
            return False
        record.update(status="cancelled", level="info", finished_at=_now(),
                      message=f"{record['label']} was cancelled before it started.")
        _save()
        _signal(job_id)
    return True


def wait(job_id: str, timeout: float | None = None) -> dict | None:
    """Block until the job has finished (or `timeout` seconds pass), then return its record. For tests and scripts."""
    with _lock:
        event = _finished_events.get(job_id)
    if event is not None:
        event.wait(timeout)
    return get(job_id)


def stop() -> list[str]:
    """The dashboard is stopping: start nothing more. Jobs still waiting are marked interrupted and never run; a
    running one is left to finish (its thread is joined before the process exits), so a post isn't cut off half way.
    Returns the labels of the jobs still running, for the console."""
    global _stopping
    with _lock:
        _stopping = True
        running = []
        for record in _jobs.values():
            if record["status"] == "queued":
                record.update(status="interrupted", level="error", finished_at=_now(),
                              message=f"{record['label']} didn't start: the dashboard was stopping.")
                _signal(record["id"])
            elif record["status"] == "running":
                running.append(record["label"])
        _save()
    return running


def last_line(record: dict) -> str:
    """The newest progress line (the last line of it, if it ran over several), for a one-line progress note."""
    for entry in reversed(record.get("lines") or []):
        for line in reversed(entry.splitlines()):
            if line.strip():
                return line.strip()
    return ""


def seconds(record: dict) -> float | None:
    """How long it ran (so far, if it is still running); None if it never started."""
    try:
        start = datetime.fromisoformat(record["started_at"])
    except (KeyError, TypeError, ValueError):
        return None
    try:
        end = datetime.fromisoformat(record["finished_at"])
    except (KeyError, TypeError, ValueError):
        end = datetime.now(timezone.utc)
    return max(0.0, (end - start).total_seconds())


def reset() -> None:
    """Forget every job and let the workers go (tests: each one starts from nothing)."""
    global _loaded, _last_save, _stopping
    with _lock:
        _stopping = False
        pools = list(_lanes.values())
        events = list(_finished_events.values())
        _lanes.clear()
        _jobs.clear()
        _finished_events.clear()
        _loaded = False
        _last_save = 0.0
    for event in events:
        event.set()
    for pool in pools:
        pool.shutdown(wait=False, cancel_futures=True)
