"""Automatic posting of posters into WhatsApp groups, through the linked number (see wa_link.py, wa_bridge/).

    .venv/bin/python whatsapp_auto.py --dry-run   # show what a run would send; sends nothing
    .venv/bin/python whatsapp_auto.py --run       # send (only if switched on in the dashboard)

Safe to run from cron every half hour: each run sends at most ONE post per group, never more than the daily
limit, only inside the sending hours, and only to groups switched on for it. A post is never sent to the same
group twice. Every message is public and can't be unsent, so the rules are conservative:

  * a clear refusal (not linked, group gone, ...) stops the run and is shown on the dashboard;
  * an unclear result (timeout, dropped connection) stops the run AND switches automatic sending off - a
    person checks WhatsApp, then switches it back on. Nothing is ever retried automatically.

This breaks WhatsApp's terms of service, which is why it is off by default; the linked number can be banned.
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import config
import content_generator
import gates
import permits
import poster_generator
import store
import wa_link
import whatsapp

try:
    import fcntl
except ImportError:  # not on Windows; the lock then simply doesn't exist
    fcntl = None  # type: ignore[assignment]

CAPTION_LIMIT = 1000  # WhatsApp shortens an image caption past about 1,024 characters
CONNECT_WAIT_SECONDS = 45
SEND_STATUSES = ("pending", "posted")  # drafts and failures are never sent

Log = Callable[[str], None]


# --- what could be sent ---------------------------------------------------------------------------

def _title(item: dict) -> str:
    return str(item.get("title") or item.get("topic") or item.get("id") or "post")


def sendable_posts(queue: list[dict], renders: dict) -> list[dict]:
    """Posts with a poster and approved copy, in sending order: pending first (queue order), then posted."""
    ready = []
    for item in queue:
        if item.get("type") not in store.VALID_TYPES or item.get("type") == "video":
            continue
        if item.get("status") not in SEND_STATUSES or not gates.eligible(item):  # no permit / not approved: stays put
            continue
        copy = content_generator.usable_override(item)
        poster = renders.get(item.get("id"))
        if copy and poster:
            ready.append({"item": item, "copy": copy, "poster": poster})
    ready.sort(key=lambda entry: 0 if entry["item"]["status"] == "pending" else 1)  # stable
    return ready


def _local_day(iso: str | None, fallback: datetime):
    try:
        return datetime.fromisoformat(iso or "").astimezone().date()
    except (TypeError, ValueError):
        return fallback.date()  # unreadable time: count it as today, the cautious way


def plan(data: dict, queue: list[dict], renders: dict, now: datetime) -> tuple[list[dict], list[str]]:
    """What each automatic group gets next: one post per group per run, within the daily limit.
    Returns ([{"group", "item", "copy", "poster"}], [why some groups get nothing])."""
    settings = whatsapp.auto_settings(data)
    ready = sendable_posts(queue, renders)
    today = now.astimezone().date()
    planned, notes = [], []
    for group in data["groups"]:
        if not (group.get("auto") and group.get("jid")):
            continue
        sent_today = sum(1 for s in data["sent"] if s["group_id"] == group["id"] and s.get("via") == "auto"
                         and _local_day(s.get("at"), now) == today)
        if sent_today >= settings["per_day"]:
            notes.append(f'{group["name"]}: already got {sent_today} today (limit {settings["per_day"]})')
            continue
        done = {s["item_id"] for s in data["sent"] if s["group_id"] == group["id"]}
        entry = next((r for r in ready if r["item"]["id"] not in done), None)
        if entry is None:
            notes.append(f'{group["name"]}: nothing new to send')
            continue
        planned.append({"group": group, **entry})
    return planned, notes


def _describe(planned: list[dict]) -> list[dict]:
    return [{"group": p["group"]["name"], "item_id": p["item"]["id"], "title": _title(p["item"]),
             "chars": len(_caption(p["group"], p))} for p in planned]


def _caption(group: dict, entry: dict) -> str:
    return whatsapp.caption_for(entry["copy"], group.get("language", "both"), permits.number_to_print(entry["item"]))


# --- sending --------------------------------------------------------------------------------------

def _send_post(group: dict, entry: dict) -> None:
    """Send one post and record it. Raises wa_link.BridgeError (nothing sent) or BridgeUncertain (unclear)."""
    item_id = entry["item"]["id"]
    text = _caption(group, entry)
    poster = str(entry["poster"])
    if len(text) <= CAPTION_LIMIT:
        wa_link.send(group["jid"], text, image_path=poster)
        whatsapp.mark_sent(item_id, group["id"], via="auto")
        return
    headline = str(entry["copy"].get("headline") or _title(entry["item"]))[:200]
    wa_link.send(group["jid"], headline, image_path=poster)
    whatsapp.mark_sent(item_id, group["id"], via="auto")  # the picture is out, so it counts even if the text fails
    wa_link.send(group["jid"], text)                      # too long for a caption: the full text follows


@contextmanager
def _run_lock():
    """One run at a time (cron and the dashboard's Send now could otherwise overlap and double-send)."""
    config.WA_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = open(config.WA_LOCK_PATH, "a+")
    try:
        if fcntl is not None:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        try:
            yield True
        finally:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


def run(*, dry: bool = False, now: datetime | None = None, sleep: Callable[[float], None] = time.sleep,
        pause: Callable[[float, float], float] = random.uniform, log: Log = print) -> dict:
    """One pass. Returns {"status", "message", "planned": [...], "sent": [...], "notes": [...]}.

    status: "dry_run", "sent", "paused", "outside_hours", "nothing_to_send", "already_running", "not_connected",
            "error" (the run stopped early - see message).
    """
    now = now or datetime.now().astimezone()
    data = whatsapp.load()
    settings = whatsapp.auto_settings(data)
    planned, notes = plan(data, store.load_queue(), poster_generator.latest_renders(), now)
    summary: dict = {"status": "", "message": "", "planned": _describe(planned), "sent": [], "notes": notes}

    def finish(status: str, message: str, record: bool = False) -> dict:
        summary.update(status=status, message=message)
        if record and not dry:
            whatsapp.record_run(status, message, summary["sent"])
        log(message)
        return summary

    in_hours = settings["hour_from"] <= now.astimezone().hour < settings["hour_to"]
    if dry:
        blockers = []
        if not settings["enabled"]:
            blockers.append("automatic sending is switched off")
        if not in_hours:
            blockers.append(f'it is outside the sending hours ({settings["hour_from"]}:00 to {settings["hour_to"]}:00)')
        text = f"Would send {len(planned)} post(s)"
        if blockers:
            text += f", but {' and '.join(blockers)}, so a live run would send nothing"
        return finish("dry_run", text + ".")
    if not settings["enabled"]:
        return finish("paused", "Automatic sending is switched off.")
    if not in_hours:
        return finish("outside_hours", f'Outside the sending hours ({settings["hour_from"]}:00 to '
                                       f'{settings["hour_to"]}:00).')
    if not planned:
        return finish("nothing_to_send", "Nothing to send: every group is up to date or at its daily limit.")

    with _run_lock() as got_lock:
        if not got_lock:
            return finish("already_running", "Another automatic run is already in progress.")
        try:
            wa_link.start()
        except wa_link.BridgeError as e:
            return finish("not_connected", str(e), record=True)
        link = wa_link.wait_until_connected(CONNECT_WAIT_SECONDS, sleep=sleep)
        if link["state"] != "connected":
            if link["state"] in ("qr", "disconnected"):
                reason = "WhatsApp needs to be linked again: scan the QR code on the WhatsApp page."
            else:
                reason = f'WhatsApp is not connected ({wa_link.STATE_LABELS.get(link["state"], link["state"])}).'
            return finish("not_connected", reason, record=True)

        for index, entry in enumerate(planned):
            if not whatsapp.auto_settings()["enabled"]:  # "Pause" pressed mid-run takes effect before the next send
                return finish("paused", f'Paused after {len(summary["sent"])} post(s).', record=True)
            group, label = entry["group"], f'"{_title(entry["item"])}" to {entry["group"]["name"]}'
            try:
                _send_post(group, entry)
            except wa_link.BridgeUncertain as e:
                whatsapp.set_auto_enabled(False, f"Unclear result sending {label}: {e}. Check the group in WhatsApp, "
                                                 "then switch automatic sending back on.")
                return finish("error", f"Stopped and switched off: unclear result sending {label} ({e}).", record=True)
            except wa_link.BridgeError as e:
                return finish("error", f"Stopped: could not send {label}: {e}", record=True)
            summary["sent"].append({"group": group["name"], "item_id": entry["item"]["id"]})
            log(f"Sent {label}.")
            if index < len(planned) - 1:
                sleep(pause(settings["pause_min"], settings["pause_max"]))
        return finish("sent", f'Sent {len(summary["sent"])} post(s).', record=True)


def run_in_background() -> None:
    """Start a live run without waiting for it (used by the dashboard's Send now: a run pauses between groups)."""
    log_path = config.BASE_DIR / "logs" / "whatsapp_auto.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--run"], cwd=config.BASE_DIR,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Post posters into WhatsApp groups through the linked number.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="show what would be sent; send nothing")
    mode.add_argument("--run", action="store_true", help="send (only if switched on in the dashboard)")
    args = parser.parse_args(argv)
    summary = run(dry=args.dry_run)
    for item in summary["planned"]:
        print(f'  {item["group"]}: {item["title"]} ({item["chars"]} characters)')
    for note in summary["notes"]:
        print(f"  {note}")
    return 1 if summary["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
