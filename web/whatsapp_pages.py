"""WhatsApp: groups, sharing a poster by hand, linking the number, automatic sending and failure alerts."""
from __future__ import annotations

from flask import flash, jsonify, redirect, render_template, request, url_for

import alerts
import config
import content_generator
import permits
import store
import wa_link
import whatsapp
import whatsapp_auto

from web.core import app
from web.common import _ago, _all_items


# --- WhatsApp (assisted sharing) -----------------------------------------------------------------
# The dashboard keeps the group list and a record of what went where; a person presses Send in WhatsApp.
# See whatsapp.py for why nothing here logs in to WhatsApp or sends on its own.

WHATSAPP_SHARE_LIMIT = 30  # posters listed on the WhatsApp page (newest queue entries first)


def _whatsapp_form() -> dict:
    return {k: request.form.get(k, "")[:2000] for k in ("name", "invite", "language", "notes")}


def _render_whatsapp(error: str | None = None, values: dict | None = None, code: int = 200,
                     edit_id: str | None = None):
    data = whatsapp.load()
    last = whatsapp.last_sent_by_group(data["sent"])
    groups = [{**g, "_language": whatsapp.LANGUAGES.get(g.get("language"), whatsapp.LANGUAGES["both"]),
               "_last": _ago(last.get(g["id"]))} for g in data["groups"]]
    editing = next((g for g in groups if g["id"] == (edit_id or request.args.get("edit"))), None)

    items, _ = _all_items()
    sent_to = whatsapp.sent_counts(data["sent"])
    order = {"pending": 0, "posted": 1}
    ready = [i for i in items if i.get("type") != "video" and i["_poster"] and i["_caption"]]
    ready.sort(key=lambda i: order.get(i["status"], 2))  # stable: keeps queue order within a status
    posters = [{**i, "_sent_to": sent_to.get(i.get("id"), 0)} for i in ready[:WHATSAPP_SHARE_LIMIT]]

    link = wa_link.status()
    auto = whatsapp.auto_settings(data)
    if auto["last_run"]:
        auto["last_run"] = {**auto["last_run"], "relative": _ago(auto["last_run"].get("at"))}
    alert = whatsapp.alert_settings(data)
    if alert["last"]:
        alert["last"] = {**alert["last"], "relative": _ago(alert["last"].get("at"))}
    sent_auto = sum(1 for s in data["sent"] if s.get("via") == "auto")
    html = render_template(
        "whatsapp.html", link=link, link_label=wa_link.STATE_LABELS.get(link["state"], link["state"]),
        qr_uri=wa_link.qr_data_uri(link.get("qr")),
        install_problem=None if link["running"] else wa_link.install_problem(),
        auto=auto, auto_groups=sum(1 for g in groups if g.get("auto") and g.get("jid")),
        alert=alert, alert_choices=[g for g in groups if g.get("jid")],
        limits=whatsapp.AUTO_LIMITS,
        poll=link["state"] in ("qr", "connecting", "disconnected") or bool(request.args.get("starting")),
        groups=groups, editing=editing, languages=whatsapp.LANGUAGES, error=error,
        values=values or ({k: editing.get(k, "") for k in ("name", "invite", "language", "notes")} if editing else {}),
        posters=posters, poster_total=len(ready), phone=config.PHONE,
        max_groups=whatsapp.MAX_GROUPS, name_max=whatsapp.NAME_MAX, notes_max=whatsapp.NOTES_MAX,
        sent_total=len(data["sent"]), sent_auto=sent_auto, sent_manual=len(data["sent"]) - sent_auto,
    )
    return html, code


@app.route("/whatsapp")
def whatsapp_page():
    return _render_whatsapp()


@app.route("/whatsapp/groups/add", methods=["POST"])
def whatsapp_add_group():
    values = _whatsapp_form()
    try:
        group = whatsapp.add_group(**values)
    except ValueError as e:
        return _render_whatsapp(error=str(e), values=values, code=400)
    flash(f'Added the group "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/edit", methods=["POST"])
def whatsapp_edit_group(group_id):
    values = _whatsapp_form()
    try:
        group = whatsapp.update_group(group_id, **values)
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
        return redirect(url_for("whatsapp_page"))
    except ValueError as e:
        return _render_whatsapp(error=str(e), values=values, code=400, edit_id=group_id)
    flash(f'Saved "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/delete", methods=["POST"])
def whatsapp_delete_group(group_id):
    try:
        name = whatsapp.delete_group(group_id)
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    else:
        flash(f'Removed "{name}". Nothing was changed in WhatsApp itself.', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


def _shareable(item_id: str) -> dict | None:
    items, _ = _all_items()
    return next((i for i in items if i.get("id") == item_id), None)


@app.route("/whatsapp/send/<item_id>")
def whatsapp_send(item_id):
    """Everything needed to share one poster: copy the image, copy the caption, open each group, tick it off."""
    item = _shareable(item_id)
    if item is None:
        flash(f"{item_id} is not in the queue.", "error")
        return redirect(url_for("whatsapp_page"))
    copy = content_generator.usable_override(item) if item.get("type") in store.VALID_TYPES else None
    ready = bool(copy and item["_poster"] and item.get("type") != "video")

    data = whatsapp.load()
    groups, captions = [], {}
    if ready:
        sent = whatsapp.sent_for_item(data["sent"], item_id)
        wanted = {g.get("language", "both") for g in data["groups"]} or {"both"}
        for key in whatsapp.LANGUAGES:  # fixed order, only the languages some group uses
            if key in wanted:
                captions[key] = whatsapp.caption_for(copy, key, permits.number_to_print(item))
        groups = [{**g, "_language": whatsapp.LANGUAGES.get(g.get("language"), whatsapp.LANGUAGES["both"]),
                   "_sent_at": sent.get(g["id"]), "_ago": _ago(sent.get(g["id"]))} for g in data["groups"]]
    return render_template("whatsapp_send.html", item=item, ready=ready, groups=groups, captions=captions,
                           languages=whatsapp.LANGUAGES)


@app.route("/whatsapp/send/<item_id>/<group_id>", methods=["POST"])
def whatsapp_mark_sent(item_id, group_id):
    if _shareable(item_id) is None:
        flash(f"{item_id} is not in the queue.", "error")
        return redirect(url_for("whatsapp_page"))
    try:
        whatsapp.mark_sent(item_id, group_id, sent=request.form.get("state") != "unsent")
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
        return redirect(url_for("whatsapp_send", item_id=item_id))
    return redirect(url_for("whatsapp_send", item_id=item_id) + f"#g-{group_id}")  # only real ids reach here


# --- WhatsApp: the link, group import, and automatic sending -------------------------------------
# Automatic sending posts through the linked number (wa_link.py -> wa_bridge/). It breaks WhatsApp's terms and can
# get the number banned, so it is switched off until someone turns it on here, and it stops at any unclear result.

@app.route("/whatsapp/link/status")
def whatsapp_link_status():
    """Polled by the page while pairing: the connection state and the current QR code (it rotates every ~20 s)."""
    link = wa_link.status()
    response = jsonify({"state": link["state"], "label": wa_link.STATE_LABELS.get(link["state"], link["state"]),
                        "me": link.get("me"), "qr": wa_link.qr_data_uri(link.get("qr")), "running": link["running"]})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/whatsapp/link/start", methods=["POST"])
def whatsapp_link_start():
    try:
        result = wa_link.start()
    except wa_link.BridgeError as e:
        flash(str(e), "error")
        return redirect(url_for("whatsapp_page") + "#link")
    if result == "running":
        flash("The WhatsApp helper is already running.", "success")
        return redirect(url_for("whatsapp_page") + "#link")
    flash("Starting the WhatsApp helper. A QR code appears below in a few seconds.", "success")
    return redirect(url_for("whatsapp_page", starting=1) + "#link")


@app.route("/whatsapp/link/logout", methods=["POST"])
def whatsapp_link_logout():
    whatsapp.set_auto_enabled(False, "WhatsApp was unlinked.")  # first, so nothing can send while it is being unlinked
    try:
        wa_link.logout()
    except wa_link.BridgeError as e:
        flash(f"Automatic sending is switched off, but WhatsApp could not be unlinked: {e}", "error")
    else:
        flash("WhatsApp unlinked and automatic sending switched off. The saved login was deleted.", "success")
    return redirect(url_for("whatsapp_page") + "#link")


def _listed_groups():
    """The groups the linked number is in (the helper is the only source of real group ids)."""
    try:
        return wa_link.groups()
    except wa_link.BridgeError as e:
        flash(f"Could not read your WhatsApp groups: {e}", "error")
        return None


@app.route("/whatsapp/import")
def whatsapp_import():
    found = _listed_groups()
    if found is None:
        return redirect(url_for("whatsapp_page") + "#link")
    data = whatsapp.load()
    known = {g["jid"]: g for g in data["groups"] if g.get("jid")}
    rows = [{**g, "known": g["jid"] in known, "auto": bool(known.get(g["jid"], {}).get("auto"))} for g in found]
    return render_template("whatsapp_import.html", rows=rows, max_groups=whatsapp.MAX_GROUPS)


@app.route("/whatsapp/import", methods=["POST"])
def whatsapp_import_save():
    found = _listed_groups()
    if found is None:
        return redirect(url_for("whatsapp_page") + "#link")
    wanted = set(request.form.getlist("jid"))
    # Only ids WhatsApp itself lists can be chosen, whatever the form says.
    chosen = [{"jid": g["jid"], "name": g.get("name", "")} for g in found if g["jid"] in wanted]
    counts = whatsapp.import_groups(chosen)
    listed = {g["jid"] for g in found}
    turned_off = 0
    for group in whatsapp.load()["groups"]:  # a listed group that was ticked before and isn't now: switch it off
        if group.get("auto") and group.get("jid") in listed and group["jid"] not in wanted:
            whatsapp.set_group_auto(group["id"], False)
            turned_off += 1
    parts = [f"{counts['added']} added", f"{counts['linked']} linked to your list", f"{turned_off} switched off"]
    if counts["skipped"]:
        parts.append(f"{counts['skipped']} skipped")
    flash("Groups updated: " + ", ".join(parts) + ".", "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/groups/<group_id>/auto", methods=["POST"])
def whatsapp_group_auto(group_id):
    try:
        group = whatsapp.set_group_auto(group_id, request.form.get("state") == "on")
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(f'Automatic sending {"on" if group["auto"] else "off"} for "{group["name"]}".', "success")
    return redirect(url_for("whatsapp_page") + "#groups")


@app.route("/whatsapp/auto/settings", methods=["POST"])
def whatsapp_auto_settings():
    try:
        limits = ("per_day", "hour_from", "hour_to", "pause_min", "pause_max")
        whatsapp.save_auto({k: request.form.get(k, "") for k in limits})
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash("Sending limits saved.", "success")
    return redirect(url_for("whatsapp_page") + "#auto")


@app.route("/whatsapp/auto/switch", methods=["POST"])
def whatsapp_auto_switch():
    if request.form.get("state") != "on":
        whatsapp.set_auto_enabled(False)
        flash("Automatic sending is paused. Nothing more will be sent until you switch it on.", "success")
        return redirect(url_for("whatsapp_page") + "#auto")
    link = wa_link.status()
    data = whatsapp.load()
    if link["state"] != "connected":
        flash("Link WhatsApp first: automatic sending needs a connected number.", "error")
    elif not any(g.get("auto") and g.get("jid") for g in data["groups"]):
        flash("Choose at least one group for automatic sending first (Choose groups).", "error")
    else:
        whatsapp.save_auto({"enabled": True})
        flash("Automatic sending is ON: posts go to the chosen groups, within your limits. Pause it any time.",
              "success")
    return redirect(url_for("whatsapp_page") + "#auto")


@app.route("/whatsapp/alerts", methods=["POST"])
def whatsapp_alert_group():
    try:
        group = whatsapp.set_alert_group(request.form.get("group_id", "").strip())
    except whatsapp.NoSuchGroup:
        flash("That group is no longer in the list.", "error")
    except ValueError as e:
        flash(str(e), "error")
    else:
        flash(f'Failure alerts go to "{group["name"]}".' if group else
              "Failure alerts are off: a failed run only shows on this Mac and in the dashboard.", "success")
    return redirect(url_for("whatsapp_page") + "#alerts")


@app.route("/whatsapp/alerts/test", methods=["POST"])
def whatsapp_alert_test():
    status, detail = alerts.send_test()
    flash(f"Test alert sent. {detail}" if status == "sent" else f"Test alert: {detail}",
          "success" if status == "sent" else "error")
    return redirect(url_for("whatsapp_page") + "#alerts")


@app.route("/whatsapp/auto/run", methods=["POST"])
def whatsapp_auto_run():
    if request.form.get("mode") == "dry":
        result = whatsapp_auto.run(dry=True, log=lambda _message: None)
        lines = [f'{p["group"]}: {p["title"]}' for p in result["planned"]] + result["notes"]
        flash("\n".join([result["message"], *lines]), "success")
        return redirect(url_for("whatsapp_page") + "#auto")
    if not whatsapp.auto_settings()["enabled"]:
        flash("Automatic sending is switched off. Switch it on first.", "error")
    else:
        whatsapp_auto.run_in_background()
        flash("Started. It sends one post per group, with pauses; the result appears under Last run.", "success")
    return redirect(url_for("whatsapp_page") + "#auto")
