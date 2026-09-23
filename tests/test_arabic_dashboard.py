"""Arabic posters in the dashboard: the poster editor, the Settings mode, bulk generation, and what actually posts."""
import html as htmllib
import re

import pytest

import arabic
import content_generator
import dashboard_app
import generate_posters
import poster_generator as pg
import run_cycle
import store

needs_font = pytest.mark.skipif(not arabic.available(), reason="no font with Arabic letters on this machine")

COPY = {"headline": "Get your deposit back", "body": "Document the condition on move-in.", "caption": "A caption.",
        "caption_ar": "تعليق.", "hashtags": ["ajman"], "headline_ar": "استرد مبلغ التأمين كاملًا",
        "body_ar": "وثّق حالة الشقة عند الانتقال."}
ENGLISH_ONLY = {k: v for k, v in COPY.items() if k not in ("headline_ar", "body_ar")}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, url, **data):
    return client.post(url, data={"csrf_token": csrf(client), **data})


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def page(client, path):
    return client.get(path).get_data(as_text=True)


def tip(item_id="t1", copy=COPY, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            **({"copy_override": copy} if copy else {}), **extra}


def form(**extra):
    return {"action": "update", "template": "classic", "theme": "orange", "font": "arial", "headline": "Get your deposit back",
            "body": "Document it.", "caption": "A caption.", "caption_ar": "تعليق.", "hashtags": "ajman",
            "headline_ar": COPY["headline_ar"], "body_ar": COPY["body_ar"], **extra}


def bright_right_edge(item_id):
    """How far right the near-white headline/body text reaches on the item's newest poster (a dark classic card)."""
    from PIL import Image
    path = pg.latest_renders()[item_id]
    with Image.open(path) as image:
        mask = image.convert("L").crop((0, 220, 1080, 900)).point(lambda p: 255 if p > 235 else 0)
        box = mask.getbbox()
    return box[0], box[2]


# ---------------------------------------------------------------- the poster editor

def test_the_editor_offers_the_language_and_the_arabic_text_for_text_posts_only(client, queue_file):
    queue_file.write([tip("t1"), {"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1",
                                  "location": "Ajman", "copy_override": COPY}])
    html = page(client, "/queue/t1/design")
    assert re.search(r'name="poster_language" value="en" data-instant checked', html) and 'name="poster_language" value="ar"' in html
    assert re.search(r'id="f-headline_ar" type="text" name="headline_ar" value="[^"]+" dir="rtl" lang="ar"', html)
    assert 'id="f-body_ar"' in html and "Headline in Arabic" in html
    listing = page(client, "/queue/l1/design")
    assert "poster_language" not in listing and "f-headline_ar" not in listing         # a listing has no Arabic poster


@needs_font
def test_choosing_arabic_narrows_the_layouts_and_hides_the_font_list(client, queue_file):
    queue_file.write([tip("t1", poster_language="ar")])
    html = page(client, "/queue/t1/design")
    layouts = re.findall(r'name="template" value="(\w+)"', html)
    assert sorted(layouts) == sorted(pg.ARABIC_TEMPLATES)
    assert 'name="font" value="arial" data-instant' not in html and '<input type="hidden" name="font"' in html
    assert "Arabic posters use the Glass, Classic and Bold layouts, and Arial for the text." in html
    assert re.search(r'name="poster_language" value="ar" data-instant checked', html)
    queue_file.write([tip("t1")])                                                       # an English post: every layout, and fonts
    english = page(client, "/queue/t1/design")
    assert len(re.findall(r'name="template" value="(\w+)"', english)) == len(pg.TEXT_CARD_TEMPLATES)
    assert 'name="font" value="arial" data-instant' in english


def test_arabic_asked_for_without_an_arabic_headline_says_so_and_stays_english(client, queue_file):
    queue_file.write([tip("t1", copy=ENGLISH_ONLY, poster_language="ar")])
    html = page(client, "/queue/t1/design")
    assert "This poster is drawn in English for now: There is no Arabic headline yet." in htmllib.unescape(html)
    assert len(re.findall(r'name="template" value="(\w+)"', html)) == len(pg.TEXT_CARD_TEMPLATES)   # all layouts still offered


@needs_font
def test_saving_with_arabic_draws_a_right_aligned_arabic_poster(client, queue_file):
    queue_file.write([tip("t1")])
    response = post(client, "/queue/t1/design", **form(poster_language="ar", template="classic"))
    assert response.status_code == 200
    saved = queue_file.read()[0]
    assert saved["poster_language"] == "ar" and saved["template"] == "classic"
    assert saved["copy_override"]["headline_ar"] == COPY["headline_ar"] and saved["copy_override"]["body_ar"] == COPY["body_ar"]
    left, right = bright_right_edge("t1")
    assert right > 990 and left > 100                                                                # right-aligned on the poster


@needs_font
def test_a_layout_that_cannot_be_arabic_is_swapped_for_one_that_can(client, queue_file):
    queue_file.write([tip("t1")])
    post(client, "/queue/t1/design", **form(poster_language="ar", template="editorial"))
    saved = queue_file.read()[0]
    assert saved["poster_language"] == "ar" and saved["template"] in pg.ARABIC_TEMPLATES          # editorial can't be Arabic


@needs_font
def test_the_arabic_poster_appears_in_the_preview_and_says_it_is_what_posts(client, queue_file):
    queue_file.write([tip("t1")])
    html = post(client, "/queue/t1/design", **form(poster_language="ar", template="classic")).get_data(as_text=True)
    assert 'This is exactly what will be posted.' in html and "Arabic posters use the Glass" in html
    assert re.search(r'name="poster_language" value="ar" data-instant checked', html)


@needs_font
def test_arabic_chosen_before_the_arabic_headline_exists_stays_english_until_it_does(client, queue_file):
    queue_file.write([tip("t1", copy=ENGLISH_ONLY)])
    response = post(client, "/queue/t1/design", **form(poster_language="ar", template="classic", headline_ar="", body_ar=""))
    assert "There is no Arabic headline yet." in htmllib.unescape(response.get_data(as_text=True))
    assert queue_file.read()[0]["poster_language"] == "ar"                                          # the choice is remembered
    left, _ = bright_right_edge("t1")
    assert left < 90                                                                                  # but the poster is English
    post(client, "/queue/t1/design", **form(poster_language="ar", template="classic"))                # now with a headline
    _, right = bright_right_edge("t1")
    assert right > 990


def test_a_made_up_language_is_ignored_and_a_listing_never_gets_one(client, queue_file):
    queue_file.write([tip("t1", poster_language="ar"),
                      {"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1", "location": "Ajman",
                       "copy_override": COPY}])
    post(client, "/queue/t1/design", **form(poster_language="klingon"))
    assert queue_file.read()[0]["poster_language"] == "ar"                                          # unchanged
    post(client, "/queue/l1/design", **form(poster_language="ar"))
    assert "poster_language" not in queue_file.read()[1]


def test_saving_other_fields_keeps_the_arabic_text(client, queue_file):
    queue_file.write([tip("t1")])
    post(client, "/queue/t1/design", **form(caption="A new caption."))
    override = queue_file.read()[0]["copy_override"]
    assert override["caption"] == "A new caption." and override["headline_ar"] == COPY["headline_ar"]


def test_regenerating_with_ai_brings_in_a_fresh_arabic_headline(client, queue_file, monkeypatch):
    queue_file.write([tip("t1")])
    fresh = {**COPY, "headline": "Fresh", "headline_ar": "عنوان جديد", "body_ar": "سطر جديد"}
    monkeypatch.setattr(content_generator, "generate_copy", lambda item: fresh)
    post(client, "/queue/t1/design", **form(action="regenerate_ai"))
    override = queue_file.read()[0]["copy_override"]
    assert override["headline_ar"] == "عنوان جديد" and override["headline"] == "Fresh"


def test_the_editor_page_is_still_valid_html_for_screen_readers(client, queue_file):
    queue_file.write([tip("t1", poster_language="ar")])
    html = page(client, "/queue/t1/design")
    for control in ("f-headline_ar", "f-body_ar"):
        assert f'<label for="{control}">' in html and html.count(f'id="{control}"') == 1
    assert html.count('dir="rtl" lang="ar"') >= 3                                                    # both new fields and the caption


# ---------------------------------------------------------------- Settings

def test_settings_offers_the_three_modes_with_english_chosen(client, queue_file):
    queue_file.write([])
    section = page(client, "/settings").split('id="poster-language-heading"', 1)[1].split("</section>", 1)[0]
    assert "Mix: alternate English and Arabic" in section and 'name="mode" value="en" checked' in section
    assert 'name="mode" value="ar" checked' not in section
    assert "listings stay English" in section and "Glass, Classic and Bold" in section


def test_changing_the_mode_keeps_posts_you_already_reviewed_as_they_are(client, queue_file):
    queue_file.write([
        tip("reviewed"),                                                       # has copy: reviewed, will be pinned to English
        tip("unreviewed", copy=None),                                          # no copy yet: follows the new mode
        tip("pinned", poster_language="ar"),                                   # already has its own choice
        {**tip("done"), "status": "posted"},                                   # already posted: left alone
        {"id": "l1", "type": "listing", "status": "pending", "title": "F", "price": "AED 1", "location": "Ajman", "copy_override": COPY},
    ])
    assert client.post("/settings/poster-language", data={"mode": "ar"}).status_code == 403
    post(client, "/settings/poster-language", mode="ar")
    items = {i["id"]: i for i in queue_file.read()}
    assert pg.language_mode() == "ar"
    assert items["reviewed"]["poster_language"] == "en" and items["pinned"]["poster_language"] == "ar"
    for untouched in ("unreviewed", "done", "l1"):
        assert "poster_language" not in items[untouched], untouched
    message = notices(client.get("/settings"))[0]
    assert message.startswith("Saved: new posters are drawn in arabic.") and "1 post you had already reviewed keeps the language it has now." in message


@needs_font
def test_a_pinned_post_keeps_its_language_whatever_the_setting_says_later(client, queue_file):
    queue_file.write([tip("t1")])
    post(client, "/settings/poster-language", mode="ar")                       # pins "en" on the reviewed post
    assert pg.language_for(queue_file.read()[0], COPY) == "en"
    post(client, "/settings/poster-language", mode="en")
    post(client, "/settings/poster-language", mode="mix")
    assert pg.language_for(queue_file.read()[0], COPY) == "en"                  # never flipped underneath the reviewer


def test_the_message_counts_several_pinned_posts(client, queue_file):
    queue_file.write([tip("a"), tip("b"), tip("c")])
    post(client, "/settings/poster-language", mode="mix")
    assert "3 posts you had already reviewed keep the language they have now." in notices(client.get("/settings"))[0]
    post(client, "/settings/poster-language", mode="en")
    assert "already reviewed" not in notices(client.get("/settings"))[0]         # nothing left to pin


def test_a_made_up_mode_is_refused(client, queue_file):
    queue_file.write([tip("a")])
    post(client, "/settings/poster-language", mode="klingon")
    assert pg.language_mode() == "en" and "Choose one of the options" in notices(client.get("/settings"))[0]
    assert "poster_language" not in queue_file.read()[0]


def test_settings_warns_when_no_arabic_font_exists(client, queue_file, monkeypatch):
    queue_file.write([])
    monkeypatch.setattr(arabic, "available", lambda: False)
    assert "No font with Arabic letters was found on this computer, so posters stay English." in page(client, "/settings")
    monkeypatch.setattr(arabic, "available", lambda: True)
    assert "No font with Arabic letters" not in page(client, "/settings")


def test_a_hand_edited_junk_setting_cannot_crash_the_editor_or_settings(client, queue_file):
    queue_file.write([tip("t1")])
    store.set_setting("poster_language", ["mix"])
    assert client.get("/queue/t1/design").status_code == 200 and client.get("/settings").status_code == 200


# ---------------------------------------------------------------- bulk generation and what posts

@needs_font
def test_bulk_generation_pins_the_language_it_drew_and_a_layout_that_suits_it(queue_file, monkeypatch):
    store.set_setting("poster_language", "ar")
    monkeypatch.setattr(content_generator, "generate_copy", lambda item: dict(COPY))
    monkeypatch.setattr("config.ANTHROPIC_API_KEY", "test-key", raising=False)
    queue_file.write([tip("t1", copy=None, template="editorial")])
    generate_posters.run(log=lambda m: None)
    saved = queue_file.read()[0]
    assert saved["poster_language"] == "ar" and saved["copy_override"]["headline_ar"] == COPY["headline_ar"]
    # The post keeps the layout it was given for English; its Arabic version is drawn with one that suits Arabic,
    # the same one every time (so reviewed = posted).
    assert saved["template"] == "editorial" and pg.style_for(saved, "ar")["template"] in pg.ARABIC_TEMPLATES
    assert pg.style_for(saved, "ar") == pg.style_for(saved, "ar")


def test_bulk_generation_pins_english_when_claude_gave_no_arabic_headline(queue_file, monkeypatch):
    store.set_setting("poster_language", "ar")
    monkeypatch.setattr(content_generator, "generate_copy", lambda item: dict(ENGLISH_ONLY))
    monkeypatch.setattr("config.ANTHROPIC_API_KEY", "test-key", raising=False)
    queue_file.write([tip("t1", copy=None)])
    generate_posters.run(log=lambda m: None)
    assert queue_file.read()[0]["poster_language"] == "en"


def test_bulk_generation_leaves_listings_alone(queue_file, monkeypatch):
    store.set_setting("poster_language", "ar")
    monkeypatch.setattr(content_generator, "generate_copy", lambda item: dict(COPY))
    monkeypatch.setattr("config.ANTHROPIC_API_KEY", "test-key", raising=False)
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "F", "price": "AED 1", "location": "Ajman",
                       "permit_number": "AJ-1", "permit_expires": "2999-01-01"}])
    generate_posters.run(log=lambda m: None)
    assert "poster_language" not in queue_file.read()[0]


@needs_font
def test_the_poster_that_actually_posts_is_the_arabic_one(queue_file):
    item = tip("t1", poster_language="ar", template="classic", theme="orange")
    queue_file.write([item])
    result = run_cycle.preview(item)                                            # the same call the scheduled post makes
    assert result["poster_path"].is_file()
    from PIL import Image
    with Image.open(result["poster_path"]) as image:
        box = image.convert("L").crop((0, 220, 1080, 900)).point(lambda p: 255 if p > 235 else 0).getbbox()
    assert box[2] > 990 and box[0] > 100


@needs_font
def test_an_english_post_still_posts_an_english_poster(queue_file):
    item = tip("t1", template="classic", theme="orange")
    result = run_cycle.preview(item)
    from PIL import Image
    with Image.open(result["poster_path"]) as image:
        box = image.convert("L").crop((0, 220, 1080, 900)).point(lambda p: 255 if p > 235 else 0).getbbox()
    assert box[0] < 90
