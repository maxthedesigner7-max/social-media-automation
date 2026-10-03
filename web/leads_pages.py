"""Leads, the marketing CRM: the list and board, a lead's page and actions, import and export."""
from __future__ import annotations

import csv
import io
from datetime import timedelta

from flask import Response, flash, redirect, render_template, request, url_for

import leads
import replies
import store

from web.core import app
from web.common import STATUS_LABELS, _after, _ago, _csv_safe, _int_arg, _span_text


# --- Leads (the marketing CRM) -------------------------------------------------------------------
# People who enquire, where they came from, and where they are in the pipeline. Nothing here contacts anyone.

LEADS_PAGE_SIZE = 25
BOARD_COLUMN_LIMIT = 25
LEAD_FIELDS = ("name", "phone", "email", "language", "source", "interest", "post_id", "details", "follow_up")
IMPORT_COLUMNS = ("name", "phone", "email", "source", "interest", "language", "details", "post", "stage", "follow_up",
                  "consent")
MAX_IMPORT_BYTES = 1024 * 1024
FOLLOW_UP_DAYS = (1, 3, 7)


def _lead_form() -> dict:
    values = {k: request.form.get(k, "")[:2000] for k in LEAD_FIELDS}
    values["consent"] = "on" if request.form.get("consent") else ""
    return values


def _post_choices() -> list[dict]:
    """Posts a lead can be credited to: posted ones first (they are what people saw), then the rest."""
    try:
        queue = store.load_queue()
    except store.QueueError:
        return []
    order = {"posted": 0, "pending": 1, "draft": 2}
    rows = sorted((i for i in queue if i.get("id")), key=lambda i: order.get(i.get("status") or "", 3))
    return [{"id": i["id"], "title": str(i.get("title") or i.get("topic") or i["id"])[:80],
             "status": STATUS_LABELS.get(i.get("status") or "", "")} for i in rows][:300]


def _lead_view(lead: dict, titles: dict, on) -> dict:
    """A lead plus the display-only fields (underscore-prefixed) the templates use."""
    state, text = leads.follow_up_state(lead, on)
    stage = leads.stage_of(lead)
    following = leads.next_stage(lead)
    last = leads.last_contact(lead)
    post_id = lead.get("post_id") or ""
    return {
        **lead, "stage": stage, "_stage_label": leads.STAGES[stage],
        "_source_label": leads.SOURCES.get(lead.get("source") or "", "Other"),
        "_interest_label": leads.INTERESTS.get(lead.get("interest") or "", ""),
        "_language_label": leads.LANGUAGES.get(lead.get("language") or "", ""),
        "_post_title": titles.get(post_id, f"{post_id} (removed)") if post_id else "",
        "_follow_state": state, "_follow_text": text,
        "_next_label": leads.STAGES[following] if following else None,
        "_last_contact": _ago(last) if last else "", "_added": _ago(lead.get("created_at")),
        "_wa": leads.whatsapp_url(lead),
        "_age_label": "Time to close" if stage in ("won", "lost") else "In the pipeline",
        "_age_text": _span_text(leads.pipeline_hours(lead)),
        "_contact_text": (_span_text(leads.hours_to_first_contact(lead)) if leads.first_contact_at(lead)
                          else ("Waiting for a first reply" if stage in leads.OPEN_STAGES else "–")),
    }


@app.route("/leads")
def leads_page():
    on = leads.today()
    every = leads.load()
    titles = {p["id"]: p["title"] for p in _post_choices()}
    q = request.args.get("q", "").strip()[:100]
    stage = request.args.get("stage", "")
    stage = stage if stage in leads.STAGES else ""
    source = request.args.get("source", "")
    source = source if source in leads.SOURCES else ""
    post = request.args.get("post", "")
    post = post if store.ID_PATTERN.match(post) else ""
    kind = request.args.get("filter", "")
    kind = kind if kind in ("attention", "due", "won", "lost") else ""
    if kind in ("won", "lost"):
        stage = kind
    filtered = bool(q or stage or source or post or kind)
    view = "list" if filtered or request.args.get("view") == "list" else "board"
    stats = leads.summary(every, on)
    closed = stats["won"] + stats["lost"]
    speed, closing = leads.response_speed(every), leads.closing_speed(every)

    context = {"stats": stats, "view": view, "q": q, "stage": stage, "source": source, "post": post, "kind": kind,
               "filtered": filtered, "post_title": titles.get(post, post), "total_leads": len(every),
               "win_rate": round(100 * stats["won"] / closed) if closed else None,
               "speed_text": _span_text(speed["median_hours"]), "speed_contacted": speed["contacted"],
               "speed_waiting": speed["waiting"], "closing_text": _span_text(closing["median_hours"]),
               "closing_won": closing["won"], "closing_lost": closing["lost"]}
    if view == "board":
        context["columns"] = [
            # "cards", not "items": a key named like a dict method (items, copy...) reads as the method in Jinja.
            {"key": key, "label": leads.STAGES[key], "total": len(items),
             "cards": [_lead_view(lead, titles, on) for lead in items[:BOARD_COLUMN_LIMIT]]}
            for key in leads.OPEN_STAGES
            for items in [leads.sort_leads([lead for lead in every if leads.stage_of(lead) == key], on)]
        ]
    else:
        shown = leads.sort_leads(leads.filter_leads(every, q=q, stage=stage, source=source, post=post,
                                                    attention=kind == "attention", on=on), on)
        if kind == "due":
            shown = [lead for lead in shown if leads.is_due(lead, on)]
        pages = max(1, -(-len(shown) // LEADS_PAGE_SIZE))
        page = min(_int_arg("page"), pages)
        context.update(rows=[_lead_view(lead, titles, on)
                             for lead in shown[(page - 1) * LEADS_PAGE_SIZE: page * LEADS_PAGE_SIZE]],
                       total_shown=len(shown), page=page, pages=pages)
    sources = leads.by_source(every)
    biggest = max((r["total"] for r in sources), default=1)
    context["sources"] = [{**r, "pct": max(4, round(100 * r["total"] / biggest))} for r in sources]
    context["top_posts"] = [{**r, "title": titles.get(r["post_id"], f'{r["post_id"]} (removed)')}
                            for r in leads.by_post(every)[:8]]
    return render_template("leads.html", **context)


def _render_lead_form(template: str, error: str | None, values: dict, code: int, duplicate: str | None = None, **extra):
    return render_template(template, error=error, values=values, duplicate=duplicate, posts=_post_choices(),
                           **extra), code


@app.route("/leads/new", methods=["GET", "POST"])
def lead_new():
    if request.method == "POST":
        values = _lead_form()
        try:
            lead = leads.add_lead(values)
        except leads.DuplicateLead as e:
            return _render_lead_form("lead_new.html", str(e), values, 400, duplicate=e.lead_id)
        except ValueError as e:
            return _render_lead_form("lead_new.html", str(e), values, 400)
        flash(f'Added {lead["name"]}. Log the first contact when you have made it.', "success")
        return redirect(url_for("lead_detail", lead_id=lead["id"]))
    post = request.args.get("post", "")
    post = post if store.ID_PATTERN.match(post) and any(p["id"] == post for p in _post_choices()) else ""
    return _render_lead_form("lead_new.html", None, {"source": "facebook_post" if post else "other", "post_id": post,
                                                     "interest": "rent"}, 200)


def _lead_page(lead_id: str, error: str | None = None, values: dict | None = None, code: int = 200,
               duplicate: str | None = None):
    try:
        lead = leads.get(lead_id)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    posts = _post_choices()
    view = _lead_view(lead, {p["id"]: p["title"] for p in posts}, leads.today())
    labels = {"created": "Added", "stage": "Stage", "follow_up": "Follow-up", "edit": "Edited", **leads.NOTE_KINDS}
    history = [{**event, "_ago": _ago(event.get("at")), "_label": labels.get(event.get("kind"), "Note")}
               for event in reversed(lead.get("history") or [])]
    if values is None:
        values = {k: lead.get(k, "") for k in LEAD_FIELDS}
        values["consent"] = "on" if lead.get("consent") else ""
    orphan = lead.get("post_id") and not any(p["id"] == lead["post_id"] for p in posts)
    post = store.find_item(store.load_queue(), lead["post_id"]) if lead.get("post_id") else None
    reply_options = replies.options(lead.get("name"), post if post and post.get("type") == "listing" else None)
    return render_template("lead.html", lead=view, history=history, posts=posts, values=values, error=error,
                           reply_options=reply_options, reply_language="ar" if lead.get("language") == "ar" else "en",
                           duplicate=duplicate, orphan_post=lead.get("post_id") if orphan else "",
                           follow_days=FOLLOW_UP_DAYS, preview=request.args.get("preview") == "1"), code


@app.route("/leads/<lead_id>")
def lead_detail(lead_id):
    return _lead_page(lead_id)


@app.route("/leads/<lead_id>/edit", methods=["POST"])
def lead_edit(lead_id):
    values = _lead_form()
    try:
        leads.update_lead(lead_id, values)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    except leads.DuplicateLead as e:
        return _lead_page(lead_id, str(e), values, 400, duplicate=e.lead_id)
    except ValueError as e:
        return _lead_page(lead_id, str(e), values, 400)
    flash("Saved.", "success")
    return redirect(url_for("lead_detail", lead_id=lead_id))


def _lead_action(lead_id: str, action, done):
    """Run one change to a lead and go back to where the button was: flash the error, or `done(lead)`."""
    try:
        lead = action()
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
        return redirect(url_for("leads_page"))
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(done(lead), "success")
    return _after("lead_detail", lead_id=lead_id)


@app.route("/leads/<lead_id>/stage", methods=["POST"])
def lead_stage(lead_id):
    stage, reason = request.form.get("stage", ""), request.form.get("reason", "")
    return _lead_action(lead_id, lambda: leads.set_stage(lead_id, stage, reason),
                        lambda lead: f'{lead["name"]} is now {leads.STAGES[lead["stage"]].lower()}.')


@app.route("/leads/<lead_id>/advance", methods=["POST"])
def lead_advance(lead_id):
    return _lead_action(lead_id, lambda: leads.advance(lead_id),
                        lambda lead: f'{lead["name"]} moved to {leads.STAGES[lead["stage"]].lower()}.')


@app.route("/leads/<lead_id>/note", methods=["POST"])
def lead_note(lead_id):
    follow_up = request.form.get("follow_up", "").strip()
    extra = {"follow_up": follow_up} if follow_up else {}
    return _lead_action(lead_id, lambda: leads.add_note(lead_id, request.form.get("kind", "note"),
                                                        request.form.get("text", ""), **extra),
                        lambda lead: "Logged.")


@app.route("/leads/<lead_id>/follow-up", methods=["POST"])
def lead_follow_up(lead_id):
    def chosen():
        """What the buttons asked for: clear, a shortcut (tomorrow, 3 days, a week) or a typed date. Never a guess."""
        days, typed = request.form.get("days", ""), request.form.get("date", "").strip()
        if request.form.get("clear"):
            return ""
        if days:
            if not (days.isdigit() and int(days) in FOLLOW_UP_DAYS):
                raise ValueError("Pick one of the follow-up shortcuts, or choose a date.")
            return leads.today() + timedelta(days=int(days))
        if not typed:
            raise ValueError("Pick a date, or use one of the shortcuts.")
        return typed

    def apply():
        return leads.set_follow_up(lead_id, chosen())

    def message(lead):
        return f'Follow-up set for {lead["follow_up"]}.' if lead["follow_up"] else "Follow-up cleared."

    return _lead_action(lead_id, apply, message)


@app.route("/leads/<lead_id>/delete", methods=["POST"])
def lead_delete(lead_id):
    try:
        name = leads.delete_lead(lead_id)
    except leads.NoSuchLead:
        flash("That lead is no longer in the list.", "error")
    else:
        flash(f"Deleted {name}. Everything recorded about them is gone.", "success")
    return redirect(url_for("leads_page"))


def _read_csv_rows(raw: bytes) -> list[dict]:
    """The rows of an uploaded CSV as dicts keyed by lower-cased header. Raises ValueError with a plain message."""
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("That file is too large. Import up to 1 MB (about 500 leads) at a time.")
    try:
        # Meta's lead downloads are often UTF-16 with a byte-order mark; everything else is expected as UTF-8.
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Save the file as CSV (UTF-8) and try again.") from None
    first = text.split("\n", 1)[0]
    # Commas, or the semicolons some spreadsheets use, or the tabs of Meta's lead downloads: whichever the header has.
    delimiter = max((",", ";", "\t"), key=first.count)
    try:
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        headers = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
        if not {"name", "full_name", "first_name"} & set(headers):
            raise ValueError("The first row must be a header row with a 'name' column. "
                             "Download the template to see the layout.")
        rows = []
        for row in reader:
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
            if any(row.values()):
                rows.append(row)
            if len(rows) > leads.MAX_IMPORT_ROWS:
                break
        return rows
    except csv.Error as e:
        raise ValueError(f"That doesn't read as a CSV file ({e}).") from None


@app.route("/leads/import", methods=["GET", "POST"])
def leads_import():
    if request.method == "GET":
        return render_template("leads_import.html", columns=IMPORT_COLUMNS, max_rows=leads.MAX_IMPORT_ROWS)
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        flash("Choose a CSV file to import.", "error")
        return redirect(url_for("leads_import"))
    try:
        result = leads.import_rows(_read_csv_rows(upload.stream.read(MAX_IMPORT_BYTES + 1)))
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("leads_import"))
    lines = [f'Imported {result["added"]} lead{"" if result["added"] == 1 else "s"}'
             + (f', skipped {len(result["skipped"])}.' if result["skipped"] else ".")]
    lines += [f"Line {number}: {why}" for number, why in result["skipped"][:10]]
    if len(result["skipped"]) > 10:
        lines.append(f'...and {len(result["skipped"]) - 10} more skipped.')
    flash("\n".join(lines), "success" if result["added"] else "error")
    return redirect(url_for("leads_page") if result["added"] else url_for("leads_import"))


@app.route("/leads/template.csv")
def leads_template():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(IMPORT_COLUMNS)
    writer.writerow(["Ahmed Al Rashid", "055 123 4567", "ahmed@example.com", "portal", "rent", "en",
                     "2BR near the Corniche", "", "new", "", "yes"])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="leads-template.csv"'})


@app.route("/leads.csv")
def leads_export():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["name", "phone", "email", "language", "source", "interest", "stage", "lost_reason", "follow_up",
                     "consent", "post_id", "details", "added"])
    for lead in leads.sort_leads(leads.load()):
        # The phone is validated as +digits (no formula possible); everything else a person typed is defused.
        writer.writerow([_csv_safe(lead.get("name")), lead.get("phone", ""), _csv_safe(lead.get("email")),
                         lead.get("language", ""), lead.get("source", ""), lead.get("interest", ""),
                         leads.stage_of(lead), lead.get("lost_reason", ""), lead.get("follow_up", ""),
                         "yes" if lead.get("consent") else "no", lead.get("post_id", ""),
                         _csv_safe(lead.get("details")), lead.get("created_at", "")])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="leads.csv"'})
