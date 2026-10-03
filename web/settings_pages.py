"""Settings, the poster Styles gallery (and a post's chosen style), and the Setup check page."""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, send_from_directory, url_for

import approvals
import arabic
import config
import content_generator
import jobs
import look_previews
import permits
import photo_library
import poster_designs
import poster_generator
import setup_check
import store

from web.core import app
from web.common import _all_items, _fail, _get_item, _waiting_for_approval, compute_status
from web.job_pages import CHECKS, start_job


def _settings(part: str) -> str:
    """Settings, in two tabs: "posting" (how posts are made and when they may go out) and "display" (the look, brand
    details, your data). The connections have their own tab, Channels."""
    return render_template("settings.html", part=part, status=compute_status(), cfg=config,
                           language_mode=poster_generator.language_mode(),
                           language_modes=poster_generator.LANGUAGE_MODES, arabic_ready=arabic.available(),
                           permit_rule=permits.rule(), permit_rules=permits.RULES, permit_print=permits.print_on_ads(),
                           approval_mode=approvals.mode(), approval_modes=approvals.MODES,
                           style_mode=poster_generator.style_mode(), style_modes=poster_generator.STYLE_MODES,
                           active_pack=poster_generator.active_pack(),
                           photo_mode=poster_generator.photo_mode(), photo_modes=poster_generator.PHOTO_MODES,
                           library_count=photo_library.count(),
                           counts={"themes": len(poster_generator.THEMES), "fonts": len(poster_generator.FONT_PAIRS),
                                   "layouts": len(poster_generator.TEXT_CARD_TEMPLATES)
                                   + len(poster_generator.LISTING_TEMPLATES)})


@app.route("/settings")
def settings_page():
    return _settings("posting")


@app.route("/settings/display")
def settings_display():
    return _settings("display")


# Channels, in the order they matter: where posts go, what writes them, then the optional extras. Each card reads its
# state from the setup check, so this page and Setup never disagree.
CHANNELS = (
    ("facebook_page", "Facebook Page", "Where every post is published."),
    ("instagram_connection", "Instagram", "Photo posts go here too, through the same Facebook token."),
    ("anthropic_key", "Claude", "Writes captions and poster text for new posts."),
    ("whatsapp", "WhatsApp", "Posts to your groups and sends failure alerts, through the linked number."),
    ("alerts", "Failure alerts", "A message in a WhatsApp group when a scheduled run fails."),
    ("lead_capture", "Facebook lead capture", "Comments, messages and lead forms arriving in the inbox."),
    ("pms", "Property management system", "Vacant units becoming listings."),
    ("dashboard_login", "Dashboard login", "A password in front of this dashboard."),
)


@app.route("/channels")
def channels_page():
    rows = {r["key"]: r for r in setup_check.run_all()}
    cards = [{"key": key, "title": title, "what": what, "row": rows.get(key)} for key, title, what in CHANNELS]
    return render_template("channels.html", cards=cards, status=compute_status(), cfg=config)


# --- poster styles ------------------------------------------------------------

STYLE_PREVIEW_VERSION = 2  # bump when a layout's drawing changes, so cached gallery previews are redrawn
STYLE_SAMPLE_COPY = {
    "headline": "Five things people forget to check during a property viewing",
    "body": "A quick checklist so you are not surprised after you have signed.",
}
STYLE_SAMPLE_LISTING = {
    "price": "AED 45,000/year", "location": "Al-Ammar bin Yasir St, Ajman", "bedrooms": 2, "bathrooms": 2,
    "highlights": ["Covered parking", "Sea view", "Central A/C"],
}
STYLE_SAMPLE_LISTING_COPY = {"headline": "2 Bedroom apartment, Corniche Tower"}


@app.route("/styles")
def styles_page():
    """Browse every layout in a chosen colour theme and font. With ?post=<id>, each one can be applied to that post."""
    post_id = request.args.get("post", "")
    item = None
    if store.ID_PATTERN.match(post_id):
        item = store.find_item(store.load_queue(), post_id)
    kind = "listing" if (item and item.get("type") == "listing") or request.args.get("kind") == "listing" else "text"
    current = poster_generator.style_for(item) if item else None
    fallback = current or {"theme": poster_generator.DEFAULT_THEME, "font": poster_generator.DEFAULT_FONT}
    theme, font = request.args.get("theme"), request.args.get("font")
    theme = theme if theme in poster_generator.THEMES else fallback["theme"]
    font = font if font in poster_generator.FONT_PAIRS else fallback["font"]
    templates = poster_generator.LISTING_TEMPLATES if kind == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    rotation = poster_generator.LISTING_ROTATION if kind == "listing" else poster_generator.TEXT_ROTATION
    # Rotation entries are whole (layout, theme, font) triples; theme and font are fixed for this page view, so what
    # varies card to card is just which layouts happen to pair with them in the curated list.
    rotation_keys = {t for t, th, f in rotation if th == theme and f == font}
    pack = poster_generator.active_pack() if poster_generator.style_mode() == "pack" else None
    if pack:                                     # with a look pack in use, "the rotation" is the pack's own looks
        rotation_keys = {look["template"] for look in poster_generator.pack_looks(pack, "listing" if kind == "listing"
                                                                                  else "tip")
                         if look["theme"] == theme and look["font"] == font}
    return render_template(
        "styles.html", kind=kind, templates=templates, themes=poster_generator.THEMES,
        fonts=poster_generator.FONT_PAIRS, theme=theme, font=font, item=item, current=current,
        mode=poster_generator.style_mode(), modes=poster_generator.STYLE_MODES, rotation_keys=rotation_keys, pack=pack,
        default_template=poster_generator.DEFAULT_TEMPLATE,
        is_brand_combo=theme == poster_generator.DEFAULT_THEME and font == poster_generator.DEFAULT_FONT,
    )


@app.route("/style-preview/<kind>/<template>/<theme>/<font>.jpg")
def style_preview(kind, template, theme, font):
    """A sample poster in one style (drawn on first request, then cached in output/posters/styles/)."""
    templates = poster_generator.LISTING_TEMPLATES if kind == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    if kind not in ("text", "listing") or template not in templates or theme not in poster_generator.THEMES \
            or font not in poster_generator.FONT_PAIRS:
        abort(404)
    target = config.OUTPUT_DIR / "styles" / (f"v{STYLE_PREVIEW_VERSION}-{look_previews.code_digest()}-{kind}-"
                                             f"{template}-{theme}-{font}.jpg")
    if not target.is_file():
        if kind == "listing":
            sample = {"id": "sample", "type": "listing", **STYLE_SAMPLE_LISTING,
                      "_photo_image": poster_designs.sample_photo(poster_generator.THEMES[theme])}
            copy = STYLE_SAMPLE_LISTING_COPY
        else:
            sample, copy = {"id": "sample", "type": "tip"}, STYLE_SAMPLE_COPY
            if template in poster_generator.PHOTO_TEMPLATES:      # a sample picture, never one of your photos
                sample["_photo_image"] = poster_designs.sample_photo(poster_generator.THEMES[theme])
        image = poster_generator.render_poster_image(sample, copy, {"template": template, "theme": theme, "font": font})
        image.thumbnail((640, 640))
        target.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(target, "JPEG", quality=86)
        look_previews.prune(target.parent)
    return send_from_directory(target.parent, target.name, max_age=3600)


@app.route("/queue/<item_id>/style", methods=["POST"])
def queue_set_style(item_id):
    """Apply a layout + colour theme + font (picked in the style gallery) to one post."""
    _, item = _get_item(item_id)
    if item is None:
        return _fail(f"{item_id} not found.")
    layouts = poster_generator.LISTING_TEMPLATES if item["type"] == "listing" else poster_generator.TEXT_CARD_TEMPLATES
    template, theme, font = (request.form.get(k, "") for k in ("template", "theme", "font"))
    if template not in layouts or theme not in poster_generator.THEMES or font not in poster_generator.FONT_PAIRS:
        return _fail("That style isn't available for this kind of post.", item_id)
    updated = store.update_item(item_id, {"template": template, "theme": theme, "font": font})
    label = f"{layouts[template].split(' (')[0]}, {poster_generator.THEMES[theme]['label'].split(' (')[0]}, " \
            f"{poster_generator.FONT_PAIRS[font]['label'].split(' (')[0]}"
    override = content_generator.usable_override(updated)
    if override:
        try:
            poster_generator.generate_poster(updated, override)
        except Exception as e:
            flash(f"Style saved ({label}), but the poster couldn't be redrawn: {e}", "error")
            return redirect(url_for("queue_design", item_id=item_id))
        flash(f"Style applied: {label}. The poster has been redrawn.", "success")
        return redirect(url_for("queue_design", item_id=item_id))
    flash(f"Style saved: {label}. It will be used when this post's poster is made.", "success")
    return redirect(url_for("queue_page", item=item_id))


@app.route("/settings/approval", methods=["POST"])
def settings_approval():
    chosen = request.form.get("mode", "")
    if chosen not in approvals.MODES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#approval")
    store.set_setting("approval_mode", chosen)
    if chosen == "off":
        flash("Saved: posts go out on their own again. Nothing is held for approval.", "success")
    else:
        held = sum(1 for i in _all_items()[0] if _waiting_for_approval(i))
        flash(f"Saved: {approvals.MODES[chosen].lower()}. {held} pending post{'' if held == 1 else 's'} "
              f"{'is' if held == 1 else 'are'} waiting for approval now; approve them in the Queue.", "success")
    return redirect(url_for("settings_page") + "#approval")


@app.route("/settings/permits", methods=["POST"])
def settings_permits():
    rule = request.form.get("rule", "")
    if rule not in permits.RULES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#permits")
    store.set_setting("permit_rule", rule)
    store.set_setting("permit_print", request.form.get("print") != "no")
    flash(f"Saved: {permits.RULES[rule][0].lower() + permits.RULES[rule][1:]}.", "success")
    return redirect(url_for("settings_page") + "#permits")


@app.route("/settings/poster-language", methods=["POST"])
def settings_poster_language():
    mode = request.form.get("mode", "")
    if mode not in poster_generator.LANGUAGE_MODES:
        flash("Choose one of the options.", "error")
        return redirect(url_for("settings_page") + "#poster-language")
    # Posts you have already reviewed keep the language you saw them in: pin it before the new mode applies.
    pinned = 0
    with store.transaction() as queue:
        for item in queue:
            unpinned = item.get("type") in poster_generator.ARABIC_TYPES and not item.get("poster_language")
            reviewed = item.get("status") in ("draft", "pending", "failed") and content_generator.usable_override(item)
            if unpinned and reviewed:
                item["poster_language"] = poster_generator.language_for(item, item["copy_override"])
                pinned += 1
    store.set_setting("poster_language", mode)
    note = ""
    if pinned:
        note = (f" {pinned} post{'' if pinned == 1 else 's'} you had already reviewed "
                f"keep{'s' if pinned == 1 else ''} the language {'it has' if pinned == 1 else 'they have'} now.")
    flash(f"Saved: new posters are drawn in {poster_generator.LANGUAGE_MODES[mode].lower()}.{note}", "success")
    return redirect(url_for("settings_page") + "#poster-language")


@app.route("/settings/photo-enhance", methods=["POST"])
def settings_photo_enhance():
    mode = request.form.get("mode", "")
    if mode not in poster_generator.PHOTO_MODES:
        flash("Choose one of the options.", "error")
    else:
        store.set_setting("photo_enhance", mode)
        flash(f"Saved: {poster_generator.PHOTO_MODES[mode][0].lower()}{poster_generator.PHOTO_MODES[mode][1:]}. "
              "Your stored photos are never changed; this only affects how posters are drawn.", "success")
    return redirect(url_for("settings_page") + "#poster-photos")


@app.route("/settings/poster-style", methods=["POST"])
def settings_poster_style():
    mode = request.form.get("mode", "")
    if mode not in poster_generator.STYLE_MODES:
        flash("Choose one of the options.", "error")
    else:
        store.set_setting("poster_style", mode)
        flash(f"Saved: {poster_generator.STYLE_MODES[mode].lower()}.", "success")
    return redirect(url_for("settings_page") + "#poster-styles")


# --- Setup check ---------------------------------------------------------------------------------

@app.route("/setup")
def setup_page():
    rows = setup_check.run_all()
    saved = setup_check.last_connection_test()
    can_test = bool(config.ANTHROPIC_API_KEY or (config.FB_PAGE_ID and config.FB_PAGE_ACCESS_TOKEN))
    return render_template("setup.html", groups=setup_check.grouped(rows), summary=setup_check.summary(rows),
                           tested=saved["ago"] if saved else "", can_test=can_test)


def _test_connections(log: jobs.Log) -> jobs.Outcome:
    """Runs as a background job: no request (flash, session, url_for) here."""
    results = setup_check.run_connection_tests()["results"]
    bad = sum(1 for r in results.values() if r["state"] != "done")
    tested = f"Tested {len(results)} connection{'' if len(results) == 1 else 's'}"
    if not results:
        return jobs.Outcome("Nothing to test yet: add ANTHROPIC_API_KEY or the Facebook settings to .env first.",
                            "error")
    if bad:
        return jobs.Outcome(f"{tested}: {bad} {'needs' if bad == 1 else 'need'} attention (see below).", "error")
    return jobs.Outcome(f"{tested}: all fine. Nothing was posted.")


@app.route("/setup/test", methods=["POST"])
def setup_test():
    return start_job("test_connections", _test_connections, label="Connection test", lane=CHECKS, back="setup_page")


@app.route("/setup/tick/<key>", methods=["POST"])
def setup_tick(key):
    if key not in setup_check.MANUAL:
        abort(404, "Unknown setup item.")
    done = request.form.get("done") == "1"
    setup_check.set_tick(key, done)
    flash("Marked as done." if done else "Marked as not done yet.", "success")
    return redirect(url_for("setup_page"))
