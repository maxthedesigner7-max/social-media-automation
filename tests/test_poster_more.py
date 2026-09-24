"""The second batch of poster layouts (poster_more.py), the drawn artwork (poster_art.py), and the new themes/fonts."""
import pytest
from PIL import Image, ImageDraw

import config
import poster_art as art
import poster_generator as pg
import poster_more

NEW_TEXT = ("statement", "checklist", "steps", "skyline", "arch", "swiss", "icon", "glow")
NEW_LISTING = ("ribbon", "split", "gallery", "round")
NEW_THEMES = ("sand", "teal", "rose", "burgundy", "sage", "cobalt", "copper", "slate", "saffron", "forest")
NEW_FONTS = ("optima", "palatino", "charter", "condensed")

TIP = {"id": "t1", "type": "tip"}
COPY = {"headline": "Get your security deposit back in full",
        "body": "Document the condition on move-in, report issues early and agree the move-out inspection in writing."}
LISTING = {"id": "l1", "type": "listing", "price": "45000/year", "location": "Al Rashidiya, Ajman", "bedrooms": 1,
           "bathrooms": 1, "highlights": ["covered parking", "swimming pool"]}


def draw(item, copy, template, theme="orange", font="arial"):
    return pg.render_poster_image(item, copy, {"template": template, "theme": theme, "font": font})


def photo(root, name, color, size=(600, 400)):
    root.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(root / name, "JPEG")
    return f"content/photos/{name}"


# ---------------------------------------------------------------- registration

def test_every_new_layout_theme_and_font_is_registered():
    assert set(NEW_TEXT) <= set(pg.TEXT_CARD_TEMPLATES) and set(NEW_TEXT) <= set(pg.TEXT_RENDERERS)
    assert set(NEW_LISTING) <= set(pg.LISTING_TEMPLATES) and set(NEW_LISTING) <= set(pg.LISTING_RENDERERS)
    assert set(NEW_THEMES) <= set(pg.THEMES) and len(pg.THEMES) == 20
    for font in NEW_FONTS:
        assert pg.FONT_PAIRS[font]["bold"] and pg.FONT_PAIRS[font]["regular"], font


def test_the_new_text_layouts_are_english_only_so_an_arabic_post_keeps_to_the_three_that_support_it():
    assert not set(NEW_TEXT) & set(pg.ARABIC_TEMPLATES)
    for template in NEW_TEXT:
        assert pg.style_for({"id": "a", "type": "tip", "template": template}, "ar")["template"] in pg.ARABIC_TEMPLATES


@pytest.mark.parametrize("template", NEW_TEXT)
def test_a_new_text_layout_draws_a_full_size_poster_that_is_not_blank(template):
    image = draw(TIP, COPY, template)
    assert image.size == config.POSTER_SIZE and len(set(image.convert("L").resize((40, 40)).getdata())) > 8


@pytest.mark.parametrize("template", NEW_LISTING)
def test_a_new_listing_layout_draws_with_and_without_a_photo(template, isolated_project):
    assert draw(LISTING, {"headline": "Studio in Ajman"}, template).size == config.POSTER_SIZE
    cover = photo(isolated_project / "content" / "photos", "a.jpg", (30, 120, 200))
    assert draw({**LISTING, "photos": [cover]}, {"headline": "Studio in Ajman"}, template).size == config.POSTER_SIZE


@pytest.mark.parametrize("template", NEW_TEXT)
def test_very_long_and_very_short_text_fits_every_new_text_layout(template):
    long_copy = {"headline": "Everything a tenant should know about renewing a tenancy contract in Ajman this year",
                 "body": "Ask about the notice period, the rent cap, who pays for maintenance, how the security deposit "
                         "is returned, and what happens if you leave before the contract ends. " * 2}
    short_copy = {"headline": "Ask", "body": ""}
    for copy in (long_copy, short_copy):
        assert draw(TIP, copy, template).size == config.POSTER_SIZE


# ---------------------------------------------------------------- the checklist reads the body as points

@pytest.mark.parametrize("body, expected", [
    ("Document the condition on move-in, report issues early and agree the move-out inspection in writing.",
     ["Document the condition on move-in", "Report issues early", "Agree the move-out inspection in writing"]),
    ("Check the contract. Ask about fees. Keep every receipt.",
     ["Check the contract", "Ask about fees", "Keep every receipt"]),
    ("Photos, questions and viewing times sorted in one chat, without long back-and-forth calls.",
     ["Photos", "Questions and viewing times sorted in one chat", "Without long back-and-forth calls"]),
    ("Rent is AED 45,000, paid in four cheques.", ["Rent is AED 45,000", "Paid in four cheques"]),   # 45,000 stays whole
])
def test_the_body_becomes_a_list_of_points(body, expected):
    assert poster_more.points_from(body) == expected


@pytest.mark.parametrize("body", ["", "   ", "Just one short sentence with nothing to list."])
def test_text_that_is_not_a_list_is_not_forced_into_one(body):
    assert len(poster_more.points_from(body)) < 2


def test_a_checklist_without_a_list_still_draws_and_shows_the_words_as_a_paragraph():
    image = draw(TIP, {"headline": "Ask early", "body": "One short sentence with nothing to list."}, "checklist")
    assert image.size == config.POSTER_SIZE


# ---------------------------------------------------------------- icons

@pytest.mark.parametrize("headline, icon", [
    ("Get your security deposit back in full", "banknote"),
    ("Chiller-free vs non-chiller-free: what's the difference?", "snow"),
    ("Documents to have ready before you rent in Ajman", "document"),
    ("How to spot a well-run building at a viewing", "magnifier"),
    ("WhatsApp is making property viewings faster", "chat"),
    ("Why tenants value professionally managed buildings", "building"),
    ("Moving to another emirate? What to know first", "key"),
])
def test_the_icon_follows_what_the_post_is_about(headline, icon):
    assert art.icon_for(headline) == icon


def test_a_headline_that_matches_nothing_gets_the_house_or_the_default_you_ask_for():
    assert art.icon_for("Lorem ipsum") == "house" and art.icon_for("Lorem ipsum", default="") == ""


@pytest.mark.parametrize("name", art.ICON_NAMES)
def test_every_icon_draws_something_inside_its_square_in_the_colour_asked_for(name):
    layer = art.icon_layer(name, 96, (10, 200, 30))
    assert layer.size == (96, 96) and layer.getbbox() is not None
    assert {px[:3] for px in layer.getdata() if px[3] == 255} == {(10, 200, 30)}


def test_the_skyline_and_lattice_are_deterministic_and_transparent_where_empty():
    first = art.skyline_layer(400, 200, ((9, 9, 9), (20, 20, 20), (30, 30, 30)), (255, 255, 0, 255))
    again = art.skyline_layer(400, 200, ((9, 9, 9), (20, 20, 20), (30, 30, 30)), (255, 255, 0, 255))
    assert list(first.getdata()) == list(again.getdata()) and first.getpixel((200, 0))[3] in (0, 255)
    assert art.lattice_layer((300, 300), (255, 255, 255, 40)).getbbox() is not None


# ---------------------------------------------------------------- the gallery layout uses the extra photos

def test_gallery_shows_the_second_and_third_photo_when_the_listing_has_them(isolated_project):
    folder = isolated_project / "content" / "photos"
    photos = [photo(folder, "cover.jpg", (200, 30, 30)), photo(folder, "b.jpg", (30, 200, 30)),
              photo(folder, "c.jpg", (30, 30, 200))]
    image = draw({**LISTING, "photos": photos}, {"headline": "Studio in Ajman"}, "gallery").convert("RGB")
    assert image.getpixel((300, 300))[0] > 150                                # the big cover photo (red)
    assert image.getpixel((870, 150))[1] > 150                                # first small photo (green)
    assert image.getpixel((870, 450))[2] > 150                                # second small photo (blue)


def test_gallery_with_one_photo_shows_the_price_and_rooms_instead_of_repeating_it(isolated_project):
    cover = photo(isolated_project / "content" / "photos", "cover.jpg", (200, 30, 30))
    plain = draw({**LISTING, "photos": [cover]}, {"headline": "Studio in Ajman"}, "gallery").convert("RGB")
    accent = pg.THEMES["orange"]["accent"]
    assert plain.getpixel((870, 100)) == accent                               # the price tile


# ---------------------------------------------------------------- themes

def luminance(rgb):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])


@pytest.mark.parametrize("theme", NEW_THEMES)
def test_a_new_theme_has_every_key_and_text_on_its_accent_is_readable(theme):
    t = pg.THEMES[theme]
    assert {"label", "accent", "accent_dark", "on_accent", "bg_top", "bg_bottom", "gradient"} <= set(t)
    assert len(t["gradient"]) == 3 and all(len(c) == 3 for c in (*t["gradient"], t["accent"], t["on_accent"]))
    a, b = luminance(t["accent"]), luminance(t["on_accent"])
    assert (max(a, b) + 0.05) / (min(a, b) + 0.05) >= 4.5


@pytest.mark.parametrize("theme", NEW_THEMES)
def test_every_new_theme_draws_the_statement_and_the_arch(theme):
    for template in ("statement", "arch"):
        assert draw(TIP, COPY, template, theme).size == config.POSTER_SIZE


@pytest.mark.parametrize("font", NEW_FONTS)
def test_every_new_font_draws_text(font):
    image = draw(TIP, COPY, "editorial", font=font).convert("L")
    assert ImageDraw.Draw(image) and len(set(image.resize((60, 60)).getdata())) > 6
