"""The read-only pages: Home ("Your week"), Queue, History, Performance and the history download."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from flask import Response, redirect, render_template, request, url_for

import analytics
import config
import content_generator
import fb_inbox
import forecast
import leads
import overview
import plan
import poster_generator
import schedule
import search
import setup_check
import store
import whatsapp

from web.core import app
from web.common import (
    HISTORY_PAGE_SIZE,
    TYPE_LABELS,
    _ago,
    _csv_safe,
    _int_arg,
    _render_queue,
    compute_status,
    load_last_run,
)


@app.route("/")
def index():
    """Home: whether posting is on schedule, the week ahead with each poster at its time, what needs attention, the
    to-do list, the lead pipeline, the last 30 days in numbers, and the run controls."""
    now = schedule.now()
    queue = store.load_queue()
    setup_rows = setup_check.run_all()
    renders = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}
    try:
        lead_list = leads.load()
    except store.QueueError:
        lead_list = []  # a damaged leads or inbox file must not take the page down
    try:
        inbox = fb_inbox.load()
    except store.QueueError:
        inbox = []
    d = overview.build(overview.Inputs(now=now, days=overview.PERIOD_DAYS, queue=queue, log_rows=store.read_log(),
                                       leads=lead_list, inbox=inbox, setup=setup_rows))
    slots = forecast.slots_from_cron(setup_check.cron_lines())
    week = plan.build(queue, now, slots, renders, setup_rows, tz=datetime.now().astimezone().tzinfo)
    return render_template("plan.html", p=week, d=d, type_labels=TYPE_LABELS, last_run=load_last_run(),
                           status=compute_status(), today_iso=now.date().isoformat())


@app.route("/search")
def search_page():
    """One search over posts, leads, the Facebook inbox, WhatsApp groups and the dashboard's own pages."""
    q = request.args.get("q", "").strip()[:100]
    found = None
    if q:
        def quietly(load, fallback):
            try:
                return load()
            except (store.QueueError, OSError, ValueError):
                return fallback       # a damaged file must not take the search down; the rest is still searched
        found = search.run(q, queue=quietly(store.load_queue, []), leads=quietly(leads.load, []),
                           inbox=quietly(fb_inbox.load, []), groups=quietly(lambda: whatsapp.load()["groups"], []),
                           labels={"types": TYPE_LABELS, "sources": leads.SOURCES, "stages": leads.STAGES,
                                   "kinds": fb_inbox.KINDS})
    return render_template("search.html", q=q, found=found, min_query=search.MIN_QUERY)


@app.route("/queue")
def queue_page():
    if request.args.get("view") == "calendar":      # the queue's old calendar view is the Calendar tab now
        return redirect(url_for("schedule_page"))
    return _render_queue(open_add=bool(request.args.get("new")))


@app.route("/history")
def history_page():
    rows = [r for r in reversed(store.read_log())]
    live = [r for r in rows if not r.get("deleted_at")]

    def total(field: str) -> int:
        return sum(int(r[field]) for r in live if str(r.get(field, "")).isdigit())

    pages = max(1, -(-len(rows) // HISTORY_PAGE_SIZE))
    page = min(_int_arg("page"), pages)
    shown = rows[(page - 1) * HISTORY_PAGE_SIZE: page * HISTORY_PAGE_SIZE]
    items = {i.get("id"): i for i in store.load_queue()}
    for row in shown:
        name = Path(row.get("poster_path") or "").name
        row["_poster"] = name if name and (config.OUTPUT_DIR / name).is_file() else None
        row["_removed"] = bool(row.get("deleted_at"))
        # What the poster says (from the post's saved copy, in the language the log says it was drawn in); without
        # it the caption beside the picture is the description, so the picture gets none.
        item = items.get(row.get("id"))
        copy = content_generator.usable_override(item) if item else None
        language = row.get("poster_language") if row.get("poster_language") in ("en", "ar") else None
        row["_alt"] = poster_generator.describe(item, copy, language) if copy else {"text": "", "lang": "en"}
    return render_template(
        "history.html", rows=shown, page=page, pages=pages, count=len(rows),
        totals={"posts": len(live), "likes": total("likes"), "comments": total("comments"), "shares": total("shares")},
    )


@app.route("/analytics")
def analytics_page():
    period = request.args.get("period", analytics.DEFAULT_PERIOD)
    period = period if period in dict(analytics.PERIODS) else analytics.DEFAULT_PERIOD
    days = None if period == "all" else int(period)
    now = schedule.now()
    try:
        lead_list = leads.load()
    except store.QueueError:
        lead_list = []  # a damaged leads file must not take the performance page down
    log_rows, queue_rows = store.read_log(), store.load_queue()
    result = analytics.report(log_rows, queue_rows, lead_list, days=days, now=now)
    for entry in (*result["top"], *result["weakest"]):
        name = entry["poster"]
        entry["_poster"] = name if name and (config.OUTPUT_DIR / name).is_file() else None
    deltas = analytics.kpi_deltas(log_rows, queue_rows, lead_list, days, now) if result["posts"] else None
    kpis = None
    if deltas:
        kpis = {key: overview.delta(cur, prev, days) for key, (cur, prev) in deltas.items()}
    return render_template("analytics.html", r=result, period=period, periods=analytics.PERIODS,
                           type_labels=TYPE_LABELS, fetched=_ago(analytics.last_refresh()) or None,
                           kpis=kpis, period_days=days, period_label=dict(analytics.PERIODS)[period],
                           style_mode=poster_generator.style_mode())


@app.route("/history.csv")
def history_export():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(config.POSTED_LOG_FIELDS)
    for row in store.read_log():
        writer.writerow([_csv_safe(row.get(field)) for field in config.POSTED_LOG_FIELDS])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="swiss-properties-posts.csv"'})
