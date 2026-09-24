"""The poster editor's visual picker: this post drawn in every layout, theme and font, and the ready-made looks."""
import io
import re

import pytest
from PIL import Image

import arabic
import config
import content_generator
import dashboard_app
import look_previews
import poster_generator as pg

needs_font = pytest.mark.skipif(not arabic.available(), reason="no font with Arabic letters on this machine")

COPY = {"headline": "Get your security deposit back in full", "body": "Document the condition on move-in.",
        "caption": "A caption.", "caption_ar": "تعليق.", "hashtags": ["ajman"],
        "headline_ar": "استرد مبلغ التأمين كاملًا", "body_ar": "وثّق حالة الشقة."}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


@pytest.fixture(autouse=True)
def no_claude(monkeypatch):
    """Nothing in the picker may ask Claude for anything."""
    def refuse(*args, **kwargs):
        raise AssertionError("the picker must not call Claude")
    monkeypatch.setattr(content_generator, "generate_copy", refuse)


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def tip(item_id="t1", copy=COPY, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            **({"copy_override": copy} if copy else {}), **extra}


def page(client, path="/queue/t1/design"):
    return client.get(path).get_data(as_text=True)


def jpeg(response):
    assert response.status_code == 200 and response.mimetype == "image/jpeg"
    return Image.open(io.BytesIO(response.data))


# ---------------------------------------------------------------- the pictures

def test_a_look_thumbnail_is_this_post_drawn_small(client, queue_file):
    queue_file.write([tip()])
    image = jpeg(client.get("/queue/t1/look/statement/teal/arial.jpg"))
    assert image.format == "JPEG" and image.size == (look_previews.THUMB, look_previews.THUMB)
    r, g, b = image.convert("RGB").getpixel((30, 200))                      # the Statement field is the theme's teal
    assert g > r + 60 and b > r + 40


def test_a_thumbnail_is_drawn_once_and_then_kept(client, queue_file, monkeypatch):
    queue_file.write([tip()])
    drawn = []
    real = pg.render_poster_image
    monkeypatch.setattr(pg, "render_poster_image", lambda *a, **k: drawn.append(1) or real(*a, **k))
    first = client.get("/queue/t1/look/glass/orange/arial.jpg").data
    second = client.get("/queue/t1/look/glass/orange/arial.jpg").data
    assert first == second and len(drawn) == 1
    assert len(list(look_previews.folder().glob("*.jpg"))) == 1


def test_a_changed_headline_gets_a_new_picture_not_the_old_one(client, queue_file):
    queue_file.write([tip()])
    before = client.get("/queue/t1/look/quote/sunset/georgia.jpg").data
    queue_file.write([tip(copy={**COPY, "headline": "Ask about the notice period"})])
    after = client.get("/queue/t1/look/quote/sunset/georgia.jpg").data
    assert before != after and len(list(look_previews.folder().glob("*.jpg"))) == 2


def test_the_look_of_the_post_itself_is_what_the_thumbnail_shows(client, queue_file, isolated_project):
    """A thumbnail is the real poster in that look, only smaller."""
    item = tip(template="bold", theme="emerald", font="arial")
    queue_file.write([item])
    big = pg.render_poster_image(item, COPY)
    small = jpeg(client.get("/queue/t1/look/bold/emerald/arial.jpg")).convert("RGB")
    reference = big.convert("RGB").resize(small.size)
    assert abs(small.getpixel((10, 10))[1] - reference.getpixel((10, 10))[1]) < 24          # the same emerald field


@pytest.mark.parametrize("path", [
    "/queue/t1/look/nope/orange/arial.jpg", "/queue/t1/look/glass/nope/arial.jpg", "/queue/t1/look/glass/orange/nope.jpg",
    "/queue/zzz/look/glass/orange/arial.jpg", "/queue/%3Cscript%3E/look/glass/orange/arial.jpg",
    "/queue/t1/font/nope.jpg", "/queue/zzz/font/arial.jpg",
])
def test_a_look_that_does_not_exist_is_a_404_and_draws_nothing(client, queue_file, path):
    queue_file.write([tip()])
    assert client.get(path).status_code == 404
    assert not look_previews.folder().exists() or not list(look_previews.folder().glob("*.jpg"))


def test_a_post_with_no_headline_has_nothing_to_draw(client, queue_file):
    queue_file.write([tip(copy={"headline": "", "body": ""})])
    assert client.get("/queue/t1/look/glass/orange/arial.jpg").status_code == 404


def test_drawing_thumbnails_never_touches_the_queue_or_the_posted_log(client, queue_file):
    queue_file.write([tip()])
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    for layout in ("glass", "classic", "arch", "checklist"):
        client.get(f"/queue/t1/look/{layout}/orange/arial.jpg")
    client.get("/queue/t1/font/optima.jpg")
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before and not config.POSTED_LOG_PATH.exists()


def test_a_font_sample_is_the_posts_own_words_in_that_typeface(client, queue_file):
    queue_file.write([tip()])
    a, b = jpeg(client.get("/queue/t1/font/arial.jpg")), jpeg(client.get("/queue/t1/font/didot.jpg"))
    assert a.size == look_previews.FONT_SAMPLE_SIZE and list(a.getdata()) != list(b.getdata())


def test_changing_the_drawing_code_invalidates_every_kept_picture(client, queue_file, monkeypatch):
    queue_file.write([tip()])
    client.get("/queue/t1/look/glass/orange/arial.jpg")
    client.get("/queue/t1/font/arial.jpg")
    assert len(list(look_previews.folder().glob("*.jpg"))) == 2
    monkeypatch.setattr(look_previews, "code_stamp", lambda: [1, 2, 3])          # a layout was edited
    client.get("/queue/t1/look/glass/orange/arial.jpg")
    client.get("/queue/t1/font/arial.jpg")
    assert len(list(look_previews.folder().glob("*.jpg"))) == 4                   # both were drawn again, not reused


def test_old_thumbnails_are_cleared_away_when_there_are_too_many(client, queue_file, monkeypatch):
    queue_file.write([tip()])
    monkeypatch.setattr(look_previews, "MAX_KEPT", 3)
    for layout in ("glass", "classic", "bold", "editorial", "quote"):
        client.get(f"/queue/t1/look/{layout}/orange/arial.jpg")
    assert len(list(look_previews.folder().glob("*.jpg"))) == 3


def test_a_listing_thumbnail_uses_the_listings_photo_and_changes_when_the_photo_does(client, queue_file, isolated_project):
    photos = isolated_project / "content" / "photos"
    photos.mkdir(parents=True)
    Image.new("RGB", (600, 400), (200, 30, 30)).save(photos / "a.jpg", "JPEG")
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 45,000",
                       "location": "Ajman", "photos": ["content/photos/a.jpg"], "copy_override": {"headline": "Studio"}}])
    red = jpeg(client.get("/queue/l1/look/ribbon/orange/arial.jpg")).convert("RGB")
    assert red.getpixel((240, 60))[0] > 120 and red.getpixel((240, 60))[2] < 90
    Image.new("RGB", (600, 400), (30, 30, 200)).save(photos / "a.jpg", "JPEG")
    blue = jpeg(client.get("/queue/l1/look/ribbon/orange/arial.jpg")).convert("RGB")
    assert blue.getpixel((240, 60))[2] > 120


@needs_font
def test_an_arabic_post_is_drawn_in_arabic_and_only_offers_the_layouts_that_support_it(client, queue_file):
    queue_file.write([tip(poster_language="ar")])
    assert jpeg(client.get("/queue/t1/look/classic/orange/arial.jpg")).size[0] == look_previews.THUMB
    assert client.get("/queue/t1/look/statement/orange/arial.jpg").status_code == 404      # English-only layout


# ---------------------------------------------------------------- the editor page

def test_the_editor_shows_a_picture_for_every_layout_and_theme_and_a_sample_for_every_font(client, queue_file):
    queue_file.write([tip()])
    html = page(client)
    for layout in pg.TEXT_CARD_TEMPLATES:
        assert f'name="template" value="{layout}"' in html and f"/queue/t1/look/{layout}/orange/arial.jpg" in html
    for theme in pg.THEMES:
        assert f'name="theme" value="{theme}"' in html and f"/queue/t1/look/glass/{theme}/arial.jpg" in html
    for font in pg.FONT_PAIRS:
        assert f'name="font" value="{font}"' in html and f"/queue/t1/font/{font}.jpg" in html
    assert len(re.findall(r'name="template" value="(\w+)"', html)) == len(pg.TEXT_CARD_TEMPLATES)


def test_the_pictures_follow_the_posts_current_theme_and_font(client, queue_file):
    queue_file.write([tip(template="bold", theme="royal", font="georgia")])
    html = page(client)
    assert "/queue/t1/look/quote/royal/georgia.jpg" in html and "/queue/t1/look/bold/emerald/georgia.jpg" in html
    assert 'name="theme" value="royal" data-instant checked' in html


def test_every_picture_is_decorative_and_every_choice_still_has_its_name_in_words(client, queue_file):
    queue_file.write([tip()])
    html = page(client)
    for match in re.finditer(r"<img [^>]*/queue/t1/(?:look|font)/[^>]*>", html):
        assert 'alt=""' in match.group(0) and 'loading="lazy"' in match.group(0)
    assert re.search(r'<span class="look-name">Editorial</span>', html) and "Swiss Orange" in html
    assert "<legend class=\"label\">Layout</legend>" in html                      # the group keeps its label


def test_without_a_headline_the_editor_falls_back_to_the_plain_buttons(client, queue_file):
    queue_file.write([tip(copy={"headline": "", "body": ""})])
    html = client.get("/queue/t1/design", headers={"Sec-Fetch-Site": "cross-site"}).get_data(as_text=True)
    assert "/look/" not in html and 'class="pill"' in html and 'name="template" value="glass"' in html


def test_the_ready_made_looks_are_listed_with_the_current_one_marked(client, queue_file):
    queue_file.write([tip(template="glass", theme="orange", font="arial")])
    html = page(client)
    assert html.count('data-look-pick') == len(pg.looks_for("tip"))      # the photo looks wait for a photo library
    current = re.findall(r'class="look-pick is-current" name="look" value="([\w-]+)"', html)
    assert current == ["swiss-orange"] and "(the current look)" in html


def test_choosing_a_ready_made_look_sets_layout_colour_and_font_and_keeps_the_typed_text(client, queue_file):
    queue_file.write([tip(template="glass", theme="orange", font="arial")])
    data = {"csrf_token": csrf(client), "action": "update", "look": "desert-luxe", "template": "glass", "theme": "orange",
            "font": "arial", "headline": "My own typed headline", "body": "Body.", "caption": "Kept caption.",
            "caption_ar": "", "hashtags": "a", "headline_ar": "", "body_ar": ""}
    response = client.post("/queue/t1/design", data=data)
    assert response.status_code == 200
    saved = queue_file.read()[0]
    assert (saved["template"], saved["theme"], saved["font"]) == ("arch", "sand", "optima")
    assert saved["copy_override"]["headline"] == "My own typed headline" and saved["copy_override"]["caption"] == "Kept caption."
    assert pg.latest_renders()["t1"].is_file()


def test_an_unknown_look_changes_nothing_about_the_style(client, queue_file):
    queue_file.write([tip(template="bold", theme="royal", font="georgia")])
    data = {"csrf_token": csrf(client), "action": "update", "look": "no-such-look", "template": "bold", "theme": "royal",
            "font": "georgia", "headline": "H", "body": "b", "caption": "c", "caption_ar": "", "hashtags": "",
            "headline_ar": "", "body_ar": ""}
    client.post("/queue/t1/design", data=data)
    saved = queue_file.read()[0]
    assert (saved["template"], saved["theme"], saved["font"]) == ("bold", "royal", "georgia")


def test_a_look_needs_the_csrf_token_like_every_other_change(client, queue_file):
    queue_file.write([tip()])
    assert client.post("/queue/t1/design", data={"look": "desert-luxe"}).status_code == 403


@needs_font
def test_an_arabic_post_only_gets_the_looks_whose_layout_supports_arabic(client, queue_file):
    queue_file.write([tip(poster_language="ar")])
    html = page(client)
    offered = re.findall(r'name="look" value="([\w-]+)"', html)
    allowed = {look["key"] for look in pg.TEXT_LOOKS if look["template"] in pg.ARABIC_TEMPLATES
               and not look.get("photo")}                                    # (no photo library in this test)
    assert offered and set(offered) == allowed
    data = {"csrf_token": csrf(client), "action": "update", "look": "desert-luxe", "poster_language": "ar",
            "template": "classic", "theme": "orange", "font": "arial", "headline": "H", "body": "b", "caption": "c",
            "caption_ar": "x", "hashtags": "", "headline_ar": "عنوان", "body_ar": "نص"}
    client.post("/queue/t1/design", data=data)
    assert queue_file.read()[0]["template"] in pg.ARABIC_TEMPLATES                     # the arch look is English-only


def test_a_listing_is_offered_the_listing_looks_and_layouts(client, queue_file):
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1",
                       "location": "Ajman", "copy_override": {"headline": "Studio", "caption": "c"}}])
    html = page(client, "/queue/l1/design")
    assert html.count("data-look-pick") == len(pg.LISTING_LOOKS)
    assert all(f'name="template" value="{k}"' in html for k in pg.LISTING_TEMPLATES)
    assert 'name="template" value="statement"' not in html


# ---------------------------------------------------------------- the looks themselves

def test_every_ready_made_look_is_valid_and_named_once():
    for looks, layouts in ((pg.TEXT_LOOKS, pg.TEXT_CARD_TEMPLATES), (pg.LISTING_LOOKS, pg.LISTING_TEMPLATES)):
        keys = [look["key"] for look in looks]
        assert len(keys) == len(set(keys)) and len({look["name"] for look in looks}) == len(looks)
        for look in looks:
            assert look["template"] in layouts and look["theme"] in pg.THEMES and look["font"] in pg.FONT_PAIRS, look
            assert re.fullmatch(r"[a-z0-9-]+", look["key"])
    assert pg.TEXT_LOOKS[0]["template"] == pg.DEFAULT_TEMPLATE and pg.LISTING_LOOKS[0]["template"] == pg.DEFAULT_TEMPLATE


def test_the_looks_for_a_kind_of_post_in_a_language():
    assert pg.looks_for("tip", "en") == [look for look in pg.TEXT_LOOKS if not look.get("photo")]
    assert pg.looks_for("listing", "ar") == pg.LISTING_LOOKS
    assert all(look["template"] in pg.ARABIC_TEMPLATES for look in pg.looks_for("awareness", "ar"))
    assert pg.look_by_key("tip", "desert-luxe")["template"] == "arch" and pg.look_by_key("tip", "desert-luxe", "ar") is None
    assert pg.look_by_key("tip", None) is None and pg.look_by_key("listing", "desert-luxe") is None


def test_every_ready_made_look_draws_a_full_size_poster():
    item, listing = {"id": "t", "type": "tip"}, {"id": "l", "type": "listing", "price": "AED 1", "location": "Ajman"}
    for look in pg.TEXT_LOOKS:
        assert pg.render_poster_image(item, COPY, look).size == config.POSTER_SIZE
    for look in pg.LISTING_LOOKS:
        assert pg.render_poster_image(listing, {"headline": "Studio"}, look).size == config.POSTER_SIZE
