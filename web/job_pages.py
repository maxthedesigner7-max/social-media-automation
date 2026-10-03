"""Background jobs on the dashboard (jobs.py does the running): starting one from a button, the progress note every
page shows while one runs, the Activity page (recent jobs), one job's page with its full log, and the small JSON
answer the pages' own script polls for progress."""
from __future__ import annotations

import re
from datetime import datetime

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

import jobs
import schedule
from web.common import _after
from web.core import app

JOB_ID = re.compile(r"^[0-9a-f]{16}$")
TRACKED = "jobs"      # session key: jobs this browser started whose result it hasn't shown yet
MAX_TRACKED = 8

# Lanes (see jobs.py): one job at a time in each lane, lanes side by side.
PUBLISH = "publish"   # posts, or decides what posts next: live run, Post now, undo, dry run
POSTERS = "posters"   # writes copy and draws posters (Claude)
SYNC = "sync"         # the property system, and Facebook's numbers
CHECKS = "checks"     # connection tests

STATUS = {            # status: (label, badge class, icon)
    "queued": ("Waiting", "badge-draft", "clock"),
    "running": ("Running", "badge-posting", "loader"),
    "done": ("Done", "badge-posted", "check"),
    "failed": ("Failed", "badge-failed", "alert"),
    "cancelled": ("Cancelled", "badge-draft", "x"),
    "interrupted": ("Interrupted", "badge-failed", "alert"),
}
NOTICE_ICON = {"error": "alert", "info": "info", "success": "check-circle"}


# --- starting a job from a button ----------------------------------------------------------------------

def start_job(kind: str, work: jobs.Work, *, label: str, lane: str, key: str | None = None, back: str = "index",
              **values):
    """Run `work` as a background job and go straight back to the page the button was on (its `next`, else `back`).
    This browser remembers the job, so every page shows its progress and then, once, its result."""
    record, new = jobs.submit(kind, work, label=label, lane=lane, key=key)
    _track(record["id"])
    if not new:
        state = "running" if record["status"] == "running" else "waiting its turn"
        flash(f"{record['label']} is already {state}, so it wasn't started a second time. Its progress is below.",
              "info")
    return _after(back, **values)


def _track(job_id: str) -> None:
    tracked = [j for j in session.get(TRACKED) or [] if j != job_id]
    session[TRACKED] = (tracked + [job_id])[-MAX_TRACKED:]


def _untrack(job_id: str) -> None:
    tracked = session.get(TRACKED) or []
    if job_id in tracked:
        session[TRACKED] = [j for j in tracked if j != job_id]


# --- how a job is shown ----------------------------------------------------------------------------------

def _when(stamp: str) -> str:
    """A stored UTC time as this computer's clock shows it: "14:02:31" today, "Thu 1 Oct, 14:02" before."""
    try:
        moment = datetime.fromisoformat(stamp).astimezone(schedule.local_tz())
    except (TypeError, ValueError):
        return ""
    today = datetime.now(schedule.local_tz()).date()
    return f"{moment:%H:%M:%S}" if moment.date() == today else f"{moment:%a} {moment.day} {moment:%b}, {moment:%H:%M}"


def _took(record: dict) -> str:
    secs = jobs.seconds(record)
    if secs is None:
        return ""
    if secs < 1:
        return "under a second"
    if secs < 60:
        return f"{int(secs)} s"
    return f"{int(secs // 60)} min {int(secs % 60)} s"


def describe(record: dict) -> dict:
    """A job's record with what the pages show: labels, times, its newest line."""
    label, badge, glyph = STATUS.get(record["status"], (record["status"].title(), "badge", "info"))
    message = record.get("message") or ""
    return {**record, "status_label": label, "badge": badge, "glyph": glyph, "active": record["status"] in jobs.ACTIVE,
            "queued": record["status"] == "queued", "last": jobs.last_line(record),
            "summary": record.get("summary") or (message.splitlines()[0] if message else ""),
            "total": record.get("dropped", 0) + len(record.get("lines") or []),
            "created": _when(record.get("created_at", "")), "took": _took(record),
            "notice_icon": NOTICE_ICON.get(record.get("level") or "", "info"),
            "state_text": "is waiting its turn" if record["status"] == "queued" else "is running"}


@app.context_processor
def job_tray():
    """The jobs this browser started: those still going (a progress note on every page), and those that finished
    since its last page, whose result is shown once, like any other message."""
    tracked = session.get(TRACKED) or []
    running, finished, keep = [], [], []
    for job_id in tracked:
        record = jobs.get(job_id) if isinstance(job_id, str) else None
        if record is None:
            continue                                   # forgotten (an old one, after a restart): nothing to show
        if record["status"] in jobs.ACTIVE:
            running.append(describe(record))
            keep.append(job_id)
        else:
            finished.append(describe(record))
    if keep != tracked:
        session[TRACKED] = keep
    return {"jobs_running": running, "jobs_finished": finished}


# --- pages -----------------------------------------------------------------------------------------------

def _record_or_404(job_id: str) -> dict:
    record = jobs.get(job_id) if JOB_ID.match(job_id) else None
    if record is None:
        abort(404, f"There's no record of that job. Activity keeps the last {jobs.HISTORY}.")
    return record


@app.route("/jobs")
def jobs_page():
    """Activity: what the dashboard has run in the background, newest first."""
    return render_template("jobs.html", items=[describe(r) for r in jobs.recent()], keep=jobs.HISTORY)


@app.route("/jobs/<job_id>")
def job_page(job_id):
    """One job: what it is doing or did, and every line it reported."""
    record = _record_or_404(job_id)
    if record["status"] not in jobs.ACTIVE:
        _untrack(job_id)                       # its result is on this page; it needn't come back as a message
    return render_template("job.html", job=describe(record), page_job_id=job_id)


@app.route("/jobs/<job_id>/status")
def job_status(job_id):
    """For the pages' script: the job's state, and the progress lines after the first `since` of them. `seen=1`
    (sent once the page has shown the result itself) means it needn't come back as a message."""
    record = jobs.get(job_id) if JOB_ID.match(job_id) else None
    if record is None:
        response = jsonify(error="unknown job")
        response.status_code = 404
    else:
        view = describe(record)
        since = max(0, request.args.get("since", default=0, type=int) - record.get("dropped", 0))
        if not view["active"] and request.args.get("seen") == "1":
            _untrack(job_id)
        response = jsonify(id=job_id, label=view["label"], status=view["status"], status_label=view["status_label"],
                           active=view["active"], message=view["message"], level=view["level"],
                           redirect=view["redirect"], lines=record["lines"][since:], total=view["total"],
                           last=view["last"], state_text=view["state_text"], took=view["took"],
                           url=url_for("job_page", job_id=job_id))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/jobs/<job_id>/cancel", methods=["POST"])
def job_cancel(job_id):
    record = _record_or_404(job_id)
    if jobs.cancel(job_id):
        _untrack(job_id)
        flash(f"{record['label']} was cancelled before it started.", "success")
    else:
        flash(f"{record['label']} has already started, so it can't be cancelled: stopping half way could leave a "
              "post out without a record of it.", "error")
    if request.form.get("next") == "job":
        return redirect(url_for("job_page", job_id=job_id))
    return redirect(url_for("jobs_page"))
