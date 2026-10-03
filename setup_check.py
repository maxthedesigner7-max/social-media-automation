"""Setup check: what is ready, and what still stands between you and the first real post.

Everything you have to do yourself (keys in .env, turning the schedule on, linking WhatsApp, the Meta app for lead
capture, having the Arabic text read by someone who knows it) is listed in one place with a plain "done / to do"
answer, and the fix. The same checks run from the dashboard's Setup page and from the command line:

    .venv/bin/python setup_check.py             # offline checks only
    .venv/bin/python setup_check.py --connect   # also ask Facebook and Claude a read-only question each

What it promises:
- It never shows a secret: it says whether a key is *set*, by name. Error text that comes back from Facebook or
  Claude is scrubbed of every configured secret before it is kept or shown.
- It never posts, generates text, sends or changes anything. The connection tests only ask read-only questions
  (which Page is this token for, is this key accepted), and only when you ask.
- It never changes your computer's settings: cron is only *read* (`crontab -l`).
- A check that can't be answered says so instead of guessing, and one broken check can't hide the others.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import config
import content_generator
import forecast
import gates
import poster_generator
import schedule
import store
import wa_link
import whatsapp

STATES = ("done", "todo", "attention", "optional", "unknown")
STATE_LABELS = {"done": "Done", "todo": "To do", "attention": "Check", "optional": "Optional", "unknown": "Not tested"}
GROUPS = (
    ("posting", "To post at all"),
    ("content", "What would post"),
    ("automation", "Running by itself"),
    ("extras", "Optional extras"),
)
MANUAL = {"arabic_reviewed": "Someone who reads Arabic has checked the Arabic captions and poster text"}
SECRET_NAMES = ("ANTHROPIC_API_KEY", "FB_PAGE_ACCESS_TOKEN", "FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN",
                "PMS_API_KEY", "DASHBOARD_PASSWORD", "DASHBOARD_SECRET_KEY")
CONNECTION_KEYS = ("claude_connection", "facebook_connection", "instagram_connection")
# What decides "ready to post": without these nothing can go out. Everything else (a file permission, one ad without
# a permit, an unchecked Arabic caption, Instagram, the schedule) is worth doing but doesn't stop other posts.
BLOCKING = ("anthropic_key", "facebook_page", "claude_connection", "facebook_connection", "content_next", "queue_file")


def redact(text) -> str:
    """`text` with every configured secret replaced, so nothing that came back from a service can leak one."""
    out = str(text)
    for name in SECRET_NAMES:
        value = getattr(config, name, None)
        if isinstance(value, str) and len(value) >= 6:
            out = out.replace(value, "[hidden]")
    return out


def _check(key: str, group: str, title: str, state: str, detail: str = "", fix: str = "", command: str = "",
           manual: str = "") -> dict:
    return {"key": key, "group": group, "title": title, "state": state, "detail": detail, "fix": fix,
            "command": command, "manual": manual, "label": STATE_LABELS[state]}


def _names(names: list[str]) -> str:
    return " and ".join(names)


def _ago(seconds: float) -> str:
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        count, unit = int(seconds // 60), "minute"
    elif seconds < 86400:
        count, unit = int(seconds // 3600), "hour"
    else:
        count, unit = int(seconds // 86400), "day"
    return f"{count} {unit}{'' if count == 1 else 's'} ago"


# --- what is on disk and in the queue ---------------------------------------------------------------

def _queue() -> tuple[list[dict], str | None]:
    """The queue, and why it can't be read (None if it can). An unreadable queue is reported, not treated as empty."""
    try:
        return store.load_queue(), None
    except store.QueueError as e:
        return [], str(e)


def _pending_needing_text(queue: list[dict]) -> int:
    """Pending posts whose text would be written by Claude at the moment of posting (no saved text yet)."""
    return sum(1 for i in queue if i.get("status") == "pending" and content_generator.usable_override(i) is None)


def _title(item: dict) -> str:
    text = str(item.get("title") or item.get("topic") or item.get("id") or "a post")
    if len(text) <= 60:
        return text
    cut = text[:59]
    if text[59] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]            # never stop in the middle of a word
    return cut.rstrip() + "…"


def _arabic_posts(queue: list[dict]) -> int:
    def has_arabic(item: dict) -> bool:
        copy = given if isinstance(given := item.get("copy_override"), dict) else {}
        return any(copy.get(k) for k in ("caption_ar", "headline_ar", "body_ar"))
    return sum(1 for i in queue if has_arabic(i))


def ticks() -> dict:
    saved = store.get_setting("setup_ticks", {})
    return {k: saved.get(k) is True for k in MANUAL} if isinstance(saved, dict) else {k: False for k in MANUAL}


def set_tick(key: str, done: bool) -> None:
    if key not in MANUAL:
        raise ValueError("Unknown setup item.")
    saved = store.get_setting("setup_ticks", {})
    saved = dict(saved) if isinstance(saved, dict) else {}
    saved[key] = bool(done)
    store.set_setting("setup_ticks", saved)


# --- the checks -------------------------------------------------------------------------------------

def _anthropic(queue: list[dict]) -> dict:
    title = "Claude is set up to write captions"
    if config.ANTHROPIC_API_KEY:
        return _check("anthropic_key", "posting", title, "done", "ANTHROPIC_API_KEY is set.")
    needy = _pending_needing_text(queue)
    fix = "Add ANTHROPIC_API_KEY to .env (a key from console.anthropic.com), then restart the dashboard."
    if needy:
        return _check("anthropic_key", "posting", title, "todo",
                      f"ANTHROPIC_API_KEY isn't set, and {needy} pending post{'' if needy == 1 else 's'} "
                      f"{'has' if needy == 1 else 'have'} no saved text, so Claude would have to write it.", fix)
    return _check("anthropic_key", "posting", title, "optional",
                  "ANTHROPIC_API_KEY isn't set. Every pending post already has saved text, so they can go out "
                  "without it; it is needed to write new text and to top up the queue.", fix)


def _facebook() -> dict:
    missing = [n for n in ("FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN") if not getattr(config, n)]
    title = "The Facebook Page is connected"
    if not missing:
        return _check("facebook_page", "posting", title, "done", "FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN are set.")
    verb = "is" if len(missing) == 1 else "are"
    return _check("facebook_page", "posting", title, "todo", f"{_names(missing)} {verb} not set, so nothing can be "
                  "posted.", "Add them to .env (README, step 2 explains the token), then restart the dashboard.")


def _env_file() -> dict:
    title = "The .env file is private to you"
    path = config.BASE_DIR / ".env"
    if not path.is_file():
        return _check("env_private", "posting", title, "optional",
                      "There is no .env file (settings are read from the environment instead).",
                      "Otherwise copy .env.example to .env and fill it in.")
    if os.name != "posix":
        return _check("env_private", "posting", title, "optional", "Can't check file permissions on this system.")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        return _check("env_private", "posting", title, "attention",
                      "Other people who use this computer can read .env, and it holds your keys.",
                      "Make it readable by you only.", command="chmod 600 .env")
    return _check("env_private", "posting", title, "done", "Only you can read .env.")


def _fonts() -> dict:
    title = "Poster fonts are installed"
    default = poster_generator.FONT_PAIRS.get(poster_generator.DEFAULT_FONT, {})
    if default.get("regular") and default.get("bold"):
        return _check("fonts", "posting", title, "done", "Arial (the default poster font) was found.")
    return _check("fonts", "posting", title, "attention",
                  "The default poster font (Arial) wasn't found, so posters would use a plainer fallback.",
                  "Install Arial (or Liberation Sans on Linux).")


def _saved_test(key: str, title: str, needs: bool, needs_text: str) -> dict:
    """A connection row: what the last "Test connections" said, or that it hasn't been run."""
    if not needs:
        return _check(key, "posting", title, "unknown", needs_text)
    saved = last_connection_test()
    found = saved["results"].get(key) if saved else None
    if not saved or not found:
        return _check(key, "posting", title, "unknown", "Not tested yet.",
                      "Choose Test connections at the top of this page.")
    when = f" (tested {saved['ago']})" if saved.get("ago") else ""
    return _check(key, "posting", title, "done" if found["state"] == "done" else "attention",
                  found["detail"] + when, "" if found["state"] == "done" else "Fix it, then test again.")


def _content(queue: list[dict], problem: str | None) -> list[dict]:
    if problem:
        return [_check("queue_file", "content", "The queue can be read", "attention", redact(problem)[:300],
                       "Fix or delete content/content_queue.json, then reload this page.")]
    rows = []
    pending = [i for i in queue if i.get("status") == "pending"]
    held = gates.held(queue)
    nxt = store.peek_next(eligible=gates.eligible) if pending else None
    renders = poster_generator.latest_renders()
    ready = sum(1 for i in pending if i.get("type") != "video" and content_generator.usable_override(i)
                and i.get("id") in renders)
    title = "There is something ready to post"
    if not pending:
        rows.append(_check("content_next", "content", title, "todo", "Nothing is pending.",
                           "Add a post in the Queue, or set a draft to pending."))
    elif nxt is not None:
        rows.append(_check("content_next", "content", title, "done",
                           f"{len(pending)} pending, {ready} with saved text and a poster. "
                           f"Next to post: {_title(nxt)}"))
    else:
        reasons = []
        for reason, noun in (("permit", "ad{s} waiting for a valid permit"),
                             ("approval", "post{s} waiting for approval"), ("schedule", "post{s} not due yet")):
            n = len(held[reason])
            if n:
                reasons.append(f"{n} " + noun.format(s="" if n == 1 else "s"))
        rows.append(_check("content_next", "content", title, "attention",
                           f"{len(pending)} pending, but none can go out right now: " + ", ".join(reasons) + ".",
                           "Open the Queue to see each one and why."))
    blocked = held["permit"]
    if blocked:
        names = ", ".join(_title(i) for i in blocked[:3]) + ("…" if len(blocked) > 3 else "")
        rows.append(_check("content_permits", "content", "Property ads have a valid permit", "attention",
                           f"{len(blocked)} pending ad{'' if len(blocked) == 1 else 's'} can't post without one "
                           f"({names}).",
                           "Add the permit number and expiry under Edit details, or choose a different rule in "
                           "Settings, Property ad permits."))
    summary = schedule.summary(queue)
    if summary["missed"]:
        rows.append(_check("content_schedule", "content", "Scheduled posts are on time", "attention",
                           f"{summary['missed']} scheduled post{'' if summary['missed'] == 1 else 's'} missed "
                           f"{'its' if summary['missed'] == 1 else 'their'} time and won't be posted late.",
                           "Set a new time or remove the schedule on the Schedule page."))
    arabic = _arabic_posts(queue)
    if arabic:
        done = ticks()["arabic_reviewed"]
        rows.append(_check("arabic_reviewed", "content", MANUAL["arabic_reviewed"], "done" if done else "todo",
                           f"{arabic} post{'' if arabic == 1 else 's'} {'has' if arabic == 1 else 'have'} Arabic text "
                           "that was written by an AI and hasn't been checked. Mark this done once someone has.",
                           manual="arabic_reviewed"))
    return rows


def _crontab() -> list[str] | None:
    """Lines of this user's crontab ([] if there is none), or None if it can't be read. Read-only."""
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 0:
        return done.stdout.splitlines()
    return [] if "no crontab" in (done.stderr or "").lower() else None


def cron_lines() -> list[str] | None:
    """This user's crontab lines ([] if none, None if it can't be read). Read-only."""
    return _crontab()


PROTECTED_FOLDERS = ("Desktop", "Documents", "Downloads")


def protected_folder(project: Path, home: Path) -> str | None:
    """The macOS-protected home folder the project really lives in (Desktop, Documents, Downloads), or None. macOS
    stops cron from reading or writing there, so a job for a project in one of them fails every time."""
    here = project.resolve()
    for name in PROTECTED_FOLDERS:
        folder = (home / name).resolve()
        if here == folder or folder in here.parents:
            return name
    return None


def _last_posting_run() -> datetime | None:
    """When the posting job last ran: the newer of logs/cron.log's last write (the job wrote it, whether it worked or
    not) and the time in last_run.json when that run succeeded (a run started by hand that posted, or found nothing to
    post, makes up for a missed one; a hand run that failed, say for missing keys, does not). None if neither says."""
    found = []
    try:
        found.append(datetime.fromtimestamp((config.BASE_DIR / "logs" / "cron.log").stat().st_mtime, tz=timezone.utc))
    except OSError:
        pass
    try:
        record = json.loads(config.LAST_RUN_PATH.read_text(encoding="utf-8"))
        if record["status"] == "success":
            found.append(datetime.fromisoformat(record["at"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return max((when for when in found if when.tzinfo), default=None)


def _missed_runs(lines: list[str]) -> list[dict]:
    """A row (only when there is something to say) for posting runs that came and went with nothing recorded, most
    often because the Mac was asleep or off: macOS cron doesn't catch up, so that day's post was never made."""
    slots = forecast.slots_from_cron(lines)
    now = schedule.now()
    missed = forecast.missed_runs(slots, _last_posting_run(), now, tz=schedule.local_tz()) if slots else []
    if not missed:
        return []
    when = forecast.describe_runs(missed, now)
    made = "that post was" if len(missed) == 1 else "those posts were"
    return [_check("cron_missed", "automation", "Scheduled runs happen on time", "attention",
                   f"The posting job didn't run at {when}: nothing was recorded then, so this Mac was most likely "
                   f"asleep or off. A missed run is not made up later, so {made} not made.",
                   "Keep the Mac awake at the run times: plugged in, with System Settings, Battery, \"Prevent "
                   "automatic sleeping on power adapter when the display is off\" on. Or use GitHub Actions instead "
                   "(README step 7, Option B), which doesn't need this Mac.")]


def _cron(queue: list[dict]) -> list[dict]:
    title = "It runs on a schedule"
    lines = _crontab()
    if lines is None:
        return [_check("cron", "automation", title, "unknown", "This computer's schedule (cron) couldn't be read.",
                       "If you use GitHub Actions instead, nothing is needed here.")]
    ours = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#") and "run_cycle.py" in ln]
    normal = [ln for ln in ours if "--scheduled-only" not in ln]
    frequent = [ln for ln in ours if "--scheduled-only" in ln]
    rows = []
    if not normal:
        rows.append(_check("cron", "automation", title, "todo",
                           "No posting job was found in this Mac's schedule (cron). Nothing posts by itself yet. "
                           "If you use GitHub Actions instead, ignore this.",
                           "Add the line from README step 7 (Option A): crontab -e. This computer must be on and "
                           "awake at those times."))
    elif not any(str(config.BASE_DIR) in ln or str(config.BASE_DIR.resolve()) in ln for ln in normal):
        rows.append(_check("cron", "automation", title, "attention",
                           "A posting job exists, but it points at a different folder than this project.",
                           "Check the path in crontab -e."))
    elif (folder := protected_folder(config.BASE_DIR, Path.home())) is not None:
        rows.append(_check("cron", "automation", title, "attention",
                           f"A posting job exists, but the project is in your {folder} folder, where macOS stops cron "
                           "from reading or writing: every run fails with \"Operation not permitted\".",
                           "Move the project to ~/Projects (leave a shortcut where it was) and point crontab -e at "
                           "the new folder. README step 7 explains why."))
    else:
        when = " ".join(normal[0].split()[:5])
        detail = f"Posting job found (schedule: {when})."
        try:
            last = _ago(datetime.now().timestamp() - (config.BASE_DIR / "logs" / "cron.log").stat().st_mtime)
            detail += f" It last ran {last}."
        except OSError:
            detail += (" It hasn't run yet: after its first scheduled time logs/cron.log should appear. If it doesn't, "
                       "cron's errors are emailed to this Mac's local mailbox (run: mail); README step 7 covers the "
                       "usual cause.")
        rows.append(_check("cron", "automation", title, "done", detail))
        rows.extend(_missed_runs(lines))
    counts = schedule.summary(queue)
    waiting = counts["waiting"] + counts["due"]
    if waiting or frequent:
        if frequent:
            rows.append(_check("cron_scheduled", "automation", "Scheduled posts go out on time", "done",
                               "A job that posts scheduled posts every few minutes was found."))
        else:
            rows.append(_check("cron_scheduled", "automation", "Scheduled posts go out on time", "attention",
                               f"{waiting} post{'' if waiting == 1 else 's'} {'has' if waiting == 1 else 'have'} a "
                               "time, but nothing checks every few minutes, so they go out at the next normal run.",
                               "Add the run_cycle.py --scheduled-only line from README step 7."))
    return rows


def _whatsapp() -> dict:
    title = "WhatsApp"
    if not wa_link.enabled():
        return _check("whatsapp", "extras", title, "optional", "Switched off (WA_BRIDGE_URL is blank).")
    groups = whatsapp.load().get("groups", [])
    chosen = sum(1 for g in groups if isinstance(g, dict) and g.get("auto"))
    state = wa_link.status(timeout=1)
    auto = whatsapp.auto_settings()
    if state["state"] == "connected":
        detail = "Linked. Automatic sending is " + (f"ON for {chosen} group{'' if chosen == 1 else 's'}."
                                                     if auto["enabled"] else "off.")
        return _check("whatsapp", "extras", title, "done", detail)
    if state["state"] == "qr":
        return _check("whatsapp", "extras", title, "attention", "Waiting for you to scan the QR code.",
                      "Open WhatsApp in the dashboard and scan it with the company phone.")
    problem = wa_link.install_problem()
    if problem:
        return _check("whatsapp", "extras", title, "optional", f"Not linked. {problem}")
    return _check("whatsapp", "extras", title, "optional", "Not linked. Sharing posts by hand works without it.",
                  "To send automatically: Dashboard, WhatsApp, Link WhatsApp.")


def _alerts() -> dict:
    title = "Failure alerts"
    try:
        settings = whatsapp.alert_settings()
    except store.QueueError:
        return _check("alerts", "extras", title, "unknown", "The WhatsApp settings file can't be read.")
    if settings["missing"]:
        return _check("alerts", "extras", title, "attention", "The group chosen for alerts is no longer in the list, "
                      "so a failed run only shows on this Mac.", "Choose another group: Dashboard, WhatsApp, "
                      "Failure alerts.")
    if settings["group"] is None:
        return _check("alerts", "extras", title, "optional", "Not set up: a failed run only shows on this Mac's "
                      "screen and in the dashboard.", "To be told on WhatsApp: Dashboard, WhatsApp, Failure alerts.")
    name, last = settings["group"]["name"], settings["last"]
    if last and last.get("status") == "failed":
        return _check("alerts", "extras", title, "attention", f'Alerts go to "{name}", but the last one could not be '
                      f'sent: {redact(last.get("detail") or "")}', "Check WhatsApp is linked, then use Send a test "
                      "alert on the WhatsApp page.")
    return _check("alerts", "extras", title, "done", f'A failed run is reported in the WhatsApp group "{name}".')


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _lead_capture() -> dict:
    import fb_inbox
    title = "Facebook lead capture"
    missing = [n for n in ("FB_APP_SECRET", "FB_WEBHOOK_VERIFY_TOKEN") if not getattr(config, n)]
    if missing:
        return _check("lead_capture", "extras", title, "optional", f"Not set up ({_names(missing)} not set). "
                      "Comments, messages and lead forms won't reach the inbox.",
                      "README, Facebook lead capture, lists the steps on the Meta side.")
    if not _port_open("127.0.0.1", config.FB_WEBHOOK_PORT):
        return _check("lead_capture", "extras", title, "attention", "The receiver isn't running.",
                      "Start it and keep it running.", command="python fb_webhook.py")
    try:
        last = fb_inbox.last_delivery()
    except store.QueueError:
        last = None
    if last:
        return _check("lead_capture", "extras", title, "done",
                      "The receiver is running and Facebook has sent something.")
    return _check("lead_capture", "extras", title, "attention",
                  "The receiver is running, but Facebook hasn't sent anything yet.",
                  "Try python tools/send_test_webhook.py first to check the receiver itself; then, in your Meta "
                  "app, check the callback URL and the subscribed fields, and use its own Test button.")


def last_pms_sync() -> dict | None:
    """{"at", "ago", "url", "ok", "seen", "skipped_invalid", "error"} from the last listing sync, or None if there
    hasn't been one. A damaged file reads as "hasn't synced"."""
    try:
        data = json.loads(config.PMS_SYNC_PATH.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(data["at"])
        record = {"url": str(data["url"]), "ok": data["ok"] is True, "seen": int(data.get("seen") or 0),
                  "skipped_invalid": int(data.get("skipped_invalid") or 0), "error": redact(data.get("error") or "")}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return {**record, "at": data["at"], "ago": _ago((datetime.now(at.tzinfo) - at).total_seconds())}


def _pms_failure(error: str, ago: str) -> tuple[str, str]:
    """(what happened, what to do) for a failed sync, read from the error it recorded."""
    url = config.PMS_API_URL
    if "returned 401" in error or "returned 403" in error:
        return (f"The last sync ({ago}) was turned down: the PMS didn't accept the key.",
                "PMS_API_KEY in .env must match MARKETING_API_KEY in the PMS's own .env.")
    if "returned 404" in error:
        return (f'The last sync ({ago}) failed: {url} answered "not found".',
                "Something other than the PMS answers at that address, or that PMS doesn't have the listings feed "
                "yet. Check PMS_API_URL in .env, or leave it blank to stop syncing.")
    if "returned 406" in error:
        return (f"The last sync ({ago}) was blocked by the web server's firewall (406).",
                "Ask the hosting company to let requests to /api/marketing/vacant-units through (ModSecurity).")
    if error.startswith("Could not reach"):
        return (f"The last sync ({ago}) failed: nothing answered at {url}.",
                "Is the PMS running, and is PMS_API_URL in .env right? Leave it blank to stop syncing.")
    return f"The last sync ({ago}) failed: {error[:160]}", "Check PMS_API_URL and PMS_API_KEY in .env."


def _pms() -> dict:
    title = "Property management system"
    if not (config.PMS_API_URL and config.PMS_API_KEY):
        return _check("pms", "extras", title, "optional", "Not connected. Listings stay manual.")
    last = last_pms_sync()
    if last is None or last["url"] != config.PMS_API_URL:
        return _check("pms", "extras", title, "unknown",
                      "Set up, but it hasn't synced with this address yet. It syncs at the start of every posting run.",
                      "To try it now, use Sync listings now on the Overview page.")
    if not last["ok"]:
        detail, fix = _pms_failure(last["error"], last["ago"])
        return _check("pms", "extras", title, "attention", detail, fix)
    seen, skipped = last["seen"], last["skipped_invalid"]
    if not seen:
        return _check("pms", "extras", title, "done",
                      f"Connected: the last sync ({last['ago']}) found no vacant units to advertise. A unit shows up "
                      "once it is vacant and has a listing price in the PMS.")
    detail = f"Connected: the last sync ({last['ago']}) found {seen} vacant unit{'' if seen == 1 else 's'}"
    detail += f"; {skipped} had too little information to advertise." if skipped else " to advertise."
    return _check("pms", "extras", title, "done", detail)


def _simple(key: str, title: str, on: bool, on_text: str, off_text: str) -> dict:
    return _check(key, "extras", title, "done" if on else "optional", on_text if on else off_text)


def run_all() -> list[dict]:
    """Every check, in display order. A check that fails unexpectedly becomes "unknown" instead of hiding the rest."""
    queue, queue_problem = _queue()
    have_key, have_page = bool(config.ANTHROPIC_API_KEY), bool(config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN)
    steps = (
        lambda: [_anthropic(queue)],
        lambda: [_facebook()],
        lambda: [_saved_test("claude_connection", "Claude accepts the key", have_key,
                             "Needs ANTHROPIC_API_KEY first.")],
        lambda: [_saved_test("facebook_connection", "Facebook accepts the token for this Page", have_page,
                             "Needs FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN first.")],
        lambda: [_saved_test("instagram_connection", "Instagram is linked to the Page", have_page,
                             "Needs FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN first.")],
        lambda: [_env_file()],
        lambda: [_fonts()],
        lambda: _content(queue, queue_problem),
        lambda: _cron(queue),
        lambda: [_whatsapp()],
        lambda: [_alerts()],
        lambda: [_lead_capture()],
        lambda: [_pms()],
        lambda: [_simple("dashboard_login", "Dashboard login", bool(config.DASHBOARD_USERNAME and
                                                                    config.DASHBOARD_PASSWORD),
                         "A password is required.", "Not needed while this only runs on your own computer.")],
    )
    rows: list[dict] = []
    for number, step in enumerate(steps):
        try:
            rows += step()
        except Exception as e:  # noqa: BLE001 - one broken check must not blank the page
            rows.append(_check(f"check_{number}", "extras", "A check couldn't run", "unknown",
                               f"{type(e).__name__}: {redact(e)}"[:200]))
    return rows


def grouped(rows: list[dict]) -> list[dict]:
    found: list[dict] = [{"key": key, "label": label, "rows": [r for r in rows if r["group"] == key]}
                         for key, label in GROUPS if any(r["group"] == key for r in rows)]
    for group in found:
        group["done"] = sum(1 for r in group["rows"] if r["state"] == "done")
        group["total"] = len(group["rows"])
    return found


def summary(rows: list[dict]) -> dict:
    """Counts, and whether a post could go out (nothing to do or check among the BLOCKING items)."""
    counts = {state: sum(1 for r in rows if r["state"] == state) for state in STATES}
    blocking = [r for r in rows if r["key"] in BLOCKING and r["state"] in ("todo", "attention")]
    return {**counts, "total": len(rows), "ready": not blocking, "blocking": [r["title"] for r in blocking]}


# --- connection tests (only when asked) -------------------------------------------------------------

def _facebook_test() -> dict:
    import facebook_poster
    name = facebook_poster.get_page_name()
    return {"state": "done", "detail": f'Connected to the Page "{name}".' if name else "The token works."}


def _instagram_test() -> dict:
    import facebook_poster
    facebook_poster.get_instagram_account_id()
    return {"state": "done", "detail": "An Instagram professional account is linked, so photo posts also go there."}


def _claude_test() -> dict:
    import llm_utils
    client = llm_utils.make_client()
    client.models.retrieve(config.CAPTION_MODEL)          # free: checks the key and that the model is available
    return {"state": "done", "detail": f"The key is accepted and {config.CAPTION_MODEL} is available."}


def run_connection_tests(now: datetime | None = None) -> dict:
    """Ask Facebook and Claude one read-only question each and save what they said (scrubbed of secrets)."""
    tests = (("claude_connection", bool(config.ANTHROPIC_API_KEY), _claude_test),
             ("facebook_connection", bool(config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN), _facebook_test),
             ("instagram_connection", bool(config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN), _instagram_test))
    results = {}
    for key, configured, test in tests:
        if not configured:
            continue
        try:
            results[key] = test()
        except Exception as e:  # noqa: BLE001 - whatever went wrong is the answer
            results[key] = {"state": "attention", "detail": redact(e)[:300] or type(e).__name__}
    saved = {"at": (now or datetime.now().astimezone()).isoformat(), "results": results}
    store.atomic_write(config.SETUP_CHECK_PATH, json.dumps(saved, indent=2) + "\n")
    return saved


def tested_connections() -> dict:
    """What the last "Test connections" found out: the Facebook Page's name (None if it didn't say), and whether
    Instagram is linked (None if never tested)."""
    saved = last_connection_test()
    results = saved["results"] if saved else {}
    found = re.search(r'Connected to the Page "(.+)"\.', (results.get("facebook_connection") or {}).get("detail", ""))
    instagram = results.get("instagram_connection")
    return {"page_name": found.group(1) if found else None,
            "instagram": None if instagram is None else instagram["state"] == "done"}


def last_connection_test() -> dict | None:
    """{"at", "ago", "results"} from the last test, or None. A damaged file reads as "never tested"."""
    try:
        data = json.loads(config.SETUP_CHECK_PATH.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(data["at"])
        results = {k: v for k, v in data["results"].items()
                   if k in CONNECTION_KEYS and isinstance(v, dict) and v.get("state") in ("done", "attention")
                   and isinstance(v.get("detail"), str)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    ago = _ago((datetime.now(at.tzinfo) - at).total_seconds())
    return {"at": data["at"], "ago": ago, "results": {k: {"state": v["state"], "detail": redact(v["detail"])}
                                                       for k, v in results.items()}}


# --- the command line -------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if any(a not in ("--connect",) for a in args):
        print("Usage: setup_check.py [--connect]", file=sys.stderr)
        return 2
    if "--connect" in args:
        run_connection_tests()
    rows = run_all()
    marks = {"done": "[ok]  ", "todo": "[TODO]", "attention": "[CHECK]", "optional": "[opt] ", "unknown": "[ ?  ]"}
    for group in grouped(rows):
        print(f"\n{group['label']}")
        for r in group["rows"]:
            print(f"  {marks[r['state']]:8}{r['title']}")
            for text in (r["detail"], r["fix"], f"$ {r['command']}" if r["command"] else ""):
                if text:
                    print(f"          {text}")
    result = summary(rows)
    print("\n" + ("Ready to post." if result["ready"] else "Not ready yet: " + "; ".join(result["blocking"]) + "."))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
