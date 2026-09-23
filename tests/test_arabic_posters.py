"""Arabic on posters: shaping, right-aligned drawing, the language rules, and falling back to English safely."""
import os
import time

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFont

import arabic
import content_generator
import poster_generator as pg
import store

needs_font = pytest.mark.skipif(not arabic.available(), reason="no font with Arabic letters on this machine")

HEADLINE_AR = "استرد مبلغ التأمين كاملًا عند نهاية الإيجار"
BODY_AR = "وثّق حالة الشقة عند الانتقال، واتفق على المعاينة النهائية كتابةً."
COPY = {"headline": "Get your security deposit back in full", "body": "Document the condition on move-in.",
        "headline_ar": HEADLINE_AR, "body_ar": BODY_AR}


def tip(item_id="tip-1", **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": "Deposits", "template": "classic", "theme": "orange",
            **extra}


def poster(item, copy=COPY):
    return pg.render_poster_image(item, copy).convert("RGB")


def bright_extent(image, box, threshold=235):
    """(left, right) of the near-white pixels (the headline and body text on a dark card) inside `box`."""
    mask = image.crop(box).convert("L").point(lambda p: 255 if p > threshold else 0)
    found = mask.getbbox()
    return (box[0] + found[0], box[0] + found[2]) if found else None


# ---------------------------------------------------------------- shaping

def test_arabic_is_recognised_and_other_text_is_left_alone():
    assert arabic.has_arabic("مرحبا") and arabic.has_arabic("AED 40,000 سنويًا") and not arabic.has_arabic("Hello 123")
    assert not arabic.has_arabic("") and not arabic.has_arabic(None)
    for plain in ("AED 40,000", "+971 55 187 2442", "", "swissproperties.ae"):
        assert arabic.shape(plain) == plain                                        # never reordered or altered


def test_shaping_joins_the_letters_and_puts_the_line_in_visual_order():
    text = "مرحبا"
    shaped = arabic.shape(text)
    assert shaped != text and all("ﹰ" <= ch <= "﻿" for ch in shaped)   # joined presentation forms
    assert shaped == arabic.shape(text)                                           # stable (and cached)
    assert arabic.shape("شقة") != arabic.shape("شقة ")                            # spaces are kept


def test_a_line_that_mixes_arabic_with_latin_and_digits_keeps_the_latin_readable():
    shaped = arabic.shape("شقة AED 40,000")
    assert "AED 40,000" in shaped                                                  # the Latin run stays in reading order


@needs_font
def test_the_font_finder_only_returns_fonts_that_really_have_arabic():
    paths = arabic.font_paths()
    assert set(paths) == {"bold", "regular"} and all(arabic.covers_arabic(p) for p in paths.values())
    assert arabic.available() is True
    assert arabic.covers_arabic("/no/such/font.ttf") is False


@needs_font
def test_a_latin_only_font_is_rejected():
    latin_only = "/System/Library/Fonts/Supplemental/Georgia.ttf"
    if not os.path.exists(latin_only):
        pytest.skip("Georgia is not installed here")
    assert arabic.covers_arabic(latin_only) is False


@needs_font
def test_the_arabic_draw_shapes_what_it_measures_and_what_it_draws():
    font = ImageFont.truetype(arabic.font_paths()["regular"], 40)
    canvas = Image.new("RGB", (900, 120), "black")
    draw = arabic.ArabicDraw(canvas)
    plain = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    text = "مرحبا بكم في عجمان"
    assert draw.rtl is True and getattr(plain, "rtl", False) is False
    assert draw.textlength(text, font=font) == plain.textlength(arabic.shape(text), font=font)
    assert draw.textlength("AED 40,000", font=font) == plain.textlength("AED 40,000", font=font)
    draw.text((20, 20), text, font=font, fill="white")
    assert canvas.getbbox() is not None


# ---------------------------------------------------------------- the language rules

def test_the_language_comes_from_the_post_then_the_setting(monkeypatch):
    item = tip()
    assert pg.language_choice(item) == "en"                                       # the default: English
    store.set_setting("poster_language", "ar")
    assert pg.language_choice(item) == "ar" and pg.language_choice({**item, "poster_language": "en"}) == "en"
    store.set_setting("poster_language", "en")
    assert pg.language_choice({**item, "poster_language": "ar"}) == "ar"           # a post's own choice always wins


def test_junk_values_never_crash_and_fall_back_to_english():
    for junk in (["ar"], {"x": 1}, 5, None, "klingon"):
        store.set_setting("poster_language", junk)
        assert pg.language_mode() == "en" and pg.language_choice(tip()) == "en"
    assert pg.language_choice({**tip(), "poster_language": ["ar"]}) == "en" and pg.language_choice({**tip(), "poster_language": "xx"}) == "en"


def test_mix_alternates_by_post_the_same_way_every_time():
    store.set_setting("poster_language", "mix")
    picks = {n: pg.language_choice(tip(f"tip-{n}")) for n in range(200)}
    assert {"en", "ar"} == set(picks.values()) and 60 < sum(v == "ar" for v in picks.values()) < 140   # roughly half each
    assert picks == {n: pg.language_choice(tip(f"tip-{n}")) for n in range(200)}                       # deterministic


@needs_font
def test_arabic_is_used_only_when_asked_for_and_possible():
    asked = tip(poster_language="ar")
    assert pg.language_for(asked, COPY) == "ar" and pg.arabic_problem(asked, COPY) is None
    assert pg.language_for(tip(), COPY) == "en"                                               # not asked for
    no_headline = {**COPY, "headline_ar": "  "}
    assert pg.language_for(asked, no_headline) == "en" and pg.arabic_problem(asked, no_headline) == "There is no Arabic headline yet."
    assert pg.language_for(asked, {k: v for k, v in COPY.items() if k != "headline_ar"}) == "en"
    listing = {"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 1", "location": "Ajman",
               "poster_language": "ar"}
    assert pg.language_for(listing, COPY) == "en" and "listings stay English" in pg.arabic_problem(listing, COPY)
    for kind in ("tip", "awareness", "promotion"):
        assert pg.language_for({**asked, "type": kind}, COPY) == "ar"


def test_no_arabic_font_means_english_not_a_crash(monkeypatch):
    monkeypatch.setattr(arabic, "font_paths", lambda: None)
    asked = tip(poster_language="ar")
    assert pg.language_for(asked, COPY) == "en" and "No font with Arabic letters" in pg.arabic_problem(asked, COPY)
    assert poster(asked).size == (1080, 1080)


@needs_font
def test_arabic_posters_use_only_the_layouts_that_can_be_right_to_left():
    assert set(pg.ARABIC_TEMPLATES) <= set(pg.TEXT_CARD_TEMPLATES)
    for saved in ("editorial", "quote", "blueprint", "split", "aurora", "nonsense"):
        assert pg.style_for(tip(template=saved), "ar")["template"] in pg.ARABIC_TEMPLATES
        assert pg.style_for(tip(template=saved), "en")["template"] == (saved if saved in pg.TEXT_CARD_TEMPLATES else "glass")
    for saved in pg.ARABIC_TEMPLATES:
        assert pg.style_for(tip(template=saved), "ar")["template"] == saved                    # a fitting choice is kept
    store.set_setting("poster_style", "rotate")
    for n in range(60):                                                                       # the rotation is filtered too
        assert pg.style_for({"id": f"t{n}", "type": "tip"}, "ar")["template"] in pg.ARABIC_TEMPLATES


# ---------------------------------------------------------------- drawing

@needs_font
def test_an_arabic_poster_is_a_different_picture_and_right_aligned():
    english, arabic_poster = poster(tip()), poster(tip(poster_language="ar"))
    assert arabic_poster.size == english.size == (1080, 1080)
    assert ImageChops.difference(english, arabic_poster).getbbox() is not None
    text_box = (0, 220, 1080, 900)                                                            # the headline and body area
    left_en, right_en = bright_extent(english, text_box)
    left_ar, right_ar = bright_extent(arabic_poster, text_box)
    assert left_en < 90                                                                        # English hugs the left margin (60)
    assert right_ar > 990 and left_ar > 120                                                    # Arabic hugs the right margin (1020)
    assert right_ar <= 1080 - 40                                                               # and stays inside it


@needs_font
def test_the_eyebrow_label_follows_the_reading_direction():
    def eyebrow_extent(image):
        """Left and right edge of the accent-coloured label (Swiss orange, 255/69/0) in the strip above the headline."""
        strip = image.crop((0, 80, 1080, 140))
        xs = [x for x in range(strip.width) for y in range(0, strip.height, 2)
              if (px := strip.getpixel((x, y)))[0] > 230 and px[1] < 120 and px[2] < 60]
        return min(xs), max(xs)

    left_en, right_en = eyebrow_extent(poster(tip()))
    left_ar, right_ar = eyebrow_extent(poster(tip(poster_language="ar")))
    assert left_en < 90 and right_en < 500                                                    # "PROPERTY TIP" starts at the left margin
    assert right_ar > 990 and left_ar > 600                                                   # the Arabic label ends at the right margin


@needs_font
@pytest.mark.parametrize("template", pg.ARABIC_TEMPLATES)
@pytest.mark.parametrize("theme", ["orange", "navy_gold", "emerald", "midnight"])
def test_every_arabic_layout_and_theme_draws_text_inside_the_margins(template, theme):
    image = poster(tip(poster_language="ar", template=template, theme=theme))
    assert image.size == (1080, 1080) and ImageChops.difference(image, poster(tip(template=template, theme=theme))).getbbox()
    footer = image.crop((0, 930, 1080, 1080))
    assert footer.getbbox() is not None


@needs_font
@pytest.mark.parametrize("weight, text", [("bold", HEADLINE_AR), ("regular", BODY_AR), ("bold", "شقة بغرفتين AED 40,000 سنويًا")])
def test_every_shaped_character_has_a_real_glyph_so_no_empty_boxes_are_drawn(weight, text):
    font = ImageFont.truetype(arabic.font_paths()[weight], 40)
    missing = arabic._glyph(font, "\U0010ffff")                                                # what a missing glyph looks like
    absent = [ch for ch in arabic.shape(text) if not ch.isspace() and arabic._glyph(font, ch) == missing]
    assert absent == [], f"these characters would draw as boxes: {absent}"


@needs_font
def test_arabic_falls_back_to_the_english_poster_when_it_cannot_be_drawn():
    baseline = poster(tip(poster_language="en"))
    assert ImageChops.difference(baseline, poster(tip(poster_language="ar"), {**COPY, "headline_ar": ""})).getbbox() is None
    listing = {"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 40,000/year", "location": "Ajman",
               "template": "glass", "theme": "orange"}
    english_listing = poster(listing)
    assert ImageChops.difference(english_listing, poster({**listing, "poster_language": "ar"})).getbbox() is None


@needs_font
def test_the_style_gallery_always_draws_english():
    style = {"template": "glass", "theme": "orange", "font": "arial"}
    item = tip(poster_language="ar")
    assert ImageChops.difference(pg.render_poster_image(item, COPY, style).convert("RGB"),
                                 pg.render_poster_image(tip(), COPY, style).convert("RGB")).getbbox() is None


@needs_font
def test_the_permit_line_in_the_footer_is_arabic_on_an_arabic_poster():
    item = {"id": "p1", "type": "promotion", "status": "pending", "title": "Offer", "template": "classic", "theme": "orange",
            "permit_number": "AJ-1234"}
    plain, printed = poster({**item, "permit_number": None}, COPY), poster(item, COPY)
    arabic_plain = poster({**item, "permit_number": None, "poster_language": "ar"}, COPY)
    arabic_printed = poster({**item, "poster_language": "ar"}, COPY)
    for base, with_permit in ((plain, printed), (arabic_plain, arabic_printed)):
        box = ImageChops.difference(base.crop((0, 930, 1080, 1080)), with_permit.crop((0, 930, 1080, 1080))).getbbox()
        assert box is not None and box[3] > 100                                                # the extra line sits low in the strip
    assert ImageChops.difference(printed, arabic_printed).getbbox() is not None               # different text in each language


@needs_font
def test_right_to_left_state_never_leaks_into_the_next_poster(monkeypatch):
    baseline = poster(tip())
    poster(tip(poster_language="ar"))
    assert pg._rtl.get() is False and ImageChops.difference(baseline, poster(tip())).getbbox() is None

    def boom(item, copy, eyebrow, theme, fonts):
        raise RuntimeError("draw failed")

    monkeypatch.setitem(pg.TEXT_RENDERERS, "classic", boom)
    with pytest.raises(RuntimeError):
        poster(tip(poster_language="ar"))
    assert pg._rtl.get() is False and pg._permit_line.get() == ""


@needs_font
def test_absurdly_long_arabic_text_still_fits_the_poster_quickly():
    huge = {**COPY, "headline_ar": "كلمة طويلة جدا " * 200, "body_ar": "نص " * 500}
    start = time.perf_counter()
    image = poster(tip(poster_language="ar", template="glass"), huge)
    assert time.perf_counter() - start < 6 and image.size == (1080, 1080)
    left, right = bright_extent(image, (0, 200, 1080, 900), 225) or (None, None)
    assert left is None or (left >= 40 and right <= 1040)                                      # nothing spills past the margins


@needs_font
def test_arabic_text_with_latin_words_and_numbers_draws():
    mixed = {**COPY, "headline_ar": "شقة بغرفتين في الراشدية بسعر AED 40,000 سنويًا", "body_ar": "اتصل على +971 55 187 2442"}
    assert poster(tip(poster_language="ar"), mixed).size == (1080, 1080)


# ---------------------------------------------------------------- the copy Claude writes

def test_the_prompt_asks_for_the_arabic_poster_text():
    prompt = content_generator.SYSTEM_PROMPT
    assert '"headline_ar"' in prompt and '"body_ar"' in prompt and "<=70" in prompt.split("headline_ar:", 1)[1][:200]


def test_arabic_poster_text_is_optional_cleaned_and_capped():
    base = {"headline": "H", "body": "B", "caption": "C", "caption_ar": "", "hashtags": []}
    item = {"type": "tip", "topic": "t"}
    old_reply = content_generator._validate(item, dict(base))
    assert old_reply["headline_ar"] == "" and old_reply["body_ar"] == ""                      # older replies still work
    full = content_generator._validate(item, {**base, "headline_ar": "  " + "ا" * 300, "body_ar": "ب " * 400})
    assert len(full["headline_ar"]) <= content_generator.MAX_HEADLINE_CHARS and len(full["body_ar"]) <= content_generator.MAX_BODY_CHARS
    assert content_generator._validate(item, {**base, "headline_ar": None, "body_ar": None})["headline_ar"] == ""


@pytest.mark.parametrize("bad", ["خصم 20٪ على الإيجار", "خصم 20% على الإيجار", "سعر 5000 درهم", "عرض AED 500"])
def test_invented_figures_in_the_arabic_poster_text_are_caught_too(bad):
    base = {"headline": "H", "body": "B", "caption": "C", "caption_ar": "", "hashtags": []}
    with pytest.raises(ValueError, match="figures that are not in the provided facts"):
        content_generator._validate({"type": "tip", "topic": "t"}, {**base, "headline_ar": bad})
    with pytest.raises(ValueError, match="figures that are not in the provided facts"):
        content_generator._validate({"type": "tip", "topic": "t"}, {**base, "body_ar": bad})


def test_a_structural_number_in_the_arabic_headline_is_fine():
    base = {"headline": "H", "body": "B", "caption": "C", "caption_ar": "", "hashtags": []}
    assert content_generator._validate({"type": "tip", "topic": "t"}, {**base, "headline_ar": "٥ أشياء تفحصها قبل التوقيع"})["headline_ar"]
