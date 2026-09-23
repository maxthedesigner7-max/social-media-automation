"""The read-only pages: Overview, Queue, History, Performance and the history download."""
from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from flask import Response, render_template, request

import analytics
import config
import fb_inbox
import forecast
import leads
import overview
import overview_demo
import plan
import poster_generator
import schedule
import setup_check
import store

from web.core import app, current_design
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
    """The dashboard home: the key numbers over the last `period` days, what needs attention, the lead pipeline,
    what goes out next, and whether everything is connected. `?demo=1` fills it with invented data (built in memory,
    never saved) so the charts and trends can be judged before there is much real history."""
    period = request.args.get("period", overview.DEFAULT_PERIOD)
    period = period if period in dict(overview.PERIODS) else overview.DEFAULT_PERIOD
    demo = request.args.get("demo") == "1"
    now = schedule.now()
    queue = store.load_queue()
    setup_rows = setup_check.run_all()
    renders = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}

    def poster_exists(name: str) -> bool:
        return bool(name) and (config.OUTPUT_DIR / name).is_file()
    if demo:
        inputs = overview_demo.sample_inputs(now, int(period), queue, renders, poster_exists, setup_rows)
    else:
        try:
            lead_list = leads.load()
        except store.QueueError:
            lead_list = []  # a damaged leads or inbox file must not take the page down
        try:
            inbox = fb_inbox.load()
        except store.QueueError:
            inbox = []
        inputs = overview.Inputs(now=now, days=int(period), queue=queue, log_rows=store.read_log(), leads=lead_list,
                                 inbox=inbox, setup=setup_rows, renders=renders, poster_exists=poster_exists)
    d = overview.build(inputs)
    if current_design() == "planner":
        slots = forecast.slots_from_cron(setup_check.cron_lines())
        week = plan.build(queue, now, slots, renders, setup_rows, tz=datetime.now().astimezone().tzinfo)
        return render_template("plan.html", p=week, d=d, demo=demo, type_labels=TYPE_LABELS, last_run=load_last_run(),
                               status=compute_status())
    return render_template("overview.html", d=d, period=period, periods=overview.PERIODS,
                           demo=demo, last_run=load_last_run(), status=compute_status(), type_labels=TYPE_LABELS)


@app.route("/queue")
def queue_page():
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
    for row in shown:
        name = Path(row.get("poster_path") or "").name
        row["_poster"] = name if name and (config.OUTPUT_DIR / name).is_file() else None
        row["_removed"] = bool(row.get("deleted_at"))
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
