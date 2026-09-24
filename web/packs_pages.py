"""Look packs: a set of ready-made poster looks with one mood, used for new posts and for restyling the queue."""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for

import approvals
import look_packs
import poster_generator
import store

from web.core import app

SAMPLES_ON_A_CARD = 6


def _label(style: dict) -> str:
    """"Glass, Swiss Orange": a layout and colour theme in words."""
    layouts = {**poster_generator.TEXT_CARD_TEMPLATES, **poster_generator.LISTING_TEMPLATES}
    layout = layouts.get(style["template"], style["template"]).split(" (")[0]
    theme = poster_generator.THEMES.get(style["theme"], {}).get("label", style["theme"]).split(" (")[0]
    return f"{layout}, {theme}"


def _pack_or_404(key: str) -> dict:
    pack = poster_generator.pack_by_key(key)
    if pack is None:
        abort(404, "Unknown look pack.")
    return pack


def _in_use() -> dict:
    """What posts without a look of their own are drawn from now: {"mode", "pack" (its key, or None)}."""
    mode = poster_generator.style_mode()
    pack = poster_generator.active_pack() if mode == "pack" else None
    if mode == "brand":
        return {"mode": mode, "pack": "brand"}
    return {"mode": mode, "pack": pack["key"] if pack else None}


@app.route("/packs")
def packs_page():
    """Every look pack as a card with a few of its looks, and which one new posts use."""
    use = _in_use()
    cards = []
    for pack in poster_generator.LOOK_PACKS:
        looks = poster_generator.pack_looks(pack, "tip")
        cards.append({"pack": pack, "samples": looks[:SAMPLES_ON_A_CARD], "n_text": len(looks),
                      "n_listing": len(poster_generator.pack_looks(pack, "listing")),
                      "active": use["pack"] == pack["key"]})
    return render_template("packs.html", cards=cards, use=use)


@app.route("/packs/<key>")
def pack_page(key):
    """One pack: its looks, and the look each queued post would get (nothing changes until Restyle is pressed)."""
    pack = _pack_or_404(key)
    queue = store.load_queue()
    preview = look_packs.plan(pack, queue)
    rows = [{**row, "now": _label(row["current"])} for row in preview["rows"]]
    last = look_packs.last_restyle()
    return render_template(
        "pack.html", pack=pack, use=_in_use(), rows=rows, no_text=len(preview["no_text"]),
        text_looks=poster_generator.pack_looks(pack, "tip"), listing_looks=poster_generator.pack_looks(pack, "listing"),
        approval_on=approvals.mode() != "off", max_restyle=look_packs.MAX_RESTYLE,
        last=last and {"count": len(last["items"]), "at": str(last.get("at", "")).replace("T", " "),
                       "pack": (poster_generator.pack_by_key(last.get("pack")) or {}).get("name", "a look pack")})


@app.route("/packs/<key>/use", methods=["POST"])
def pack_use(key):
    """Posts made from now on (and any without a look of their own) are drawn from this pack."""
    pack = _pack_or_404(key)
    if key == "brand":
        store.set_setting("poster_style", "brand")
    else:
        store.set_setting("poster_style", "pack")
        store.set_setting("poster_pack", key)
    flash(f"Saved: new posts use the {pack['name']} look pack. Posts that already have a look keep it.", "success")
    return redirect(url_for("pack_page", key=key))


@app.route("/packs/<key>/apply", methods=["POST"])
def pack_apply(key):
    """Give the ticked posts the looks the page showed for them."""
    pack = _pack_or_404(key)
    picks = {}
    for item_id in request.form.getlist("ids"):
        if store.ID_PATTERN.match(item_id):
            picks[item_id] = request.form.get(f"look_{item_id}", "")
    if not picks:
        flash("Tick at least one post to restyle.", "error")
        return redirect(url_for("pack_page", key=key))
    result = look_packs.apply(pack, picks)
    if not result["applied"]:
        flash("Nothing was restyled: those posts have changed since the page was drawn. Look again and retry.", "error")
        return redirect(url_for("pack_page", key=key))
    count = result["applied"]
    message = f"Restyled {count} post{'' if count == 1 else 's'} with the {pack['name']} look pack."
    if result["redrawn"]:
        message += f" {result['redrawn']} poster{'' if result['redrawn'] == 1 else 's'} redrawn."
    if result["approve_again"]:
        n = result["approve_again"]
        message += (f" {n} {'was' if n == 1 else 'were'} approved before and now need{'s' if n == 1 else ''} "
                    "approving again.")
    if result["skipped"]:
        message += f" {result['skipped']} could not be restyled (changed since the page was drawn)."
    message += " You can put the earlier looks back below."
    flash(message, "success")
    if result["failed"]:
        flash(f"{result['failed']} poster{'' if result['failed'] == 1 else 's'} could not be redrawn; the look is "
              "saved and is used when the poster is next made.", "error")
    return redirect(url_for("pack_page", key=key))


@app.route("/packs/<key>/restore", methods=["POST"])
def pack_restore(key):
    """Put back the looks the last restyle replaced (whichever pack did it)."""
    _pack_or_404(key)
    result = look_packs.undo()
    if not result["restored"]:
        flash("There is nothing to put back.", "error")
    else:
        n = result["restored"]
        message = f"Put back the earlier look on {n} post{'' if n == 1 else 's'}."
        if result["skipped"]:
            message += f" {result['skipped']} had gone out or been removed since, and were left alone."
        flash(message, "success")
    return redirect(url_for("pack_page", key=key))
