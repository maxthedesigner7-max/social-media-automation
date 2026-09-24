import pytest
from PIL import Image, ImageDraw

import config
import poster_generator as pg

COPY = {"headline": "Three things to check before signing a rental contract in Ajman", "body": "A quick checklist so you are not surprised."}
LISTING = {"id": "l1", "type": "listing", "price": "AED 45,000/year", "location": "Al Rashidiya, Ajman",
           "bedrooms": 2, "bathrooms": 2, "highlights": ["Covered parking", "Near the Corniche"]}


def make_photo(root, name="p.jpg", size=(300, 200), orientation=None):
    root.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (30, 120, 200))
    ImageDraw.Draw(img).rectangle([0, 0, size[0] // 3, size[1] // 3], fill=(255, 0, 0))   # marks the top-left corner
    path = root / name
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        img.save(path, "JPEG", exif=exif)
    else:
        img.save(path, "JPEG")
    return path


@pytest.mark.parametrize("template", list(pg.TEXT_CARD_TEMPLATES))
@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_every_text_card_template_and_theme_renders(template, theme):
    path = pg.generate_poster({"id": "t", "type": "tip", "template": template, "theme": theme}, COPY)
    with Image.open(path) as img:
        assert img.size == config.POSTER_SIZE


@pytest.mark.parametrize("template", list(pg.LISTING_TEMPLATES))
@pytest.mark.parametrize("font", list(pg.FONT_PAIRS))
def test_every_listing_template_and_font_renders_with_and_without_a_photo(template, font, isolated_project):
    make_photo(isolated_project / "content" / "photos")
    for extra in ({}, {"photos": ["content/photos/p.jpg"]}):
        item = {**LISTING, "template": template, "font": font, **extra}
        with Image.open(pg.generate_poster(item, {"headline": "2BHK Apartment in Al Rashidiya"})) as img:
            assert img.size == config.POSTER_SIZE


def test_unknown_template_theme_and_font_fall_back_to_defaults():
    item = {"id": "t", "type": "tip", "template": "nope", "theme": "nope", "font": "nope"}
    assert pg.generate_poster(item, COPY).is_file()


def test_absurdly_long_text_still_renders_and_ends_in_an_ellipsis_instead_of_vanishing():
    img = Image.new("RGB", (10, 10))
    draw = ImageDraw.Draw(img)
    path = pg.FONT_PAIRS["arial"]["bold"]
    font, lines = pg.fit_text(draw, "word " * 200, path, 56, 38, 900, 5)
    assert len(lines) == 5 and lines[-1].endswith("…") and font.size == 38
    assert all(draw.textlength(line, font=font) <= 900 for line in lines)
    assert pg.generate_poster({"id": "t", "type": "tip"}, {"headline": "word " * 200, "body": "line " * 300}).is_file()


def test_fit_text_shrinks_before_it_truncates():
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    path = pg.FONT_PAIRS["arial"]["bold"]
    text = "Modern two bedroom apartment close to the Ajman Corniche with covered parking"
    font, lines = pg.fit_text(draw, text, path, 56, 28, 700, 2)
    assert " ".join(lines) == text and font.size < 56          # nothing lost, just smaller


def test_a_single_overlong_word_is_broken_rather_than_overflowing():
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = pg._font(pg.FONT_PAIRS["arial"]["regular"], 30)
    lines = pg.wrap_text(draw, "https://example.com/" + "a" * 120, font, 400)
    assert len(lines) > 1 and all(draw.textlength(line, font=font) <= 400 for line in lines)


def test_empty_text_gives_no_lines():
    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    _, lines = pg.fit_text(draw, "", pg.FONT_PAIRS["arial"]["bold"], 40, 20, 500, 3)
    assert lines == []


def test_phone_photos_are_rotated_upright(isolated_project):
    # EXIF orientation 6 = "rotate 90 degrees clockwise to display": a 300x200 landscape file is really a 200x300 portrait.
    path = make_photo(isolated_project / "content" / "photos", size=(300, 200), orientation=6)
    upright = pg._open_photo(path)
    assert upright.size == (200, 300)
    r, g, b = upright.getpixel((190, 10))          # the red marker started top-left, so after a 90deg CW turn it is top-right
    assert r > 200 and g < 60


def test_unreadable_photo_gives_a_clear_error(isolated_project):
    bad = isolated_project / "content" / "photos" / "bad.jpg"
    bad.parent.mkdir(parents=True)
    bad.write_text("not an image")
    with pytest.raises(RuntimeError, match="could not be read"):
        pg._open_photo(bad)


def test_missing_configured_photo_warns_and_uses_placeholder(capsys):
    item = {**LISTING, "photos": ["content/photos/gone.jpg"]}
    assert pg.generate_poster(item, {"headline": "H"}).is_file()
    assert "not found" in capsys.readouterr().err


def test_no_photo_at_all_is_silent(capsys):
    pg.generate_poster(LISTING, {"headline": "H"})
    assert capsys.readouterr().err == ""


def test_old_renders_are_pruned_per_item_without_touching_lookalike_ids(isolated_project):
    config.OUTPUT_DIR.mkdir(parents=True)
    for i in range(8):
        (config.OUTPUT_DIR / f"20260101-1200{i:02d}_tip-1.png").write_bytes(b"x")
    other = config.OUTPUT_DIR / "20260101-120000_x_tip-1.png"   # a different item whose id merely ends the same way
    other.write_bytes(b"x")
    pg.generate_poster({"id": "tip-1", "type": "tip"}, COPY)
    assert len(pg.renders_for("tip-1")) == config.POSTERS_KEPT_PER_ITEM
    assert other.exists()
    assert pg.renders_for("x_tip-1") == [other]


def test_font_resolution_always_yields_a_usable_font():
    assert pg._font("", 20).size == 20                                  # nothing found -> Pillow built-in
    assert pg._font("/no/such/font.ttf", 20).size == 20
    for pair in pg.FONT_PAIRS.values():
        assert pg._font(pair["bold"], 30).size == 30


def test_readable_on_light_darkens_pale_accents_only():
    assert pg.readable_on_light((255, 69, 0)) == (255, 69, 0)
    assert max(pg.readable_on_light((229, 231, 235))) < 100


def _extremes(img, box):
    lum = img.crop(box).convert("L")
    return lum.getextrema()


@pytest.mark.parametrize("shade,expect_light_text", [((10, 10, 14), True), ((250, 250, 250), False)])
def test_listing_glass_text_stays_readable_on_dark_and_light_photos(shade, expect_light_text, isolated_project):
    photos = isolated_project / "content" / "photos"
    photos.mkdir(parents=True)
    Image.new("RGB", (400, 400), shade).save(photos / "p.jpg")
    item = {**LISTING, "template": "glass", "photos": ["content/photos/p.jpg"]}
    with Image.open(pg.generate_poster(item, {"headline": "Spacious 2 bedroom apartment"})) as img:
        # The title row of the panel: text pixels must be far from the panel background in the right direction.
        low, high = _extremes(img, (70, 700, 700, 745))
        if expect_light_text:
            assert high > 235          # near-white letters on the dark panel
        else:
            assert low < 70            # near-black letters on the light panel


def test_dark_glass_theme_switches_to_light_text():
    dark = pg.generate_poster({"id": "d", "type": "tip", "theme": "navy_gold"}, COPY)
    with Image.open(dark) as img:
        low, high = _extremes(img, (98, 250, 1000, 850))       # the panel's text area
        assert high > 235
    canvas = Image.new("RGB", (200, 200), (20, 20, 30))
    assert pg.panel_palette(canvas, (0, 0, 200, 200), pg.THEMES["orange"])["dark"] is True
    assert pg.panel_palette(Image.new("RGB", (200, 200), (240, 240, 240)), (0, 0, 200, 200), pg.THEMES["orange"])["dark"] is False


# ---------------------------------------------------------------- readable text: balanced lines, whole words, contrast

def probe():
    return ImageDraw.Draw(Image.new("RGB", (1, 1)))


def font_path():
    return pg.FONT_PAIRS["arial"]["bold"]


def test_balanced_lines_leave_no_lone_word_on_the_last_line():
    draw, font = probe(), pg._font(font_path(), 88)
    text = "Get your security deposit back in full"
    widows = 0
    for width in range(500, 900, 10):                       # widths where plain wrapping strands a single word
        greedy = pg.wrap_text(draw, text, font, width)
        if len(greedy) < 2 or len(greedy[-1].split()) != 1:
            continue
        widows += 1
        balanced = pg.balance_lines(draw, text, font, width, greedy)
        assert len(balanced) == len(greedy) and " ".join(balanced) == text
        assert len(balanced[-1].split()) >= 2, (width, balanced)
        assert max(draw.textlength(line, font=font) for line in balanced) <= width
    assert widows, "the widths tried never produced a lone last word, so this test proves nothing"


def test_balancing_never_narrows_the_lines_below_the_longest_word():
    draw, font = probe(), pg._font(font_path(), 88)
    text = "Chiller-free vs non-chiller-free: what's the difference?"
    lines = pg.balance_lines(draw, text, font, 884, pg.wrap_text(draw, text, font, 884))
    assert "non-chiller-free:" in lines and " ".join(lines) == text          # not "non-chiller-fr" + "ee:"


def test_a_word_is_shrunk_to_fit_before_it_is_ever_split():
    draw = probe()
    font, lines = pg.fit_text(draw, "45000/year", font_path(), 78, 34, 340, 2)
    assert lines == ["45000/year"] and font.size < 78 and draw.textlength("45000/year", font=font) <= 340
    _, forced = pg.fit_text(draw, "45000/year", font_path(), 60, 60, 200, 2)   # only at the minimum size
    assert len(forced) == 2 and "".join(forced) == "45000/year"


def test_a_short_headline_is_balanced_across_its_lines():
    font, lines = pg.fit_text(probe(), "Get your security deposit back in full", font_path(), 88, 50, 884, 5, balance=True)
    assert " ".join(lines) == "Get your security deposit back in full" and len(lines) == 2
    assert abs(len(lines[0]) - len(lines[1])) <= 8


def test_arabic_text_starts_larger_than_latin_text():
    latin, arabic = probe(), probe()
    arabic.rtl = True
    fonts = pg.FONT_PAIRS["arial"]
    args = ("Headline here", "Body text here", fonts, 884, 600, (88, 50, 5), (42, 30, 5), 24)
    assert pg.layout_text_block(arabic, *args)["head_font"].size > pg.layout_text_block(latin, *args)["head_font"].size


def test_highlights_start_with_a_capital_and_are_otherwise_untouched():
    assert pg._sentence_case("swimming pool") == "Swimming pool"
    assert pg._sentence_case("  Near the Corniche") == "Near the Corniche" and pg._sentence_case("") == ""
    assert pg._sentence_case("24/7 security") == "24/7 security"


def _luminance(rgb):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])


@pytest.mark.parametrize("theme", list(pg.THEMES))
def test_text_on_the_glass_panel_keeps_a_readable_contrast_in_every_theme(theme):
    """The panel is measured with no text on it, at the lightest and darkest few percent of what lies behind the text
    (a frosted panel is uneven, and one text colour has to work over all of it)."""
    box = (56, 150, pg.W - 56, pg.H - 150 - 40)
    blank = pg.render_poster_image({"id": "c", "type": "tip"}, {"headline": " ", "body": ""},
                                   {"template": "glass", "theme": theme, "font": "arial"})
    colors = pg.panel_palette(blank, box, pg.THEMES[theme])
    shades = sorted(_luminance(px) for px in blank.crop(box).resize((64, 64)).get_flattened_data()) \
        if hasattr(Image.Image, "get_flattened_data") else sorted(_luminance(px) for px in blank.crop(box).resize((64, 64)).getdata())
    darkest, lightest = shades[len(shades) // 20], shades[-len(shades) // 20]
    for name in ("head", "body"):
        text = _luminance(colors[name])
        worst = min((max(text, edge) + 0.05) / (min(text, edge) + 0.05) for edge in (darkest, lightest))
        assert worst >= 4.5, (theme, name, round(worst, 2))
