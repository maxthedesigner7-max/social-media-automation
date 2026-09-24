import html as htmllib
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

import config
import content_generator
import dashboard_app
import look_previews
import poster_generator as pg
import store


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def tip(item_id="tip-1", **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}


APPROVED = {"headline": "My headline", "body": "b", "caption": "My caption", "caption_ar": "", "hashtags": []}


# ---------------------------------------------------------------- header and footer

@pytest.mark.parametrize("path", ["/", "/queue", "/history", "/settings", "/styles", "/no-such-page"])
def test_every_page_has_one_banner_header_and_one_footer_landmark(client, queue_file, path):
    queue_file.write([tip()])
    html = client.get(path).get_data(as_text=True)
    assert html.count("<header") == 1 and html.count("<footer") == 1
    # The header and footer sit directly under <body>, which is what makes them the page's banner / contentinfo landmarks.
    body = re.split(r"<body[^>]*>", html, maxsplit=1)[1]
    assert body.index("<header") < body.index('<div class="app">') < body.index("<footer")


def test_header_has_brand_search_new_post_and_theme_switch(client, queue_file):
    queue_file.write([])
    html = client.get("/").get_data(as_text=True)
    header = html.split("<header", 1)[1].split("</header>", 1)[0]
    assert 'aria-label="Swiss Properties LLC - dashboard home"' in header
    assert 'role="search"' in header and 'action="/search"' in header and 'name="q"' in header and 'for="top-q"' in header
    assert 'href="/queue?new=1"' in header and "New post" in header
    assert "data-toggle-theme" in header and 'aria-label="Switch to dark theme"' in header


def test_header_flags_posts_that_need_attention_on_every_page(client, queue_file):
    queue_file.write([tip("a"), tip("b")])
    assert "need attention" not in client.get("/history").get_data(as_text=True)
    queue_file.write([tip("a", status="failed"), tip("b", status="posting"), tip("c")])
    html = client.get("/history").get_data(as_text=True)
    assert "2 need attention" in html and 'href="/queue?status=failed"' in html
    queue_file.write([tip("a", status="failed")])
    assert "1 needs attention" in client.get("/history").get_data(as_text=True)


def test_header_still_renders_when_the_queue_file_is_corrupt(client, queue_file):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True)
    config.CONTENT_QUEUE_PATH.write_text("{oops")
    r = client.get("/")
    assert r.status_code == 500 and "not valid JSON" in r.get_data(as_text=True) and "<header" in r.get_data(as_text=True)


def test_new_post_link_opens_the_dialog(client, queue_file):
    queue_file.write([])
    assert "data-open-on-load" in client.get("/queue?new=1").get_data(as_text=True)
    assert "data-open-on-load" not in client.get("/queue").get_data(as_text=True)


def test_footer_is_a_slim_status_bar_with_the_logo_and_no_contact_details(client, queue_file):
    queue_file.write([])
    html = client.get("/").get_data(as_text=True)
    footer = htmllib.unescape(html.split("<footer", 1)[1].split("</footer>", 1)[0])
    assert '<img src="/logo.png" alt="" height="20">' in footer  # decorative: the (c) line names the company
    assert re.search(r"© 20\d\d Swiss Properties LLC", footer) and "No live run yet" in footer
    assert "<nav" not in footer and "<a " not in footer, "links live in the tabs; the footer is just a status line"
    for contact in ("tel:", "mailto:", config.EMAIL, config.WEBSITE, config.PHONE, "Contact", "<address", config.TAGLINE):
        assert contact not in footer, f"the footer should not show contact details ({contact})"
    config.LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LAST_RUN_PATH.write_text('{"status": "success", "message": "ok", "at": "2999-01-01T00:00:00+00:00"}')
    assert "Last live run just now: OK" in htmllib.unescape(client.get("/").get_data(as_text=True))


def test_footer_stays_fixed_to_the_window_and_everything_makes_room_for_it():
    footer = _css_rule(".footer")
    assert "position: fixed" in footer and "bottom: 0" in footer and "height: var(--footer-h)" in footer
    assert "padding-bottom: var(--footer-h)" in _css_rule("body")
    for selector in (".app", ".inspector", ".sticky-actions"):
        assert "var(--footer-h)" in _css_rule(selector), f"{selector} must not run under the fixed footer"
    css = (STATIC / "css" / "studio.css").read_text()
    phone = css.split("@media (max-width: 820px) {", 1)[1].split("\n}\n", 1)[0]
    assert "--footer-h: 0px" in phone and ".footer { position: static" in phone, "on phones it is a normal block"


def test_navigation_includes_the_styles_page_and_marks_it_current(client, queue_file):
    queue_file.write([])
    html = client.get("/styles").get_data(as_text=True)
    assert 'aria-current="true">Posts' in html and 'aria-current="page">Looks' in html


# ---------------------------------------------------------------- tabs and scrolling

def test_the_posts_tab_counts_only_the_pending_posts(client, queue_file):
    queue_file.write([tip("a"), tip("b"), tip("c", status="posted"), tip("d", status="draft")])
    html = client.get("/queue").get_data(as_text=True)
    assert html.count('aria-current="page"') == 1
    # Only the two pending posts count; the number is spoken as "2 waiting to post", not just "2".
    assert re.search(r'>Posts<span class="count">2<span class="sr-only"> waiting to post</span></span>', html)


def test_the_tabs_show_no_count_when_nothing_is_pending(client, queue_file):
    queue_file.write([tip("a", status="posted")])
    assert 'class="count"' not in client.get("/").get_data(as_text=True)


def test_the_tabs_still_render_when_the_queue_file_is_corrupt(client, queue_file):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True)
    config.CONTENT_QUEUE_PATH.write_text("{oops")
    html = client.get("/").get_data(as_text=True)
    assert 'aria-label="Main"' in html and 'class="count"' not in html


STATIC = Path(__file__).resolve().parent.parent / "static"  # config.BASE_DIR points at a temp folder in tests


def _css_rule(selector: str) -> str:
    css = (STATIC / "css" / "studio.css").read_text()
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{(.*?)\}", css, re.S)
    assert match, f"no rule for {selector}"
    return match.group(1)


@pytest.mark.parametrize("selector", [".inspector", ".bulkbar", ".design .preview"])
def test_sticky_panels_stop_below_the_header_not_under_it(selector):
    assert "top: var(--sticky-top)" in _css_rule(selector)


def test_sticky_action_bar_clears_the_footer():
    assert "bottom: calc(var(--footer-h)" in _css_rule(".sticky-actions")


def test_page_scroll_settings_keep_focus_and_anchors_clear_of_the_header():
    rule = _css_rule("html")
    assert "scroll-padding-top: var(--sticky-top)" in rule
    assert "scroll-padding-bottom: calc(var(--footer-h)" in rule
    assert "scrollbar-gutter: stable" in rule


def test_inspector_scrolls_on_its_own_without_squashing_its_rows_or_chaining_the_scroll():
    rule = _css_rule(".inspector")
    assert "grid-auto-rows: max-content" in rule
    assert "overscroll-behavior: contain" in rule and "overflow-y: auto" in rule


def test_bulk_bar_is_always_present_so_selecting_a_card_cannot_shift_the_grid():
    css = (STATIC / "css" / "studio.css").read_text()
    assert not re.search(r"\.bulkbar\[data-empty=\"true\"\]\s*\{[^}]*display:\s*none", css)


def test_choosing_a_post_opens_it_in_place_and_otherwise_follows_the_link():
    """app.js swaps the panel for the one on the post's own page and updates the address; if that fails it follows
    the link, remembering the scroll position through the reload."""
    js = (STATIC / "js" / "app.js").read_text()
    assert "a.card-link, a.row-link" in js and "history.pushState" in js and "popstate" in js
    assert "sessionStorage" in js and "scrollTo" in js and "location.href = url" in js


def test_every_post_link_leads_to_a_page_whose_panel_is_that_post(client, queue_file):
    """What the in-place opening relies on: a card or row's link is the post's own page, its panel says which post
    it shows, and the filters and view come along."""
    queue_file.write([tip(f"t{n}") for n in range(4)])
    for path in ("/queue", "/queue?view=list&status=pending"):
        links = re.findall(r'<a class="card-link(?: row-link)?" href="([^"]+)"', client.get(path).get_data(as_text=True))
        assert len(links) == 4, path
        for href in map(htmllib.unescape, links):
            item = parse_qs(urlparse(href).query)["item"][0]
            assert ("view=list" in href) is ("view=list" in path) and ("status=pending" in href) is ("status" in path)
            page = client.get(href).get_data(as_text=True)
            assert f'<aside class="inspector" aria-labelledby="inspector-heading" data-post="{item}">' in page
            assert re.search(rf'href="[^"]*item={item}[^"]*" aria-current="true"', page), href


# ---------------------------------------------------------------- the style gallery

def test_gallery_lists_every_layout_with_a_preview_and_a_name(client, queue_file):
    queue_file.write([])
    text = client.get("/styles").get_data(as_text=True)
    for key, label in pg.TEXT_CARD_TEMPLATES.items():
        assert f"/style-preview/text/{key}/orange/arial.jpg" in text and f"<h2>{label.split(' (')[0]}</h2>" in text
    listing = client.get("/styles?kind=listing").get_data(as_text=True)
    assert all(f"/style-preview/listing/{key}/orange/arial.jpg" in listing for key in pg.LISTING_TEMPLATES)


def test_gallery_theme_and_font_choices_apply_and_bad_values_are_ignored(client, queue_file):
    queue_file.write([])
    assert "/style-preview/text/quote/royal/futura.jpg" in client.get("/styles?theme=royal&font=futura").get_data(as_text=True)
    assert "/style-preview/text/quote/orange/arial.jpg" in client.get("/styles?theme=nope&font=<b>").get_data(as_text=True)


def test_gallery_for_a_post_offers_use_buttons_and_marks_the_current_style(client, queue_file):
    queue_file.write([tip("t1", template="quote", theme="royal", font="futura")])
    body = client.get("/styles?post=t1").get_data(as_text=True)
    assert body.count('action="/queue/t1/style"') == len(pg.TEXT_CARD_TEMPLATES) and "Use for this post" in body
    assert "In use on this post" in body and body.count("is-current") == 1
    assert 'name="theme" value="royal"' in body and 'name="font" value="futura"' in body       # starts from the post's own look
    queue_file.write([{"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L"}])
    listing = client.get("/styles?post=l1").get_data(as_text=True)
    assert "/style-preview/listing/frame/" in listing and "/style-preview/text/" not in listing


def test_gallery_ignores_a_malformed_or_unknown_post_id(client, queue_file):
    queue_file.write([tip()])
    for post in ("../../etc", "nope", "<script>"):
        r = client.get(f"/styles?post={post}")
        assert r.status_code == 200 and "Use for this post" not in r.get_data(as_text=True)


def test_preview_route_draws_caches_and_validates(client, isolated_project):
    r = client.get("/style-preview/text/quote/royal/futura.jpg")
    assert r.status_code == 200 and r.mimetype == "image/jpeg"
    cached = config.OUTPUT_DIR / "styles" / (f"v{dashboard_app.settings_pages.STYLE_PREVIEW_VERSION}-"
                                             f"{look_previews.code_digest()}-text-quote-royal-futura.jpg")
    assert cached.is_file()
    with Image.open(cached) as img:
        assert img.format == "JPEG" and max(img.size) <= 640
    before = cached.stat().st_mtime_ns
    client.get("/style-preview/text/quote/royal/futura.jpg")
    assert cached.stat().st_mtime_ns == before                                  # second request reuses the cache
    assert client.get("/style-preview/listing/frame/ocean/didot.jpg").status_code == 200
    for bad in ("text/nope/royal/futura", "text/quote/nope/futura", "text/quote/royal/nope", "video/quote/royal/futura",
                "text/frame/royal/futura", "listing/quote/royal/futura"):
        assert client.get(f"/style-preview/{bad}.jpg").status_code == 404


def test_previews_never_touch_the_queue_or_the_posters_folder(client, queue_file, isolated_project):
    queue_file.write([tip()])
    before = config.CONTENT_QUEUE_PATH.read_text()
    client.get("/style-preview/text/aurora/midnight/avenir.jpg")
    assert config.CONTENT_QUEUE_PATH.read_text() == before and not list(config.OUTPUT_DIR.glob("*.png"))


# ---------------------------------------------------------------- the result line and rotation badges

def test_the_result_line_states_what_is_shown_and_the_full_design_space(client, queue_file):
    queue_file.write([])
    html = client.get("/styles").get_data(as_text=True)
    body = re.sub(r"\s+", " ", html)
    assert (f"Showing {len(pg.TEXT_CARD_TEMPLATES)} layouts for tips, awareness and promotions in Swiss Orange "
           f"with Arial type. {len(pg.THEMES)} themes &times; {len(pg.FONT_PAIRS)} fonts to mix - "
           f"{len(pg.THEMES) * len(pg.FONT_PAIRS)} looks for this layout alone.") in body


def test_the_listing_count_is_used_for_listings(client, queue_file):
    queue_file.write([])
    body = re.sub(r"\s+", " ", client.get("/styles?kind=listing").get_data(as_text=True))
    assert f"Showing {len(pg.LISTING_TEMPLATES)} layouts for listings" in body


def style_cards(html):
    """{layout key: card html} for every card in the grid, from its preview image's own URL."""
    grid = html.split('<ul class="style-grid">', 1)[1].split("</ul>", 1)[0]
    parts = re.split(r'(?=<li class="style-card)', grid)
    found = {}
    for part in parts:
        match = re.search(r'/style-preview/\w+/(\w+)/', part)
        if match:
            found[match.group(1)] = part
    return found


def test_the_rotation_badge_marks_only_the_curated_combination_in_rotate_mode(client, queue_file):
    queue_file.write([])
    store.set_setting("poster_style", "rotate")
    html = client.get("/styles?theme=midnight&font=avenir").get_data(as_text=True)
    cards = style_cards(html)
    assert len(cards) == len(pg.TEXT_CARD_TEMPLATES)
    for key, card in cards.items():
        assert ("In the curated rotation" in card) == (key == "aurora"), key   # only (aurora, midnight, avenir) is one


def test_the_rotation_badge_is_absent_in_brand_mode_and_the_brand_default_shows_instead(client, queue_file):
    queue_file.write([])
    store.set_setting("poster_style", "brand")
    at_default = client.get("/styles").get_data(as_text=True)                 # orange / arial: the default
    cards = style_cards(at_default)
    assert "In the curated rotation" not in at_default
    for key, card in cards.items():
        assert ("The brand default" in card) == (key == pg.DEFAULT_TEMPLATE), key
    elsewhere = client.get("/styles?theme=midnight&font=avenir").get_data(as_text=True)
    assert "The brand default" not in elsewhere and "In the curated rotation" not in elsewhere


def test_the_gallery_page_itself_reads_and_writes_nothing(client, queue_file):
    queue_file.write([tip()])
    before = config.CONTENT_QUEUE_PATH.read_text()
    client.get("/styles")
    client.get("/styles?post=tip-1")
    assert config.CONTENT_QUEUE_PATH.read_text() == before and not list(config.OUTPUT_DIR.glob("*.png"))


# ---------------------------------------------------------------- applying a style to a post

def test_using_a_style_saves_it_and_redraws_the_poster_from_the_approved_copy(client, queue_file):
    queue_file.write([tip("t1", copy_override=APPROVED)])
    r = client.post("/queue/t1/style", data={"csrf_token": csrf(client), "template": "editorial", "theme": "sunset", "font": "didot"},
                    follow_redirects=True)
    saved = queue_file.read()[0]
    assert (saved["template"], saved["theme"], saved["font"]) == ("editorial", "sunset", "didot")
    assert saved["copy_override"] == APPROVED and saved["status"] == "pending"           # words untouched
    assert "Style applied: Editorial, Sunset Rose, Didot. The poster has been redrawn." in notices(r)[0]
    assert len(pg.renders_for("t1")) == 1 and r.request.path == "/queue/t1/design"


def test_using_a_style_on_a_post_without_copy_just_saves_it(client, queue_file):
    queue_file.write([tip("t1")])
    r = client.post("/queue/t1/style", data={"csrf_token": csrf(client), "template": "split", "theme": "lime", "font": "impact"},
                    follow_redirects=True)
    assert queue_file.read()[0]["template"] == "split" and not pg.renders_for("t1")
    assert "will be used when this post's poster is made" in notices(r)[0] and r.request.path == "/queue"


def test_styles_must_suit_the_kind_of_post(client, queue_file):
    queue_file.write([tip("t1"), {"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L"}])
    for item_id, template in (("t1", "frame"), ("l1", "quote")):                          # a layout for the other kind
        r = client.post(f"/queue/{item_id}/style", data={"csrf_token": csrf(client), "template": template, "theme": "orange", "font": "arial"},
                        follow_redirects=True)
        assert "isn't available for this kind of post" in notices(r)[0]
    assert "template" not in queue_file.read()[0]
    r = client.post("/queue/t1/style", data={"csrf_token": csrf(client), "template": "quote", "theme": "hacked", "font": "arial"},
                    follow_redirects=True)
    assert "isn't available" in notices(r)[0]


def test_applying_a_style_needs_the_security_token_and_a_real_post(client, queue_file):
    queue_file.write([tip("t1")])
    assert client.post("/queue/t1/style", data={"template": "quote", "theme": "orange", "font": "arial"}).status_code == 403
    r = client.post("/queue/nope/style", data={"csrf_token": csrf(client), "template": "quote", "theme": "orange", "font": "arial"},
                    follow_redirects=True)
    assert "not found" in notices(r)[0]
    assert client.post("/queue/..%2Fx/style", data={"csrf_token": csrf(client)}).status_code == 404


def test_a_style_render_failure_is_reported_without_losing_the_choice(client, queue_file, monkeypatch):
    queue_file.write([tip("t1", copy_override=APPROVED)])
    monkeypatch.setattr(pg, "generate_poster", lambda item, copy: (_ for _ in ()).throw(RuntimeError("Photo could not be read")))
    r = client.post("/queue/t1/style", data={"csrf_token": csrf(client), "template": "quote", "theme": "royal", "font": "arial"},
                    follow_redirects=True)
    assert queue_file.read()[0]["template"] == "quote" and "couldn't be redrawn: Photo could not be read" in notices(r)[0]


# ---------------------------------------------------------------- design page + settings

def test_design_page_preselects_the_style_the_post_is_really_drawn_with(client, queue_file, monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    queue_file.write([tip("tip-12")])
    expected = pg.style_for({"id": "tip-12", "type": "tip"})
    body = client.get("/queue/tip-12/design").get_data(as_text=True)
    for field, value in expected.items():
        assert re.search(rf'name="{field}" value="{value}" data-instant checked', body), field
    assert "Browse all styles" in body and 'href="/styles?post=tip-12"' in body


def test_design_page_lists_every_theme_and_font(client, queue_file):
    queue_file.write([tip("t1", copy_override=APPROVED)])
    body = client.get("/queue/t1/design").get_data(as_text=True)
    assert body.count('name="theme"') == len(pg.THEMES) and body.count('name="font"') == len(pg.FONT_PAIRS)
    assert body.count('name="template"') == len(pg.TEXT_CARD_TEMPLATES)


def test_saving_the_editor_pins_the_style_that_was_shown(client, queue_file, monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    queue_file.write([tip("tip-12", copy_override=APPROVED)])
    shown = pg.style_for({"id": "tip-12", "type": "tip"})
    client.post("/queue/tip-12/design", data={"csrf_token": csrf(client), "headline": "New", "caption": "c", "action": "update"})
    saved = queue_file.read()[0]
    assert {k: saved[k] for k in ("template", "theme", "font")} == shown           # a later setting change can't alter it


def test_invalid_design_choices_fall_back_to_the_current_style_not_a_hardcoded_default(client, queue_file, monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    queue_file.write([tip("tip-12")])
    shown = pg.style_for({"id": "tip-12", "type": "tip"})
    client.post("/queue/tip-12/design", data={"csrf_token": csrf(client), "template": "x", "theme": "x", "font": "x",
                                              "headline": "H", "action": "update"})
    assert {k: queue_file.read()[0][k] for k in ("template", "theme", "font")} == shown


def test_settings_page_offers_the_style_mode_and_saves_it(client, queue_file):
    body = client.get("/settings").get_data(as_text=True)
    assert 'id="poster-styles"' in body and 'name="mode" value="brand" checked' in body       # tests run in brand mode
    layouts = len(pg.TEXT_CARD_TEMPLATES) + len(pg.LISTING_TEMPLATES)
    assert f"There are {layouts} layouts, {len(pg.THEMES)} colour themes and {len(pg.FONT_PAIRS)} fonts" \
        in htmllib.unescape(body)
    r = client.post("/settings/poster-style", data={"csrf_token": csrf(client), "mode": "rotate"}, follow_redirects=True)
    assert "Saved: vary the look from post to post" in notices(r)[0]
    assert store.get_setting("poster_style") == "rotate" and pg.style_mode() == "rotate"
    assert 'name="mode" value="rotate" checked' in client.get("/settings").get_data(as_text=True)


def test_settings_style_mode_rejects_nonsense_and_needs_the_token(client, queue_file):
    r = client.post("/settings/poster-style", data={"csrf_token": csrf(client), "mode": "chaos"}, follow_redirects=True)
    assert "Choose one of the options" in notices(r)[0] and store.get_setting("poster_style") is None
    assert client.post("/settings/poster-style", data={"mode": "rotate"}).status_code == 403


def test_turning_on_variety_changes_what_an_unstyled_post_is_drawn_with(client, queue_file, isolated_project):
    ids = [f"tip-{i:02d}" for i in range(12)]
    queue_file.write([tip(i, copy_override=APPROVED) for i in ids])
    brand = {tuple(pg.style_for(i).values()) for i in queue_file.read()}
    assert brand == {("glass", "orange", "arial")}
    client.post("/settings/poster-style", data={"csrf_token": csrf(client), "mode": "rotate"})
    assert len({tuple(pg.style_for(i).values()) for i in queue_file.read()}) > 3


def test_content_generator_import_is_unaffected():
    assert content_generator.usable_override({"type": "tip", "copy_override": APPROVED}) == APPROVED
