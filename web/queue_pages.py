"""Changing the queue: add, edit, delete, reorder, approve, bulk actions, the Schedule page, making posters
and the poster editor."""
from __future__ import annotations

import uuid
from datetime import timedelta

from flask import abort, flash, redirect, render_template, request, send_from_directory, url_for

import approvals
import config
import content_generator
import facebook_poster
import forecast
import generate_posters
import jobs
import look_previews
import permits
import photo_library
import photos
import post_preview
import poster_generator
import run_cycle
import schedule
import setup_check
import store

from web.core import app
from web.job_pages import POSTERS, start_job
from web.common import (
    _SAFE_QUERY,
    COUNT_FIELDS,
    GENERATE_BATCH,
    PERMIT_FIELDS,
    TEXT_FIELDS,
    _after,
    _ago,
    _all_items,
    _collect_uploads,
    _fail,
    _first_value,
    _flash_photo_notes,
    _get_item,
    _parse_fields,
    _persist_uploads,
    _render_queue,
)


# --- queue editing -----------------------------------------------------------


@app.route("/queue/add", methods=["POST"])
def queue_add():
    item_type = request.form.get("type", "")
    labels = {"topic": "Topic", "title": "Title", "price": "Price", "location": "Location"}
    values = {k: (_first_value(request.form, k) or "")
              for k in [*TEXT_FIELDS, *COUNT_FIELDS, "highlights", *PERMIT_FIELDS, "scheduled_for"]}
    values["type"] = item_type or "tip"

    if item_type not in store.VALID_TYPES:
        return _render_queue(["Choose what kind of post this is."], values, 400)

    item = {
        "id": f"{item_type}-{uuid.uuid4().hex[:8]}",
        "type": item_type,
        "status": "draft" if item_type in ("listing", "promotion") else "pending",
    }
    changes, _clear, errors = _parse_fields(request.form)
    item.update(changes)
    # Only the fields that belong to this type count (the form carries every type's inputs).
    keep = {"tip": ("topic",), "awareness": ("topic",),
            "listing": ("title", "price", "location", "bedrooms", "bathrooms", "highlights", *PERMIT_FIELDS),
            "promotion": ("title", "details", *PERMIT_FIELDS), "video": ("title",)}[item_type]
    for key in list(item):
        belongs_to_a_type = key in TEXT_FIELDS or key in COUNT_FIELDS or key in PERMIT_FIELDS or key == "highlights"
        if belongs_to_a_type and key not in keep:
            del item[key]

    errors += [f"{labels[f]} is required." for f in store.missing_fields(item)]
    saves, upload_errors = _collect_uploads(request.files, item_type)
    errors += upload_errors
    if item_type == "video" and not any(kind == "video" for kind, *_ in saves) and not upload_errors:
        errors.append("Choose a video file.")
    if errors:
        return _render_queue(errors, values, 400)

    item.update(_persist_uploads(saves, item["id"]))
    with store.transaction() as queue:
        queue.append(item)
    label = item.get("title") or item.get("topic")
    message = f"Added \"{label}\" as {item['status']}."
    if item.get("scheduled_for"):
        message += f" Scheduled for {schedule.label(schedule.at(item))} (UAE time)."
    flash(message, "success")
    _flash_photo_notes(item.get("photos"))
    return redirect(url_for("queue_page", item=item["id"]))


@app.route("/queue/<item_id>/edit", methods=["POST"])
def queue_edit(item_id):
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")

    changes, clear, errors = _parse_fields(request.form, current=item)
    candidate = {**item, **changes}
    for key in clear:
        candidate.pop(key, None)
    labels = {"topic": "Topic", "title": "Title", "price": "Price", "location": "Location"}
    errors += [f"{labels[f]} can't be empty." for f in store.missing_fields(candidate)]

    new_status = request.form.get("status", "").strip()
    if new_status and new_status != item.get("status") and new_status not in store.USER_STATUSES:
        errors.append(f"'{new_status}' isn't a status you can set by hand.")
    saves, upload_errors = _collect_uploads(request.files, item["type"])
    errors += upload_errors
    if errors:
        return _fail(" ".join(errors), item_id)

    if "scheduled_for" in changes and (new_status or item.get("status")) not in schedule.STATUSES:
        del changes["scheduled_for"]  # only drafts and pending posts can wait for a time
    if new_status and new_status != item.get("status"):
        changes["status"] = new_status
        clear += ["attempts", "last_error", "claimed_at"]  # a manual status change is a fresh start
        if new_status == "pending":
            clear.append("ig_error")
    upload_fields = _persist_uploads(saves, item_id)
    if "photos" in upload_fields:
        clear.append("photo")  # superseded by the gallery list
    changes.update(upload_fields)

    try:
        store.update_item(item_id, changes, remove=clear)
    except store.QueueError as e:
        return _fail(str(e), item_id)
    flash(f"Saved {item_id}.", "success")
    _flash_photo_notes(upload_fields.get("photos"))
    saved = store.find_item(store.load_queue(), item_id) or {}
    if saved.get("status") == "pending" and (waiting := permits.problem(saved)):
        flash(f"{waiting} This ad won't be posted until it has a valid ad permit.", "info")
    if "scheduled_for" in changes and saved.get("status") == "pending":
        flash(f"Scheduled for {schedule.label(schedule.at(saved))} (UAE time). It won't go out before then.", "info")
    return redirect(url_for("queue_page", item=item_id))


@app.route("/queue/<item_id>/delete", methods=["POST"])
def queue_delete(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    with store.transaction() as queue:
        remaining = [i for i in queue if i.get("id") != item_id]
        found = len(remaining) != len(queue)
        queue[:] = remaining
    if found:
        flash(f"Deleted {item_id}.", "success")
    else:
        flash(f"{item_id} not found - nothing deleted.", "error")
    return redirect(url_for("queue_page"))


@app.route("/queue/<item_id>/duplicate", methods=["POST"])
def queue_duplicate(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    try:
        clone = store.duplicate_item(item_id)
    except store.QueueError as e:
        return _fail(str(e))
    flash(f"Made a draft copy: {clone['id']}. Check the details, then set it to pending.", "success")
    return redirect(url_for("queue_page", item=clone["id"]))


@app.route("/queue/<item_id>/move-to-front", methods=["POST"])
def queue_move_to_front(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    try:
        store.move_to_front(item_id)
    except store.QueueError as e:
        return _fail(str(e), item_id)
    flash(f"{item_id} will be the next post to go out.", "success")
    return _after("queue_page", item=item_id)


@app.route("/queue/<item_id>/approve", methods=["POST"])
def queue_approve(item_id):
    try:
        approvals.approve(item_id)
    except store.QueueError as e:
        return _fail(str(e))
    except approvals.ApprovalError as e:
        flash(f"Not approved: {e}", "error")
    else:
        flash(f"Approved {item_id}. It will go out in its turn with exactly this text and poster; "
              "change anything and it needs approving again.", "success")
    return _after("queue_page", item=item_id)


@app.route("/queue/<item_id>/revoke", methods=["POST"])
def queue_revoke(item_id):
    if approvals.revoke_many([item_id]):
        flash(f"Approval for {item_id} taken back.", "success")
    else:
        flash(f"{item_id} had no approval to take back.", "error")
    return _after("queue_page", item=item_id)


@app.route("/queue/bulk", methods=["POST"])
def queue_bulk():
    ids = [i for i in request.form.getlist("ids") if store.ID_PATTERN.match(i)]
    action = request.form.get("action", "")
    back = request.form.get("back", "")
    target = url_for("queue_page") + (f"?{back}" if back and _SAFE_QUERY.match(back) else "")
    if not ids:
        flash("Select at least one post first.", "error")
        return redirect(target)
    if action == "delete":
        done, skipped = store.bulk_delete(ids)
        verb = "Deleted"
    elif action in ("pending", "draft"):
        done, skipped = store.bulk_set_status(ids, action)
        verb = f"Set to {action}:"
    elif action == "approve":
        done, skipped = approvals.approve_many(ids)
        verb = "Approved"
    elif action == "revoke":
        done, skipped = approvals.revoke_many(ids), []
        verb = "Took back approval for"
    else:
        flash("Choose an action for the selected posts.", "error")
        return redirect(target)
    message = f"{verb} {len(done)} post(s)." if done else "Nothing changed."
    if skipped:
        message += "\nSkipped: " + "; ".join(f"{i} ({why})" for i, why in skipped)
    flash(message, "success" if done else "error")
    return redirect(target)


# --- schedule ------------------------------------------------------------------------------------

SCHEDULE_GAPS = ((1, "every day"), (2, "every 2 days"), (3, "every 3 days"), (7, "every week"))
SCHEDULE_HOUR = 18  # the suggested time of day for a new batch: early evening in the UAE


@app.route("/schedule")
def schedule_page():
    items, _ = _all_items()
    moment = schedule.now()
    first = (moment + timedelta(days=1)).replace(hour=SCHEDULE_HOUR, minute=0, second=0, microsecond=0)
    booked = [schedule.at(i) for i in schedule.upcoming(items)]
    follows = None   # the suggestion starts the day after the last scheduled post, so a new batch never double-books
    if booked:
        after_last = (max(booked) + timedelta(days=1)).replace(hour=SCHEDULE_HOUR, minute=0, second=0, microsecond=0)
        if after_last > first:
            first, follows = after_last, schedule.label(max(booked))
    # the four-week forecast, above the tools for giving a post its own time
    names = {item_id: path.name for item_id, path in poster_generator.latest_renders().items()}
    calendar = forecast.project(items, moment, forecast.slots_from_cron(setup_check.cron_lines()), names,
                                tz=schedule.local_tz())
    return render_template(
        "schedule.html", calendar=calendar, days=schedule.days(items), stale=schedule.stale(items),
        unscheduled=schedule.unscheduled(items), summary=schedule.summary(items), gaps=SCHEDULE_GAPS,
        start=first.strftime(schedule.INPUT_FORMAT), earliest=moment.strftime(schedule.INPUT_FORMAT),
        follows=follows, now_label=f"{moment:%A} {moment.day} {moment:%B}, {moment:%H:%M}",
        today_iso=moment.date().isoformat(),
    )


@app.route("/schedule/spread", methods=["POST"])
def schedule_spread():
    ids = [i for i in request.form.getlist("ids") if store.ID_PATTERN.match(i)]
    if not ids:
        flash("Tick at least one post first.", "error")
        return redirect(url_for("schedule_page"))
    try:
        typed = request.form.get("start", "")
        if not typed.strip():
            raise schedule.ScheduleError("Choose when the first post should go out.")
        start = schedule.parse(schedule.clean(typed))
        try:
            every = int(request.form.get("every", ""))
        except ValueError:
            every = 0  # spread() turns this into a clear message
        done, skipped = schedule.spread(ids, start, every)
    except schedule.ScheduleError as e:
        flash(str(e), "error")
        return redirect(url_for("schedule_page"))
    if done:
        last = start + timedelta(days=every * (len(done) - 1))
        message = f"Scheduled {len(done)} post{'' if len(done) == 1 else 's'}: the first {schedule.label(start)}"
        message += f", the last {schedule.label(last)}." if len(done) > 1 else "."
    else:
        message = "Nothing scheduled."
    if skipped:
        message += "\nSkipped: " + "; ".join(f"{i} ({why})" for i, why in skipped)
    flash(message, "success" if done else "error")
    return redirect(url_for("schedule_page"))


@app.route("/schedule/clear", methods=["POST"])
def schedule_clear_all():
    cleared = schedule.clear_many([i["id"] for i in store.load_queue() if "scheduled_for" in i and i.get("id")])
    if cleared:
        flash(f"Removed the schedule from {len(cleared)} post{'' if len(cleared) == 1 else 's'}. They go out in their "
              "normal turn again.", "success")
    else:
        flash("No post had a schedule.", "error")
    return redirect(url_for("schedule_page"))


@app.route("/queue/<item_id>/move", methods=["POST"])
def queue_move(item_id):
    """Give a post its own time: a day and a time from the Move dialog, or the day it was dragged onto (keeping its
    time of day). Back to where it was asked from (the Calendar or Home)."""
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    day, time = request.form.get("date", "").strip(), request.form.get("time", "").strip()
    try:
        if not day or not time:
            raise schedule.ScheduleError("Choose a day and a time.")
        saved = schedule.set_time(item_id, f"{day}T{time}")
    except schedule.ScheduleError as e:
        dragged = request.form.get("via") == "drag"
        flash(str(e) + (" Use Move on the post to choose another time." if dragged else ""), "error")
        return _after("schedule_page")
    title = saved.get("title") or saved.get("topic") or item_id
    flash(f"Moved \u201c{title}\u201d to {schedule.label(schedule.at(saved))} (UAE time). It has its own time now; "
          "the other posts keep their turn.", "success")
    if saved.get("status") == "draft":
        flash("It is still a draft, so it won't go out until you set it to pending.", "info")
    return _after("schedule_page")


@app.route("/queue/<item_id>/unschedule", methods=["POST"])
def queue_unschedule(item_id):
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    if schedule.clear_many([item_id]):
        flash(f"Schedule removed from {item_id}. It goes out in its normal turn.", "success")
    else:
        flash(f"{item_id} had no schedule to remove.", "error")
    return _after("queue_page", item=item_id)


def _make_posters(log: jobs.Log) -> jobs.Outcome:
    """Runs as a background job: no request (flash, session, url_for) here."""
    try:
        summary = generate_posters.run(limit=GENERATE_BATCH, log=log)
    except Exception as e:
        return jobs.Outcome(f"Couldn't make posters: {e}", "error")
    made, failed = len(summary["done"]), summary["failed"]
    if not made and not failed and not summary["skipped"]:
        return jobs.Outcome("Every pending post already has a poster.")
    message = f"Made {made} poster{'' if made == 1 else 's'}."
    if failed:
        message += "\nFailed: " + "; ".join(f"{i} ({why})" for i, why in failed)
    if summary["remaining"]:
        message += f"\n{summary['remaining']} more still need one - press the button again."
    return jobs.Outcome(message, "error" if failed else "success")


@app.route("/queue/generate-posters", methods=["POST"])
def queue_generate_posters():
    """Write the copy and draw the poster for pending posts that don't have one, so they can be reviewed
    before they go out (a background job: the page shows its progress). Saves the copy on each post (see
    generate_posters.py). Posts nothing."""
    return start_job("make_posters", _make_posters, label="Make posters", lane=POSTERS, back="queue_page")


@app.route("/queue/<item_id>/preview", methods=["GET"])
def queue_preview_page(item_id):
    """The post as it will look on Facebook and on Instagram: its poster (or photos, or video) with exactly the text
    posting sends. Read-only. Without saved text or a poster it offers to make them (a POST to the same address)."""
    if not store.ID_PATTERN.match(item_id):
        abort(404, "Unknown item.")
    items, _ = _all_items()
    item = next((i for i in items if i.get("id") == item_id), None)
    if item is None:
        abort(404, "Unknown item.")
    copy = content_generator.usable_override(item)
    caption = run_cycle.final_caption(item, copy) if copy else ""
    ig_caption = facebook_poster.ig_caption(caption)
    gallery = [p.name for p in run_cycle.gallery_extras(item)] if item.get("type") == "listing" else []
    tested = setup_check.tested_connections()

    # When it should go out: its own time, or where the queue forecast puts it.
    when = None
    if item.get("status") in ("pending", "draft"):
        now = schedule.now()
        names = {i["id"]: i["_poster"] for i in items if i.get("_poster")}
        projection = forecast.project(items, now, forecast.slots_from_cron(setup_check.cron_lines()), names,
                                      tz=schedule.local_tz())
        chip = next((c for week in projection["weeks"] for day in week for c in day["posts"] if c["id"] == item_id),
                    None)
        when = schedule.label(chip["at"]) if chip else None
    permit = item.get("_permit")
    return render_template(
        "post_preview.html", item=item, copy=copy, caption=caption, when=when,
        posted=_ago(item.get("posted_at")) if item.get("status") == "posted" else None,
        page_name=tested["page_name"] or config.BRAND_NAME.replace(" LLC", ""),
        fb=post_preview.lines_for(caption, post_preview.FB_FOLD) if caption else None,
        ig=post_preview.lines_for(ig_caption, post_preview.IG_FOLD) if caption else None,
        gallery=gallery,
        checks=(post_preview.checks(item, copy, caption, ig_caption, gallery=len(gallery),
                                    permit_needed=permit["message"] if permit else None,
                                    instagram_linked=tested["instagram"] is not False) if copy else [])
        + _photo_checks(item),
        instagram_tested=tested["instagram"],
    )


def _layouts_for(item: dict, language: str) -> dict:
    """The layouts this post can be drawn in (an Arabic poster only has the right-to-left aware ones)."""
    if item["type"] == "listing":
        return poster_generator.LISTING_TEMPLATES
    return {k: v for k, v in poster_generator.TEXT_CARD_TEMPLATES.items()
            if language != "ar" or k in poster_generator.ARABIC_TEMPLATES}


@app.route("/queue/<item_id>/look/<template>/<theme>/<font>.jpg")
def queue_look_thumbnail(item_id, template, theme, font):
    """This post drawn in one layout, colour theme and font: the pictures in the poster editor's picker. Drawn the first
    time it is asked for and then kept; it only draws, and never writes to the queue or calls Claude."""
    _, item = _get_item(item_id)
    copy = (item or {}).get("copy_override") or {}
    if item is None or not copy.get("headline"):
        abort(404, "Nothing to draw yet.")
    language = poster_generator.language_for(item, copy)
    if template not in _layouts_for(item, language) or theme not in poster_generator.THEMES \
            or font not in poster_generator.FONT_PAIRS:
        abort(404, "That look isn't available for this post.")
    try:
        path = look_previews.look_thumbnail(item, copy, template, theme, font, language)
    except RuntimeError as e:                              # a photo that can't be read: no picture, not a crash
        abort(404, str(e))
    return send_from_directory(path.parent, path.name, max_age=0)


@app.route("/queue/<item_id>/font/<font>.jpg")
def queue_font_sample(item_id, font):
    """The post's headline set in one typeface (the font choices in the poster editor)."""
    _, item = _get_item(item_id)
    copy = (item or {}).get("copy_override") or {}
    if item is None or font not in poster_generator.FONT_PAIRS:
        abort(404, "Unknown font.")
    path = look_previews.font_sample(font, str(copy.get("headline") or ""), str(copy.get("body") or ""))
    return send_from_directory(path.parent, path.name, max_age=0)


def _photo_checks(item: dict) -> list[dict]:
    """Weak photos on a post, as preview checks: a listing's own photos, or the library photo behind a text poster."""
    found = []
    if item.get("type") == "listing":
        for number, relative in enumerate((item.get("photos") or [])[:8], 1):
            path = config.BASE_DIR / relative
            if path.is_file():
                found += [(f"Photo {number}", photos.report_for(path))]
    elif item.get("type") != "video":
        style = poster_generator.style_for(item, poster_generator.language_for(item, item.get("copy_override") or {}))
        behind = photo_library.resolve(item) if style["template"] in poster_generator.PHOTO_TEMPLATES else None
        if behind is not None:
            found += [("The photo behind the words", photos.report_for(behind))]
    out = []
    for label, report in found:
        bad = any(i["level"] == "bad" for i in (report or {}).get("issues", []))
        for note in photos.notes(report, label)[:2]:
            out.append({"tone": "warning" if bad else "info", "text": note})
    return out


def _photo_context(item: dict, style: dict) -> dict:
    """What the poster editor shows about photos: the library to choose a background from (text posts, when a Photo
    layout is chosen), what is weak about the photo behind the words, and how each of a listing's photos looks."""
    library = photo_library.names()
    behind = style["template"] in poster_generator.PHOTO_TEMPLATES
    used = photo_library.resolve(item) if behind and item["type"] != "listing" else None
    listing = []
    if item["type"] == "listing":
        for number, relative in enumerate((item.get("photos") or [])[:8], 1):
            path = config.BASE_DIR / relative
            report = photos.report_for(path) if path.is_file() else None
            listing.append({"url": url_for("photo_file", filename=path.name), "report": report,
                            "notes": photos.notes(report), "number": number, "missing": not path.is_file()})
    return {"library_names": library, "uses_photo_layout": behind,
            "background_choice": item.get("background_photo") or "",
            "background_notes": photos.notes(photos.report_for(used)) if used else [], "listing_photos": listing}


@app.route("/queue/<item_id>/design", methods=["GET", "POST"])
def queue_design(item_id):
    """Poster editor: pick a template/theme/font, tweak the generated text,
    and re-render as many times as you want before it ever posts. Every
    render here also saves - post_item_now()/run() then use the saved
    copy_override instead of asking Claude again."""
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")

    # What this post is drawn with right now (the language needs the saved copy: no Arabic headline, no Arabic poster).
    saved_copy = item.get("copy_override") or {}
    current_style = poster_generator.style_for(item, poster_generator.language_for(item, saved_copy))

    def pick(field: str, allowed):
        value = request.form.get(field)
        return value if value in allowed else current_style[field]

    if request.method == "POST":
        item["theme"] = pick("theme", poster_generator.THEMES)
        item["font"] = pick("font", poster_generator.FONT_PAIRS)
        if item["type"] in poster_generator.ARABIC_TYPES:
            asked = request.form.get("poster_language", "")
            valid = asked in poster_generator.POSTER_LANGUAGES
            item["poster_language"] = asked if valid else poster_generator.language_choice(item)

        if request.form.get("action") == "regenerate_ai":
            try:
                item["copy_override"] = content_generator.generate_copy(item)
                flash("Generated fresh copy with Claude.", "success")
            except Exception as e:
                flash(f"AI regenerate failed: {e}", "error")
        else:
            def field(name: str, limit: int) -> str:
                return request.form.get(name, "").strip()[:limit]
            tags = [h.strip().lstrip("#") for h in request.form.get("hashtags", "").split(",") if h.strip()]
            item["copy_override"] = {
                "headline": field("headline", 200),
                "body": field("body", 400),
                "caption": field("caption", 4000),
                "caption_ar": field("caption_ar", 4000),
                "hashtags": tags[:15],
                "headline_ar": field("headline_ar", 200),
                "body_ar": field("body_ar", 400),
            }

        # Now the copy is known, so is the language the poster can really be drawn in, and the layouts that suit it.
        language = poster_generator.language_for(item, item.get("copy_override") or {})
        current_style = poster_generator.style_for(item, language)
        look = poster_generator.look_by_key(item["type"], request.form.get("look", ""), language)
        if look:                                            # a ready-made look sets layout, colour and font together
            item["theme"], item["font"] = look["theme"], look["font"]
        item["template"] = look["template"] if look else pick("template", _layouts_for(item, language))
        clear_background = False
        if "background_photo" in request.form and item["type"] != "listing":     # the photo behind the words
            wanted = request.form.get("background_photo", "")
            if wanted == "":
                clear_background = True                                        # automatic
                item.pop("background_photo", None)
            elif wanted == photo_library.NONE or photo_library.path_for(wanted) is not None:
                item["background_photo"] = wanted

        if (item.get("copy_override") or {}).get("headline"):
            try:
                poster_generator.generate_poster(item, item["copy_override"])
            except Exception as e:
                flash(f"Poster render failed: {e}", "error")
        else:
            flash('Add a headline (or click "Regenerate with AI") before generating a poster.', "error")

        # Only the design fields are written back, so edits made elsewhere while the
        # (slow) render ran - status, photos, other items - are not overwritten.
        store.update_item(item_id, {k: item[k] for k in ("template", "theme", "font", "poster_language",
                                                         "background_photo") if k in item}
                          | ({"copy_override": item["copy_override"]} if "copy_override" in item else {}),
                          remove=["background_photo"] if clear_background else ())

    elif not content_generator.usable_override(item) and request.headers.get("Sec-Fetch-Site") != "cross-site":
        # No usable draft yet (first visit, or a past AI-seed attempt that failed and
        # left it blank/half-filled) - seed a real AI draft so there's something to look at and tweak.
        try:
            item["copy_override"] = content_generator.generate_copy(item)
            poster_generator.generate_poster(item, item["copy_override"])
            store.update_item(item_id, {"copy_override": item["copy_override"]})
        except Exception as e:
            flash(f"Could not generate initial copy: {e}", "error")

    renders = poster_generator.renders_for(item_id)
    item["_title"] = str(item.get("title") or item.get("topic") or item_id)
    copy = item.get("copy_override") or {}
    language = poster_generator.language_for(item, copy)
    asked_arabic = poster_generator.language_choice(item) == "ar"
    style = poster_generator.style_for(item, language)
    return render_template(
        "design.html",
        item=item,
        copy=copy,
        poster_filename=renders[0].name if renders else None,
        poster_alt=poster_generator.describe(item, copy, language),
        style=style,
        language=language, language_choice=poster_generator.language_choice(item),
        can_choose_language=item["type"] in poster_generator.ARABIC_TYPES,
        arabic_note=poster_generator.arabic_problem(item, copy) if asked_arabic and language != "ar" else None,
        poster_languages=poster_generator.POSTER_LANGUAGES,
        layout_options=_layouts_for(item, language),
        themes=poster_generator.THEMES,
        fonts=poster_generator.FONT_PAIRS,
        can_preview=bool(copy.get("headline")),
        font_sample=look_previews.FONT_SAMPLE_SIZE,
        **_photo_context(item, style),
        looks=[{**look, "current": (look["template"], look["theme"]) == (style["template"], style["theme"])
                and (language == "ar" or look["font"] == style["font"])}
               for look in poster_generator.looks_for(item["type"], language)],
    )
