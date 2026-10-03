"""More poster layouts, second batch. Like poster_designs.py, each layout registers itself in the registries the
dashboard lists, ends in the shared contact footer, fits its text (shrinking before it truncates) and works with
every colour theme and font.

Text posts (tips, awareness, promotions):
    statement  huge upper-case headline on a full-colour field, in a frame
    checklist  the body turned into ticked rows                     (dark)
    steps      the body turned into numbered steps                  (light)
    skyline    a dusk city skyline, headline in the sky, body on the ground
    arch       an arched window over a lattice, centred text
    swiss      International Typographic Style: asymmetric, a big circle, one column of small text
    icon       a line icon picked from what the post is about, then the words
    glow       a soft light behind centred words on dark
Listings:
    ribbon     corner ribbon, price pill and title over the photo
    split      photo on one side, details and a price block on the other
    gallery    one big photo and two small ones (or, with one photo, price and room tiles)
    round      the photo in a circle with rings, price pill on its edge

Everything is English-only for now (the right-to-left layouts are listed in poster_generator.ARABIC_TEMPLATES).
"""
from __future__ import annotations

import re

from PIL import Image, ImageDraw

import config
import poster_art as art
import poster_generator as pg
from poster_designs import (
    AREA_H,
    _photo_or_placeholder,
    block_lines,
    darken_to,
    draw_tracked,
    drop_shadow,
    ink_for,
    mix,
    overlay,
    paint_lines,
    paper_for,
    rounded_layer,
    scrim,
    tracked_width,
)
from poster_generator import (
    H,
    W,
    _font,
    _meta_line,
    _open_photo,
    _sentence_case,
    _spec_line,
    diagonal_gradient,
    draw_footer_bar,
    fit_text,
    layout_text_block,
    line_pitch,
    soft_blur,
    vertical_gradient,
)

WHITE = (255, 255, 255)


# ---------------------------------------------------------------------------- helpers

def _is_light(color) -> bool:
    return 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2] > 150


def _pill(canvas, draw, label: str, font, x: int, y: int, fill, text_color, tracking: int = 5, pad: int = 28,
          height: int = 54):
    """A rounded label with letter-spaced text; returns its right edge."""
    width = int(tracked_width(draw, label, font, tracking) + pad * 2)
    draw.rounded_rectangle([x, y, x + width, y + height], radius=height // 2, fill=fill)
    draw_tracked(draw, x + pad, y + (height - font.size) // 2 - 2, label, font, text_color, tracking)
    return x + width


def _glow(size, box, color, alpha: int, blur: int = 110) -> Image.Image:
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse(box, fill=(*color[:3], alpha))
    return soft_blur(layer, blur)


def _paste_icon(canvas: Image.Image, name: str, size: int, color, x: int, y: int, stroke: float = 7.0) -> None:
    layer = art.icon_layer(name, size, color, stroke)
    canvas.paste(layer, (x, y), layer)


_SPLIT = re.compile(r"(?<=[.!?])\s+|,\s+")


def points_from(body: str) -> list[str]:
    """A supporting sentence as list items: the sentences, then the comma-separated parts, and in a list ("a, b and
    c") the last "and". Fewer than two items means the text isn't a list, and callers show it as a paragraph."""
    text = " ".join(str(body or "").split())
    if not text:
        return []
    parts = [p.strip(" .;") for p in _SPLIT.split(text) if p.strip(" .;")]
    if len(parts) >= 2:
        last = re.split(r"\s+and\s+", parts[-1], maxsplit=1)
        if len(last) == 2 and all(len(bit) > 3 for bit in last):
            parts[-1:] = last
    return [_sentence_case(p) for p in parts]


def _rounded(image: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, image.width - 1, image.height - 1], radius=radius, fill=255)
    out = image.convert("RGBA")
    out.putalpha(mask)
    return out


def _extra_photo(item: dict, index: int, width: int, height: int) -> Image.Image | None:
    """The listing's photo number `index` (0 is the cover), cropped to size, or None if there isn't one."""
    photos = list(item.get("photos") or [])
    if index >= len(photos):
        return None
    path = config.BASE_DIR / photos[index]
    return pg.fit_photo(_open_photo(path), width, height) if path.is_file() else None


ROW_GAP = 44


def _item_rows(draw, items: list[str], fonts: dict, width: int, height: int, start: int, minimum: int):
    """Fit list items into a height: the largest font size at which every item (2 lines at most) fits. Returns the
    font, the lines of each item, the line pitch and the height they take."""
    for size in range(start, minimum - 1, -2):
        font = _font(fonts["regular"], size)
        rows = [fit_text(draw, text, fonts["regular"], size, size, width, 2)[1] for text in items]
        pitch = line_pitch(font, 1.25)
        total = sum(len(r) * pitch for r in rows) + ROW_GAP * (len(rows) - 1)
        if total <= height:
            break
    return font, rows, pitch, total


# ---------------------------------------------------------------------------- text layouts

def render_text_statement(item, copy, eyebrow, theme, fonts):
    """A full-colour field, a frame, and a headline in huge capitals. The field is the theme's main gradient colour
    (which is its accent for most themes, and a deep colour for gold-on-dark ones like Burgundy and Forest)."""
    field = theme["gradient"][1]
    on = theme["on_accent"] if _is_light(field) else WHITE
    canvas = diagonal_gradient((W, H), [field, field, mix(field, (0, 0, 0), 0.22)])
    shapes = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shape_draw = ImageDraw.Draw(shapes)
    shape_draw.ellipse([W - 560, AREA_H - 620, W + 340, AREA_H + 280], fill=(*on, 26))
    shape_draw.ellipse([-300, -300, 300, 300], fill=(*on, 20))
    canvas = overlay(canvas, shapes)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([40, 40, W - 40, AREA_H - 40], outline=mix(on, field, 0.45), width=3)

    _pill(canvas, draw, eyebrow.upper(), _font(fonts["bold"], 28), 92, 92, on, mix(field, (0, 0, 0), 0.25)
          if not _is_light(on) else mix(field, (0, 0, 0), 0.6))

    m = 100
    body_top = AREA_H - 258
    block = layout_text_block(draw, copy.get("headline", "").upper(), "", fonts, W - 2 * m, body_top - 190 - 30,
                              head=(132, 62, 5), body_cfg=(30, 22, 1), gap=0)
    canvas = paint_lines(canvas, block_lines(block, m, 190, body_top - 30, 0, on, on, anchor="middle"))
    draw = ImageDraw.Draw(canvas)

    body = copy.get("body", "")
    if body:
        font, lines = fit_text(draw, body, fonts["regular"], 40, 28, W - 2 * m, 2, balance=True)
        draw.rectangle([m, body_top, m + 72, body_top + 7], fill=on)
        pitch = line_pitch(font, 1.3)
        for i, line in enumerate(lines):
            draw.text((m, body_top + 30 + i * pitch), line, font=font, fill=on)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def _list_layout(copy, eyebrow, theme, fonts, numbered: bool):
    """Shared by checklist (dark, ticks) and steps (light, numbers)."""
    dark = not numbered
    if dark:
        canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
        canvas = overlay(canvas, _glow((W, H), (W - 640, -360, W + 320, 420), theme["accent"], 90))
        head_fill, body_fill, label_fill = WHITE, (222, 226, 234), theme["accent"]
    else:
        paper, ink = paper_for(theme), ink_for(theme)
        canvas = Image.new("RGB", (W, H), paper)
        head_fill, body_fill, label_fill = ink, mix(ink, paper, 0.18), pg.readable_on_light(theme["accent_dark"])
    draw = ImageDraw.Draw(canvas)
    m = 84
    draw.rectangle([0, 0, W, 12], fill=theme["accent"])
    draw_tracked(draw, m, 62, eyebrow.upper(), _font(fonts["bold"], 28), label_fill, 5)

    items = points_from(copy.get("body", ""))
    head_top = 128
    head_room = 330 if len(items) >= 2 else 480
    block = layout_text_block(draw, copy.get("headline", ""), "" if len(items) >= 2 else copy.get("body", ""), fonts,
                              W - 2 * m, head_room, head=(96, 46, 3), body_cfg=(42, 28, 5), gap=34)
    canvas = paint_lines(canvas, block_lines(block, m, head_top, head_top + head_room, 34, head_fill, body_fill,
                                             anchor="top"))
    draw = ImageDraw.Draw(canvas)
    if len(items) < 2:                                       # not a list: the words stay a paragraph
        draw_footer_bar(canvas, draw, theme, fonts)
        return canvas

    top = head_top + block["height"] + 50
    bottom = AREA_H - 50
    disc = 72
    text_x = m + disc + 30
    font, rows, pitch, total = _item_rows(draw, items, fonts, W - text_x - m, bottom - top, 52, 28)
    top += max(0, bottom - top - total) // 3                  # centred in what is left, leaning to the top
    y, centers = top, []
    for lines in rows:
        centers.append(y + min(len(lines) * pitch, pitch) // 2 + 2)
        y += len(lines) * pitch + ROW_GAP
    if numbered and len(centers) > 1:                         # the line that joins the steps
        draw.line([(m + disc // 2, centers[0]), (m + disc // 2, centers[-1])],
                  fill=mix(theme["accent"], paper, 0.45), width=5)
    y = top
    for n, lines in enumerate(rows, 1):
        block_h = len(lines) * pitch
        cy = y + min(block_h, pitch) // 2 + 2
        draw.ellipse([m, cy - disc // 2, m + disc, cy + disc // 2], fill=theme["accent"])
        if numbered:
            num_font = _font(fonts["bold"], 38)
            label = str(n)
            draw.text((m + disc / 2 - draw.textlength(label, font=num_font) / 2, cy - 23), label, font=num_font,
                      fill=theme["on_accent"])
        else:
            _paste_icon(canvas, "tick", 44, theme["on_accent"], m + (disc - 44) // 2, cy - 22, 8)
            draw = ImageDraw.Draw(canvas)
        for i, line in enumerate(lines):
            draw.text((text_x, y + i * pitch), line, font=font, fill=head_fill if numbered else WHITE)
        y += block_h + ROW_GAP
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_checklist(item, copy, eyebrow, theme, fonts):
    """Dark card: the headline, then the supporting line as ticked rows."""
    return _list_layout(copy, eyebrow, theme, fonts, numbered=False)


def render_text_steps(item, copy, eyebrow, theme, fonts):
    """Light card: the headline, then the supporting line as numbered steps joined by a line."""
    return _list_layout(copy, eyebrow, theme, fonts, numbered=True)


def render_text_skyline(item, copy, eyebrow, theme, fonts):
    """Dusk sky and a city skyline; the headline in the sky, the supporting line on the ground."""
    g0, g1, g2 = theme["gradient"]
    ground, tower_h = 190, 300
    canvas = vertical_gradient((W, H), mix(g2, g1, 0.5), mix(g0, g1, 0.25))
    canvas.paste(canvas.crop((0, AREA_H - 1, W, AREA_H)).resize((W, H - AREA_H + 1)), (0, AREA_H))
    sun = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sun).ellipse([W * 0.7 - 120, 500 - 120, W * 0.7 + 120, 500 + 120], fill=(*mix(g0, WHITE, 0.6), 200))
    canvas = overlay(canvas, sun)
    front = mix(theme["bg_top"], (0, 0, 0), 0.25)
    towers = art.skyline_layer(W, tower_h, (mix(g1, g2, 0.55), mix(g2, (0, 0, 0), 0.35), front),
                               (*mix(g0, WHITE, 0.55), 235))
    canvas.paste(towers, (0, AREA_H - ground - tower_h), towers)
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, AREA_H - ground, W, AREA_H], fill=front)
    draw.rectangle([0, AREA_H - ground, W, AREA_H - ground + 5], fill=theme["accent"])

    m = 84
    draw_tracked(draw, m, 70, eyebrow.upper(), _font(fonts["bold"], 28), WHITE, 5)
    draw.rectangle([m, 116, m + 76, 122], fill=theme["accent"])
    sky_bottom = AREA_H - ground - tower_h * 1.1 - 24        # above the tallest tower and its spire
    canvas = darken_to(canvas, (m, 140, W - m, int(sky_bottom)), 120)
    draw = ImageDraw.Draw(canvas)
    block = layout_text_block(draw, copy.get("headline", ""), "", fonts, W - 2 * m, int(sky_bottom) - 146,
                              head=(100, 52, 4), body_cfg=(30, 22, 1), gap=0)
    canvas = paint_lines(canvas, block_lines(block, m, 146, int(sky_bottom), 0, WHITE, WHITE, anchor="top"),
                         shadow=True)
    draw = ImageDraw.Draw(canvas)
    body = copy.get("body", "")
    if body:
        font, lines = fit_text(draw, body, fonts["regular"], 40, 28, W - 2 * m, 3, balance=True)
        pitch = line_pitch(font, 1.3)
        y = AREA_H - ground + (ground - pitch * len(lines)) // 2 + 2
        for line in lines:
            draw.text((m, y), line, font=font, fill=(236, 238, 244))
            y += pitch
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_arch(item, copy, eyebrow, theme, fonts):
    """An arched window in paper colour over a lattice of stars: the words sit inside the arch."""
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    star = art.lattice_layer((W, H), (*mix(theme["accent"], WHITE, 0.3), 46))
    canvas = overlay(canvas, star)
    box = (100, 60, W - 100, AREA_H - 50)
    radius = (box[2] - box[0]) // 2 - 2                      # a whole half-width fails in Pillow's outline drawing
    halo = (box[0] - 80, box[1] - 40, box[2] + 80, box[3] + 60)
    canvas = overlay(canvas, _glow((W, H), halo, theme["accent"], 60, 60))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=(*paper_for(theme), 255),
                                            corners=(True, True, False, False))
    canvas = overlay(canvas, layer)
    draw = ImageDraw.Draw(canvas)
    inset = 20
    draw.rounded_rectangle([box[0] + inset, box[1] + inset, box[2] - inset, box[3]], radius=radius - inset,
                           outline=theme["accent"], width=3, corners=(True, True, False, False))
    ink = ink_for(theme)
    label = eyebrow.upper()
    font = _font(fonts["bold"], 27)
    draw_tracked(draw, (W - tracked_width(draw, label, font, 5)) / 2, 232, label, font,
                 pg.readable_on_light(theme["accent_dark"]), 5)
    draw.rectangle([W / 2 - 38, 284, W / 2 + 38, 290], fill=theme["accent"])
    width = 700
    top, bottom = 322, AREA_H - 100
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, width, bottom - top,
                              head=(84, 44, 5), body_cfg=(38, 28, 4), gap=30)
    soft_ink = mix(ink, paper_for(theme), 0.2)
    canvas = paint_lines(canvas, block_lines(block, (W - width) // 2, top, bottom, 30, ink, soft_ink,
                                             center_width=width, anchor="top"))
    draw = ImageDraw.Draw(canvas)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_swiss(item, copy, eyebrow, theme, fonts):
    """International Typographic Style: a big circle, a hard grid, flush-left type and one small column of text."""
    paper, ink = paper_for(theme), ink_for(theme)
    canvas = Image.new("RGB", (W, H), paper)
    draw = ImageDraw.Draw(canvas)
    draw.ellipse([W - 380, -200, W + 170, 350], fill=theme["accent"])
    m = 80
    draw.rectangle([m, 80, W - m, 84], fill=ink)
    draw_tracked(draw, m, 104, config.BRAND_NAME.upper().replace(" LLC", ""), _font(fonts["bold"], 24), ink, 5)
    draw_tracked(draw, m, 144, eyebrow.upper(), _font(fonts["regular"], 24), mix(ink, paper, 0.4), 5)

    top, bottom = 372, AREA_H - 286
    block = layout_text_block(draw, copy.get("headline", ""), "", fonts, W - 2 * m, bottom - top, head=(118, 56, 5),
                              body_cfg=(30, 22, 1), gap=0)
    canvas = paint_lines(canvas, block_lines(block, m, top, bottom, 0, ink, ink, anchor="top"))
    draw = ImageDraw.Draw(canvas)
    rule = AREA_H - 262
    draw.rectangle([m, rule, W - m, rule + 3], fill=ink)
    body = copy.get("body", "")
    if body:
        font, lines = fit_text(draw, body, fonts["regular"], 38, 26, 640, 4, balance=True)
        pitch = line_pitch(font, 1.32)
        draw.rectangle([m, rule + 40, m + 18, rule + 58], fill=theme["accent"])
        for i, line in enumerate(lines):
            draw.text((m + 44, rule + 30 + i * pitch), line, font=font, fill=mix(ink, paper, 0.12))
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_icon(item, copy, eyebrow, theme, fonts):
    """An icon badge picked from what the post is about, then the headline and supporting line."""
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    canvas = overlay(canvas, _glow((W, H), (-260, -300, 620, 520), theme["accent"], 80))
    rings = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ring_draw = ImageDraw.Draw(rings)
    for r in (250, 350, 450):
        ring_draw.ellipse([W - 140 - r, 190 - r, W - 140 + r, 190 + r], outline=(255, 255, 255, 22), width=3)
    canvas = overlay(canvas, rings)
    draw = ImageDraw.Draw(canvas)

    size, x0, y0 = 208, 84, 96
    badge = diagonal_gradient((size, size), [theme["accent"], theme["accent"], theme["accent_dark"]])
    canvas.paste(badge, (x0, y0), _rounded(Image.new("RGB", (size, size)), 56).split()[3])
    headline = copy.get("headline", "")
    name = art.icon_for(headline, default="") or art.icon_for(copy.get("body", ""), default="") or "house"
    _paste_icon(canvas, name, 124, theme["on_accent"], x0 + (size - 124) // 2, y0 + (size - 124) // 2, 7.5)
    draw = ImageDraw.Draw(canvas)
    draw_tracked(draw, x0 + size + 36, y0 + size // 2 - 15, eyebrow.upper(), _font(fonts["bold"], 30),
                 theme["accent"], 5)

    top, bottom = 350, AREA_H - 60
    block = layout_text_block(draw, headline, copy.get("body", ""), fonts, W - 2 * 84, bottom - top,
                              head=(90, 48, 4), body_cfg=(40, 28, 4), gap=32)
    canvas = paint_lines(canvas, block_lines(block, 84, top, bottom, 32, WHITE, (214, 219, 230), anchor="top"))
    draw = ImageDraw.Draw(canvas)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_glow(item, copy, eyebrow, theme, fonts):
    """A soft light behind centred words on a dark field."""
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    canvas = overlay(canvas, _glow((W, H), (W // 2 - 520, 70, W // 2 + 520, 730), theme["accent"], 150, 120))
    core = (W // 2 - 240, 240, W // 2 + 240, 560)
    canvas = overlay(canvas, _glow((W, H), core, mix(theme["accent"], WHITE, 0.5), 60, 90))
    canvas = darken_to(canvas, (110, 200, W - 110, AREA_H - 110), 96)
    draw = ImageDraw.Draw(canvas)

    label = eyebrow.upper()
    chip = _font(fonts["bold"], 27)
    chip_w = tracked_width(draw, label, chip, 5) + 60
    left = (W - chip_w) / 2
    canvas = overlay(canvas, rounded_layer((W, H), (left, 84, left + chip_w, 140), 28, (255, 255, 255, 42)))
    draw = ImageDraw.Draw(canvas)
    draw_tracked(draw, left + 30, 96, label, chip, WHITE, 5)

    m = 110
    top, bottom = 190, AREA_H - 130
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * m, bottom - top,
                              head=(96, 52, 5), body_cfg=(40, 28, 4), gap=38)
    canvas = paint_lines(canvas, block_lines(block, m, top, bottom, 38, WHITE, (232, 235, 242), center_width=W - 2 * m),
                         shadow=True)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([W / 2 - 50, AREA_H - 92, W / 2 + 50, AREA_H - 85], radius=3, fill=theme["accent"])
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


# ---------------------------------------------------------------------------- listing layouts

def _title_and_meta(draw, item, copy, fonts, width, start=66, minimum=38):
    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], start, minimum, width, 2,
                                       balance=True)
    meta_font, meta_lines = fit_text(draw, _meta_line(item), fonts["regular"], 34, 22, width, 1)
    return title_font, title_lines, meta_font, meta_lines[0] if meta_lines else ""


def render_listing_ribbon(item, copy, theme, fonts):
    """The photo with a corner ribbon; the price pill, title and details on a dark wash along the bottom."""
    canvas = Image.new("RGB", (W, H), WHITE)
    canvas.paste(_photo_or_placeholder(item, W, AREA_H, theme), (0, 0))
    canvas = overlay(canvas, _bottom_wash(600, 235))
    draw = ImageDraw.Draw(canvas)

    on = theme["on_accent"]
    band = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(band).polygon([(0, 210), (210, 0), (352, 0), (0, 352)], fill=(*theme["accent"], 255))
    canvas = overlay(canvas, band)
    label_font = _font(fonts["bold"], 30)
    label = "NOW AVAILABLE"
    text = Image.new("RGBA", (420, 60), (0, 0, 0, 0))
    tdraw = ImageDraw.Draw(text)
    draw_tracked(tdraw, 210 - tracked_width(tdraw, label, label_font, 3) / 2, 10, label, label_font, on, 3)
    turned = text.rotate(45, expand=True, resample=Image.Resampling.BICUBIC)
    canvas.paste(turned, (140 - turned.width // 2, 140 - turned.height // 2), turned)
    draw = ImageDraw.Draw(canvas)

    m = 56
    title_font, title_lines, meta_font, meta = _title_and_meta(draw, item, copy, fonts, W - 2 * m)
    pitch = line_pitch(title_font)
    y = AREA_H - 46
    if meta:
        y -= 44
        draw.text((m, y), meta, font=meta_font, fill=(232, 234, 240))
        y -= 14
    y -= pitch * len(title_lines)
    canvas = paint_lines(canvas, [(m, y + i * pitch, line, title_font, WHITE) for i, line in enumerate(title_lines)],
                         shadow=True)
    draw = ImageDraw.Draw(canvas)
    price = item.get("price", "")
    if price:
        pfont, plines = fit_text(draw, price, fonts["bold"], 46, 26, 560, 1)
        text = plines[0]
        pw = int(draw.textlength(text, font=pfont) + 64)
        py = y - 22 - 72
        draw.rounded_rectangle([m, py, m + pw, py + 72], radius=36, fill=theme["accent"])
        draw.text((m + 32, py + 12), text, font=pfont, fill=on)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def _bottom_wash(height: int, alpha: int) -> Image.Image:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.paste(scrim((W, height), 0, alpha), (0, AREA_H - height))
    return layer


def render_listing_split(item, copy, theme, fonts):
    """The photo down one side; the title, details and a price block on a dark panel beside it."""
    photo_w = 500
    canvas = Image.new("RGB", (W, H), WHITE)
    canvas.paste(_photo_or_placeholder(item, photo_w, AREA_H, theme), (0, 0))
    canvas.paste(vertical_gradient((W - photo_w, AREA_H), theme["bg_top"], theme["bg_bottom"]), (photo_w, 0))
    draw = ImageDraw.Draw(canvas)
    x0, width = photo_w + 46, W - photo_w - 92

    draw_tracked(draw, x0, 62, "NOW AVAILABLE", _font(fonts["bold"], 24), theme["accent"], 4)
    tfont, tlines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 62, 34, width, 4, balance=True)
    pitch = line_pitch(tfont)
    y = 112
    for line in tlines:
        draw.text((x0, y), line, font=tfont, fill=WHITE)
        y += pitch
    draw.rectangle([x0, y + 14, x0 + 72, y + 20], fill=theme["accent"])
    y += 52

    for text in (item.get("location", ""), _spec_line(item)):
        if text:
            font, lines = fit_text(draw, text, fonts["regular"], 32, 22, width - 34, 1)
            draw.ellipse([x0, y + 12, x0 + 12, y + 24], fill=theme["accent"])
            draw.text((x0 + 34, y), lines[0], font=font, fill=(226, 229, 238))
            y += 46
    price_top = AREA_H - 190
    hfont = _font(fonts["regular"], 28)
    for highlight in (item.get("highlights") or [])[:3]:
        if y + 40 > price_top - 16:
            break
        font, lines = fit_text(draw, _sentence_case(highlight), fonts["regular"], 28, 20, width - 34, 1)
        draw.ellipse([x0 + 1, y + 11, x0 + 10, y + 20], fill=mix(theme["accent"], WHITE, 0.35))
        draw.text((x0 + 34, y), lines[0], font=font or hfont, fill=(200, 205, 218))
        y += 40

    price = item.get("price", "")
    if price:
        draw.rounded_rectangle([x0 - 8, price_top, W - 38, price_top + 128], radius=26, fill=theme["accent"])
        draw_tracked(draw, x0 + 20, price_top + 20, "PRICE", _font(fonts["bold"], 21),
                     mix(theme["on_accent"], theme["accent"], 0.3), 4)
        font, lines = fit_text(draw, price, fonts["bold"], 58, 28, width - 36, 1)
        draw.text((x0 + 20, price_top + 52), lines[0], font=font, fill=theme["on_accent"])
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_listing_gallery(item, copy, theme, fonts):
    """A big photo with two small ones beside it (or, with one photo, the price and rooms as tiles), then the title."""
    paper, ink = paper_for(theme), ink_for(theme)
    canvas = Image.new("RGB", (W, H), paper)
    main_w, main_h, side_x, side_w, gap = 640, 596, 700, 344, 16
    main = _photo_or_placeholder(item, main_w, main_h, theme)
    canvas.paste(_rounded(main, 26), (40, 36), _rounded(main, 26).split()[3])
    draw = ImageDraw.Draw(canvas)
    side_h = (main_h - gap) // 2
    for n in range(2):
        y = 36 + n * (side_h + gap)
        photo = _extra_photo(item, n + 1, side_w, side_h)
        if photo is not None:
            rounded = _rounded(photo, 26)
            canvas.paste(rounded, (side_x, y), rounded.split()[3])
            continue
        label = ("PRICE", "ROOMS" if _spec_line(item) else "LOCATION")[n]
        fill = theme["accent"] if n == 0 else mix(WHITE, theme["accent"], 0.18)
        fg = theme["on_accent"] if n == 0 else ink
        draw.rounded_rectangle([side_x, y, side_x + side_w, y + side_h], radius=26, fill=fill)
        draw_tracked(draw, side_x + 28, y + 28, label, _font(fonts["bold"], 22), mix(fg, fill, 0.35), 4)
        rooms = [f"{count} {word}" for count, word in ((item.get("bedrooms"), "Bed"), (item.get("bathrooms"), "Bath"))
                 if count]
        if n == 1 and rooms:                                  # one short line each, never "1 Bed · 1 / Bath"
            font, lines = fit_text(draw, max(rooms, key=len), fonts["bold"], 52, 30, side_w - 56, 1)[0], rooms
        else:
            value = item.get("price", "") if n == 0 else item.get("location", "")
            font, lines = fit_text(draw, str(value), fonts["bold"], 50, 26, side_w - 56, 3) if value else (None, [])
        if lines:
            pitch = line_pitch(font, 1.12)
            vy = y + 74 + max(0, (side_h - 74 - 24 - pitch * len(lines)) // 2)
            for line in lines:
                draw.text((side_x + 28, vy), line, font=font, fill=fg)
                vy += pitch
    text_top = 36 + main_h + 26
    title_font, title_lines, meta_font, meta = _title_and_meta(draw, item, copy, fonts, W - 80, start=58, minimum=34)
    pitch = line_pitch(title_font)
    for i, line in enumerate(title_lines):
        draw.text((40, text_top + i * pitch), line, font=title_font, fill=ink)
    below = text_top + pitch * len(title_lines) + 6
    if meta:
        draw.text((40, below), meta, font=meta_font, fill=mix(ink, paper, 0.4))
        below += 58
    chip_font, x = _font(fonts["regular"], 28), 40
    for text in [_sentence_case(h) for h in (item.get("highlights") or [])][:4]:
        _, fitted = fit_text(draw, text, fonts["regular"], 28, 20, 380, 1)
        label = fitted[0] if fitted else text
        width = int(draw.textlength(label, font=chip_font) + 48)
        if x + width > W - 40 or below + 56 > AREA_H - 20:
            break
        draw.rounded_rectangle([x, below, x + width, below + 56], radius=28, outline=theme["accent_dark"], width=2)
        draw.text((x + 24, below + 11), label, font=chip_font, fill=ink)
        x += width + 14
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_listing_round(item, copy, theme, fonts):
    """The photo in a circle with rings around it and the price pill on its edge; the title below."""
    canvas = diagonal_gradient((W, H), theme["gradient"])
    rings = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ring_draw = ImageDraw.Draw(rings)
    cx, cy, d = W // 2, 372, 620
    for extra in (60, 130, 210):
        r = d // 2 + extra
        ring_draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(255, 255, 255, 46), width=3)
    canvas = overlay(canvas, rings)
    canvas = darken_to(canvas, (60, 700, W - 60, AREA_H - 30), 118)
    photo = _photo_or_placeholder(item, d, d, theme).convert("RGBA")
    mask = Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, d - 1, d - 1], fill=255)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([cx - d // 2 + 4, cy - d // 2 + 22, cx + d // 2 + 4, cy + d // 2 + 22],
                                   fill=(0, 0, 0, 120))
    canvas = overlay(canvas, soft_blur(shadow, 26))
    border = Image.new("RGBA", (d + 20, d + 20), (0, 0, 0, 0))
    ImageDraw.Draw(border).ellipse([0, 0, d + 19, d + 19], fill=(255, 255, 255, 255))
    canvas.paste(border, (cx - d // 2 - 10, cy - d // 2 - 10), border)
    photo.putalpha(mask)
    canvas.paste(photo, (cx - d // 2, cy - d // 2), photo)
    draw = ImageDraw.Draw(canvas)

    price = item.get("price", "")
    if price:
        pfont, plines = fit_text(draw, price, fonts["bold"], 50, 28, 620, 1)
        text = plines[0]
        pw = int(draw.textlength(text, font=pfont) + 76)
        py = cy + d // 2 - 44
        canvas = drop_shadow(canvas, (cx - pw // 2, py, cx + pw // 2, py + 84), 42, blur=14, offset=(0, 8), alpha=110)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([cx - pw // 2, py, cx + pw // 2, py + 84], radius=42, fill=theme["accent"])
        draw.text((cx - draw.textlength(text, font=pfont) / 2, py + 15), text, font=pfont, fill=theme["on_accent"])
    tfont, tlines, mfont, meta = _title_and_meta(draw, item, copy, fonts, W - 140, start=58, minimum=34)
    pitch = line_pitch(tfont)
    y = cy + d // 2 + 64
    lines = [(0, y + i * pitch, line, tfont, WHITE) for i, line in enumerate(tlines)]
    pos = []
    for _, ly, line, font, fill in lines:
        pos.append(((W - draw.textlength(line, font=font)) / 2, ly, line, font, fill))
    if meta:
        pos.append(((W - draw.textlength(meta, font=mfont)) / 2, y + pitch * len(tlines) + 4, meta, mfont,
                    (240, 240, 246)))
    canvas = paint_lines(canvas, pos, shadow=True)
    draw = ImageDraw.Draw(canvas)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


# ---------------------------------------------------------------------------- registration

pg.TEXT_RENDERERS.update({
    "statement": render_text_statement, "checklist": render_text_checklist, "steps": render_text_steps,
    "skyline": render_text_skyline, "arch": render_text_arch, "swiss": render_text_swiss, "icon": render_text_icon,
    "glow": render_text_glow,
})
pg.TEXT_CARD_TEMPLATES.update({
    "statement": "Statement (huge capitals, full colour)",
    "checklist": "Checklist (the points as ticked rows)",
    "steps": "Steps (the points as numbered steps)",
    "skyline": "Skyline (dusk city, words in the sky)",
    "arch": "Arch (arched window, star lattice)",
    "swiss": "Swiss (big circle, strict grid)",
    "icon": "Icon (a picture for the topic)",
    "glow": "Glow (soft light on dark)",
})
pg.LISTING_RENDERERS.update({
    "ribbon": render_listing_ribbon, "split": render_listing_split, "gallery": render_listing_gallery,
    "round": render_listing_round,
})
pg.LISTING_TEMPLATES.update({
    "ribbon": "Ribbon (corner ribbon, price pill)",
    "split": "Split (photo beside the details)",
    "gallery": "Gallery (big photo and two small)",
    "round": "Round (photo in a circle)",
})


import poster_photos  # noqa: E402,F401  (the Photo layouts; they need the helpers defined above)
