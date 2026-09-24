import os
import re
import zlib

import pytest
from PIL import Image, ImageFont, ImageStat

import config
import poster_designs
import poster_generator as pg
import store

TEXT_COPY = {"headline": "Five things people forget to check during a property viewing",
             "body": "A quick checklist so you are not surprised after you have already signed."}
NEW_TEXT = ["editorial", "quote", "blueprint", "split", "aurora"]
NEW_LISTING = ["frame", "band", "tiles"]
LISTING = {"id": "l", "type": "listing", "price": "AED 45,000/year", "location": "Al-Ammar bin Yasir St, Ajman",
           "bedrooms": 2, "bathrooms": 2, "highlights": ["Covered parking", "Sea view", "Central A/C"]}


def render(item, copy, template, theme="orange", font="arial"):
    return pg.render_poster_image(item, copy, {"template": template, "theme": theme, "font": font})


def luminance(rgb):
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2])


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# ---------------------------------------------------------------- the catalogue

def test_the_catalogue_is_bigger_and_everything_is_registered():
    assert set(NEW_TEXT) <= set(pg.TEXT_CARD_TEMPLATES) and set(NEW_TEXT) <= set(pg.TEXT_RENDERERS)
    assert set(NEW_LISTING) <= set(pg.LISTING_TEMPLATES) and set(NEW_LISTING) <= set(pg.LISTING_RENDERERS)
    assert len(pg.TEXT_CARD_TEMPLATES) == 20 and len(pg.LISTING_TEMPLATES) == 10 and len(pg.THEMES) == 20 and len(pg.FONT_PAIRS) == 13
    assert set(pg.TEXT_CARD_TEMPLATES) == set(pg.TEXT_RENDERERS) and set(pg.LISTING_TEMPLATES) == set(pg.LISTING_RENDERERS)


@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_every_theme_is_complete_and_its_button_text_is_readable(theme):
    t = pg.THEMES[theme]
    assert {"label", "accent", "accent_dark", "on_accent", "bg_top", "bg_bottom", "gradient"} <= set(t) and len(t["gradient"]) == 3
    assert contrast(t["on_accent"], t["accent"]) >= 3.0, "text on the accent colour must meet the large-text contrast minimum"


@pytest.mark.parametrize("template", NEW_TEXT)
@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_new_text_layouts_render_in_every_theme(template, theme):
    img = render({"id": "t", "type": "tip"}, TEXT_COPY, template, theme)
    assert img.size == config.POSTER_SIZE and img.mode == "RGB"


@pytest.mark.parametrize("template", NEW_LISTING)
@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_new_listing_layouts_render_in_every_theme_with_and_without_a_picture(template, theme):
    for extra in ({}, {"_photo_image": poster_designs.sample_photo(pg.THEMES[theme])}):
        img = render({**LISTING, **extra}, {"headline": "2 Bedroom apartment, Corniche Tower"}, template, theme)
        assert img.size == config.POSTER_SIZE


@pytest.mark.parametrize("template", NEW_TEXT)
def test_new_text_layouts_survive_absurd_and_empty_text(template):
    item = {"id": "t", "type": "promotion"}
    render(item, {"headline": "word " * 300, "body": "line " * 400}, template)
    render(item, {"headline": "", "body": ""}, template)
    render(item, {"headline": "https://example.com/" + "a" * 200}, template)      # one unbreakable word, no body key at all


@pytest.mark.parametrize("template", NEW_LISTING)
def test_new_listing_layouts_survive_missing_and_huge_facts(template):
    bare = {"id": "l", "type": "listing"}
    render(bare, {"headline": "Studio"}, template)
    render({**bare, "price": "AED 1"}, {"headline": ""}, template)
    huge = {**LISTING, "price": "AED 1,234,567,890 per year all inclusive", "location": "x " * 120,
            "highlights": ["a very long highlight " * 10] * 9}
    render(huge, {"headline": "y " * 200}, template)


def test_tiles_layout_adapts_to_however_many_facts_exist():
    for facts in ({}, {"price": "AED 1"}, {"price": "AED 1", "location": "Ajman"}, {"bedrooms": 3}, {"highlights": ["Pool"]}):
        render({"id": "l", "type": "listing", **facts}, {"headline": "Villa"}, "tiles")


# ---------------------------------------------------------------- legibility across themes

@pytest.mark.parametrize("template", ["quote", "aurora", "blueprint"])
@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_white_text_layouts_are_dark_enough_behind_the_words_on_every_theme(template, theme):
    """Render with no text, then measure the area where the words will go."""
    img = render({"id": "t", "type": "tip"}, {"headline": "", "body": ""}, template, theme)
    zone = img.crop((100, 190, 980, 850)).convert("L").resize((40, 40))
    assert ImageStat.Stat(zone).mean[0] <= 125, f"{template}/{theme}: too bright behind white text"


@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_paper_layouts_are_light_and_their_ink_is_dark(theme):
    t = pg.THEMES[theme]
    paper, ink = poster_designs.paper_for(t), poster_designs.ink_for(t)
    assert luminance(paper) > 0.85 and contrast(ink, paper) >= 7


def test_darken_to_only_acts_when_the_area_is_too_bright():
    bright = Image.new("RGB", (100, 100), (250, 250, 250))
    darker = poster_designs.darken_to(bright, (0, 0, 100, 100), target=100)
    assert ImageStat.Stat(darker.convert("L")).mean[0] < 160
    dark = Image.new("RGB", (100, 100), (20, 20, 20))
    assert poster_designs.darken_to(dark, (0, 0, 100, 100), target=100) is dark


def test_frame_header_switches_colour_on_light_gradients():
    dark_theme = render(LISTING, {"headline": "H"}, "frame", "midnight")
    light_theme = render(LISTING, {"headline": "H"}, "frame", "royal")
    def header_extremes(img):
        return img.crop((70, 44, 1000, 84)).convert("L").getextrema()
    assert header_extremes(dark_theme)[1] > 235          # white letters on a dark gradient
    assert header_extremes(light_theme)[0] < 90          # dark letters on the light violet one


def test_fit_helpers_prefer_one_line_and_never_truncate_silently():
    draw = pg.ImageDraw.Draw(Image.new("RGB", (10, 10)))
    path = pg.FONT_PAIRS["arial"]["bold"]
    font, lines = poster_designs.fit_prefer_one_line(draw, "2 Bed · 2 Bath", path, 44, 26, 22, 300, 80)
    assert lines == ["2 Bed · 2 Bath"]
    font, lines = poster_designs.fit_prefer_one_line(draw, "Al-Ammar bin Yasir St, Ajman", path, 44, 26, 22, 268, 88)
    assert " ".join(lines) == "Al-Ammar bin Yasir St, Ajman" and len(lines) == 2      # two whole lines, not one with an ellipsis


# ---------------------------------------------------------------- fonts

def test_font_search_understands_collections_and_fallbacks(tmp_path):
    assert pg._first_existing(["/no/such/a.ttf", ("/no/such/b.ttc", ("Bold",))]) == ""
    real = tmp_path / "real.ttf"
    real.write_bytes(b"x")
    assert pg._first_existing(["/no/such.ttf", str(real)]) == str(real)


@pytest.mark.skipif(not os.path.exists("/System/Library/Fonts/Supplemental/Futura.ttc"), reason="macOS fonts only")
def test_collection_faces_are_picked_by_style_name():
    bold, regular = pg.FONT_PAIRS["futura"]["bold"], pg.FONT_PAIRS["futura"]["regular"]
    assert bold.endswith(".ttc#2") and regular.endswith(".ttc#0")
    assert pg._font(bold, 30).getname() == ("Futura", "Bold") and pg._font(regular, 30).getname()[1] == "Medium"
    assert pg.FONT_PAIRS["didot"]["regular"].split("#")[0].endswith("Baskerville.ttc")   # legible text face for thin Didot


def test_a_bad_collection_index_falls_back_instead_of_crashing():
    assert isinstance(pg._font("/no/such/file.ttc#7", 24), ImageFont.FreeTypeFont)


@pytest.mark.parametrize("font", list(pg.FONT_PAIRS))
def test_every_font_pair_draws_text(font):
    img = render({"id": "t", "type": "tip"}, TEXT_COPY, "editorial", "orange", font)
    assert img.getextrema()  # rendered without raising


# ---------------------------------------------------------------- style rotation

def test_every_rotation_entry_is_valid():
    for rotation, templates in ((pg.TEXT_ROTATION, pg.TEXT_CARD_TEMPLATES), (pg.LISTING_ROTATION, pg.LISTING_TEMPLATES)):
        assert len(rotation) >= 6
        for template, theme, font in rotation:
            assert template in templates and theme in pg.THEMES and font in pg.FONT_PAIRS


def test_brand_mode_uses_the_defaults_and_rotate_mode_varies(monkeypatch):
    item = {"id": "tip-9", "type": "tip"}
    assert pg.style_for(item) == {"template": "glass", "theme": "orange", "font": "arial"}      # conftest: brand mode
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    seen = {tuple(pg.style_for({"id": f"tip-{i}", "type": "tip"}).values()) for i in range(200)}
    assert seen == set(pg.TEXT_ROTATION)                                                        # every curated look gets used
    seen_listing = {tuple(pg.style_for({"id": f"l-{i}", "type": "listing"}).values()) for i in range(200)}
    assert seen_listing == set(pg.LISTING_ROTATION)


def test_rotation_is_stable_per_post_so_the_preview_is_what_posts(monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    item = {"id": "tip-12", "type": "tip"}
    first = pg.style_for(item)
    assert all(pg.style_for(item) == first for _ in range(5))
    expected = pg.TEXT_ROTATION[zlib.crc32(b"tip-12") % len(pg.TEXT_ROTATION)]
    assert tuple(first.values()) == expected


def test_a_style_saved_on_the_post_always_wins_field_by_field(monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    rotated = pg.style_for({"id": "a", "type": "tip"})
    picked = pg.style_for({"id": "a", "type": "tip", "template": "quote"})
    assert picked["template"] == "quote" and picked["theme"] == rotated["theme"] and picked["font"] == rotated["font"]
    assert pg.style_for({"id": "a", "type": "tip", "template": "quote", "theme": "lime", "font": "impact"}) == \
        {"template": "quote", "theme": "lime", "font": "impact"}


def test_invalid_or_wrong_kind_saved_styles_fall_back(monkeypatch):
    assert pg.style_for({"id": "a", "type": "tip", "template": "frame", "theme": "nope", "font": "nope"}) == \
        {"template": "glass", "theme": "orange", "font": "arial"}          # 'frame' is a listing layout, not valid for a tip
    assert pg.style_for({"id": "l", "type": "listing", "template": "quote"})["template"] == "glass"


def test_dashboard_choice_beats_the_env_default_and_survives_restarts(monkeypatch):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    assert pg.style_mode() == "rotate"
    store.set_setting("poster_style", "brand")
    assert pg.style_mode() == "brand" and pg.style_for({"id": "x", "type": "tip"})["template"] == "glass"
    store.set_setting("poster_style", "nonsense")
    assert pg.style_mode() == "rotate"                                      # garbage falls back to a valid mode


def test_generate_poster_uses_the_style_of_the_post(monkeypatch, isolated_project):
    monkeypatch.setattr(config, "POSTER_STYLE_DEFAULT", "rotate")
    item = {"id": "tip-5", "type": "tip", "template": "quote", "theme": "sunset", "font": "baskerville"}
    path = pg.generate_poster(item, TEXT_COPY)
    with Image.open(path) as saved:
        expected = render(item, TEXT_COPY, "quote", "sunset", "baskerville")
        assert saved.size == expected.size
        assert ImageStat.Stat(saved.convert("L")).mean[0] == pytest.approx(ImageStat.Stat(expected.convert("L")).mean[0], abs=0.6)


def test_the_gallery_picture_is_only_ever_used_when_explicitly_supplied(isolated_project):
    photo = poster_designs.sample_photo(pg.THEMES["orange"])
    assert photo.size == (pg.W, pg.H - 150)
    plain = render({**LISTING}, {"headline": "H"}, "band")
    with_photo = render({**LISTING, "_photo_image": photo}, {"headline": "H"}, "band")
    assert plain.tobytes() != with_photo.tobytes()
    assert "_photo_image" not in store.load_queue().__repr__()              # never persisted anywhere


# ---------------------------------------------------------------- settings storage

def test_settings_round_trip_and_bad_files(isolated_project):
    assert store.get_setting("poster_style", "dflt") == "dflt"
    store.set_setting("poster_style", "brand")
    store.set_setting("other", 3)
    assert store.get_setting("poster_style") == "brand" and store.get_setting("other") == 3
    config.SETTINGS_PATH.write_text("{not json")
    assert store.get_setting("poster_style", "safe") == "safe"              # a corrupt file never breaks rendering
    config.SETTINGS_PATH.write_text("[1, 2]")
    assert store.get_setting("poster_style", "safe") == "safe"
    store.set_setting("poster_style", "rotate")                              # and the next save repairs it
    assert re.search(r'"poster_style": "rotate"', config.SETTINGS_PATH.read_text())


def test_look_for_is_exactly_what_the_poster_is_drawn_with(monkeypatch):
    store.set_setting("poster_style", "rotate")
    item = {"id": "tip-42", "type": "tip", "font": "georgia"}
    copy = {"headline": "Hello", "body": "Body"}
    look = pg.look_for(item, copy)
    assert look == {**pg.style_for(item, "en"), "language": "en"} and look["font"] == "georgia"
    drawn = {}
    monkeypatch.setitem(pg.TEXT_RENDERERS, look["template"],
                        lambda item, copy, eyebrow, theme, fonts: drawn.update(theme=theme, fonts=fonts) or
                        Image.new("RGB", (4, 4)))
    pg.render_poster_image(item, copy)
    assert drawn["theme"] is pg.THEMES[look["theme"]] and drawn["fonts"] is pg.FONT_PAIRS[look["font"]]
