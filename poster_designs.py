"""More poster layouts. poster_generator.py holds the engine and the three
original layouts; every layout here registers itself into its registries
(TEXT_RENDERERS / LISTING_RENDERERS and the label dicts the dashboard lists).

Text posts (tips, awareness, promotions):  editorial, quote, blueprint, split, aurora
Listings:                                   frame, band, tiles

Every layout ends with the shared white contact footer, fits its text (shrinking
before it ever truncates), and works with every colour theme and font.
"""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageStat

import config
import poster_generator as pg
from poster_generator import (
    BADGE_H,
    H,
    W,
    _cover_photo,
    _font,
    _meta_line,
    _sentence_case,
    _spec_line,
    diagonal_gradient,
    draw_footer_bar,
    fit_text,
    layout_text_block,
    line_pitch,
    readable_on_light,
    soft_blur,
    vertical_gradient,
    wrap_text,
)

FOOTER_H = 150
AREA_H = H - FOOTER_H  # the part of the poster above the contact footer


# ---------------------------------------------------------------------------- helpers

def mix(a, b, t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def paper_for(theme: dict) -> tuple[int, int, int]:
    """A warm off-white tinted with the theme's accent - the 'paper' for light layouts."""
    return mix((255, 255, 255), theme["accent"], 0.07)


def ink_for(theme: dict) -> tuple[int, int, int]:
    """A near-black leaning toward the theme's dark background - the 'ink' for light layouts."""
    return mix(theme["bg_top"], (0, 0, 0), 0.3)


def overlay(canvas: Image.Image, layer: Image.Image) -> Image.Image:
    return Image.alpha_composite(canvas.convert("RGBA"), layer).convert("RGB")


def scrim(size: tuple[int, int], top_alpha: int, bottom_alpha: int, color=(0, 0, 0)) -> Image.Image:
    """A vertical wash: `color` fading from top_alpha to bottom_alpha (0-255)."""
    w, h = size
    column = Image.new("RGBA", (1, h))
    for y in range(h):
        column.putpixel((0, y), (*color, round(top_alpha + (bottom_alpha - top_alpha) * y / max(h - 1, 1))))
    return column.resize((w, h))


def tracked_width(draw: ImageDraw.ImageDraw, text: str, font, tracking: int) -> float:
    return sum(draw.textlength(c, font=font) + tracking for c in text) - tracking if text else 0


def draw_tracked(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill, tracking: int = 3) -> float:
    """Letter-spaced text (Pillow has no tracking). Returns the x where it ended."""
    for char in text:
        draw.text((x, y), char, font=font, fill=fill)
        x += draw.textlength(char, font=font) + tracking
    return x


def block_lines(block: dict, x: int, top: int, bottom: int, gap: int, head_fill, body_fill,
                center_width: int | None = None, anchor: str = "middle") -> list[tuple]:
    """Positions for a layout_text_block(): [(x, y, text, font, fill)]. Vertically `middle` or `top` in the box;
    if center_width is given each line is centered in [x, x + center_width]."""
    y = top if anchor == "top" else max(top, top + (bottom - top - block["height"]) // 2)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    out = []
    for line in block["head_lines"]:
        lx = x if center_width is None else x + (center_width - probe.textlength(line, font=block["head_font"])) / 2
        out.append((lx, y, line, block["head_font"], head_fill))
        y += block["head_pitch"]
    if block["body_lines"]:
        y += gap
        for line in block["body_lines"]:
            lx = x if center_width is None else x + (center_width - probe.textlength(line, font=block["body_font"])) / 2
            out.append((lx, y, line, block["body_font"], body_fill))
            y += block["body_pitch"]
    return out


def paint_lines(canvas: Image.Image, lines: list[tuple], shadow: bool = False) -> Image.Image:
    """Draw positioned lines, optionally over a soft drop shadow (keeps white text legible on busy colour)."""
    if shadow:
        layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shade = ImageDraw.Draw(layer)
        for x, y, text, font, _ in lines:
            shade.text((x + 1, y + 4), text, font=font, fill=(0, 0, 0, 130))
        canvas = overlay(canvas, soft_blur(layer, 7))
    draw = ImageDraw.Draw(canvas)
    for x, y, text, font, fill in lines:
        draw.text((x, y), text, font=font, fill=fill)
    return canvas


def rounded_layer(size: tuple[int, int], box, radius: int, fill) -> Image.Image:
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius=radius, fill=fill)
    return layer


def drop_shadow(canvas: Image.Image, box, radius: int, blur: int = 26, offset=(0, 14), alpha: int = 110) -> Image.Image:
    x0, y0, x1, y1 = box
    layer = rounded_layer(canvas.size, (x0 + offset[0], y0 + offset[1], x1 + offset[0], y1 + offset[1]), radius, (0, 0, 0, alpha))
    return overlay(canvas, soft_blur(layer, blur))


def mean_luma(canvas: Image.Image, box) -> float:
    return ImageStat.Stat(canvas.crop(box).convert("L").resize((32, 32))).mean[0]


def darken_to(canvas: Image.Image, box, target: int = 108) -> Image.Image:
    """Keep white text legible on light colour themes: if the area behind the text is brighter than `target`,
    lay a black wash over the whole poster just strong enough to bring it down."""
    luma = mean_luma(canvas, box)
    if luma <= target:
        return canvas
    return overlay(canvas, Image.new("RGBA", canvas.size, (0, 0, 0, min(190, round(255 * (1 - target / luma))))))


def fit_box(draw, text: str, font_path: str, start: int, minimum: int, width: int, height: int, max_lines: int, ratio: float = 1.15):
    """Largest font size where `text` fits BOTH the width (in <= max_lines lines) and the height."""
    for size in range(start, minimum - 1, -2):
        font = _font(font_path, size)
        lines = wrap_text(draw, text, font, width)
        if len(lines) <= max_lines and len(lines) * line_pitch(font, ratio) <= height:
            return font, lines
    return fit_text(draw, text, font_path, minimum, minimum, width, max_lines)


def fit_prefer_one_line(draw, text: str, font_path: str, start: int, min_one: int, min_two: int, width: int, height: int):
    """One line if it stays readable (>= min_one), else two lines at a smaller size."""
    font, lines = fit_box(draw, text, font_path, start, min_one, width, height, 1)
    if " ".join(lines) == " ".join(text.split()):  # it fitted whole (not cut short with an ellipsis)
        return font, lines
    return fit_box(draw, text, font_path, start, min_two, width, height, 2)


def _photo_or_placeholder(item: dict, width: int, height: int, theme: dict) -> Image.Image:
    photo = _cover_photo(item, width, height)
    return photo if photo is not None else diagonal_gradient((width, height), theme["gradient"])


# ---------------------------------------------------------------------------- text layouts

def render_text_editorial(item, copy, eyebrow, theme, fonts):
    """Paper-coloured page, double rule, big headline in ink - a newspaper/magazine feel."""
    paper, ink = paper_for(theme), ink_for(theme)
    canvas = Image.new("RGB", (W, H), paper)
    draw = ImageDraw.Draw(canvas)
    m = 84

    draw.rectangle([m, 66, W - m, 70], fill=ink)
    draw.rectangle([m, 79, W - m, 80], fill=ink)
    label_font = _font(fonts["bold"], 27)
    draw_tracked(draw, m, 100, eyebrow.upper(), label_font, readable_on_light(theme["accent_dark"]), 4)
    brand = config.BRAND_NAME.upper().replace(" LLC", "")
    draw_tracked(draw, W - m - tracked_width(draw, brand, _font(fonts["regular"], 21), 3), 102, brand, _font(fonts["regular"], 21),
                 mix(ink, paper, 0.45), 3)

    draw.rectangle([m, 178, m + 96, 186], fill=theme["accent"])
    top, bottom, gap = 222, AREA_H - 90, 36
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * m, bottom - top,
                              head=(104, 54, 5), body_cfg=(42, 30, 5), gap=gap)
    lines = block_lines(block, m, top, bottom, gap, ink, mix(ink, paper, 0.32), anchor="top")
    canvas = paint_lines(canvas, lines)

    draw = ImageDraw.Draw(canvas)
    draw.rectangle([m, AREA_H - 44, W - m, AREA_H - 43], fill=ink)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_quote(item, copy, eyebrow, theme, fonts):
    """A big quotation mark over a vivid gradient with the headline centered - great for awareness posts."""
    canvas = diagonal_gradient((W, H), theme["gradient"])
    canvas = overlay(canvas, scrim((W, H), 70, 150))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((56, -70), "“", font=_font(fonts["bold"], 560), fill=(255, 255, 255, 44))
    canvas = overlay(canvas, layer)
    canvas = darken_to(canvas, (100, 190, W - 100, AREA_H - 90))
    draw = ImageDraw.Draw(canvas)

    chip_font = _font(fonts["bold"], 28)
    label = eyebrow.upper()
    chip_w = tracked_width(draw, label, chip_font, 4) + 56
    left = (W - chip_w) / 2
    canvas = overlay(canvas, rounded_layer((W, H), (left, 78, left + chip_w, 128), 25, (255, 255, 255, 46)))
    draw = ImageDraw.Draw(canvas)
    draw_tracked(draw, left + 28, 89, label, chip_font, (255, 255, 255), 4)

    m = 100
    top, bottom, gap = 190, AREA_H - 90, 40
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * m, bottom - top,
                              head=(94, 52, 5), body_cfg=(42, 30, 4), gap=gap)
    lines = block_lines(block, m, top, bottom, gap, (255, 255, 255), (236, 238, 244), center_width=W - 2 * m)
    canvas = paint_lines(canvas, lines, shadow=True)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([W / 2 - 46, AREA_H - 62, W / 2 + 46, AREA_H - 56], radius=3, fill=theme["accent"])
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_blueprint(item, copy, eyebrow, theme, fonts):
    """Dark drafting-paper look: faint grid, corner registration marks, a dimension line under the headline."""
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grid)
    for x in range(0, W, 40):
        gdraw.line([(x, 0), (x, AREA_H)], fill=(255, 255, 255, 30 if x % 200 == 0 else 13), width=1)
    for y in range(0, AREA_H, 40):
        gdraw.line([(0, y), (W, y)], fill=(255, 255, 255, 30 if y % 200 == 0 else 13), width=1)
    canvas = overlay(canvas, grid)
    draw = ImageDraw.Draw(canvas)

    accent, arm = theme["accent"], 46
    for cx, cy, dx, dy in ((58, 58, 1, 1), (W - 58, 58, -1, 1), (58, AREA_H - 58, 1, -1), (W - 58, AREA_H - 58, -1, -1)):
        draw.line([(cx, cy), (cx + dx * arm, cy)], fill=accent, width=5)
        draw.line([(cx, cy), (cx, cy + dy * arm)], fill=accent, width=5)

    m = 110
    draw.rectangle([m, 132, m + 20, 152], fill=accent)
    draw_tracked(draw, m + 38, 126, eyebrow.upper(), _font(fonts["bold"], 30), accent, 5)

    top, bottom, gap = 210, AREA_H - 130, 34
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * m, bottom - top,
                              head=(94, 52, 5), body_cfg=(40, 28, 5), gap=gap)
    lines = block_lines(block, m, top, bottom, gap, (255, 255, 255), (196, 204, 218), anchor="top")
    canvas = paint_lines(canvas, lines)

    draw = ImageDraw.Draw(canvas)
    y = min(AREA_H - 100, top + block["height"] + 40)
    draw.line([(m, y), (W - m, y)], fill=(*accent,), width=2)
    for x in (m, W - m):
        draw.line([(x, y - 12), (x, y + 12)], fill=accent, width=2)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_split(item, copy, eyebrow, theme, fonts):
    """A slanted split: headline on a bold colour block above, supporting line on dark below."""
    dark = mix(theme["bg_top"], (0, 0, 0), 0.15)
    canvas = Image.new("RGB", (W, H), dark)
    split = 640
    block_gradient = diagonal_gradient((W, split + 10), [theme["accent"], theme["accent"], theme["accent_dark"]])
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon([(0, 0), (W, 0), (W, split - 110), (0, split)], fill=255)
    canvas.paste(block_gradient, (0, 0), mask.crop((0, 0, W, split + 10)))
    draw = ImageDraw.Draw(canvas)
    on = theme["on_accent"]

    draw_tracked(draw, 72, 62, eyebrow.upper(), _font(fonts["bold"], 30), on, 5)
    draw.rectangle([72, 108, 152, 114], fill=on)

    head_top, head_bottom = 150, split - 110 - 56
    head = layout_text_block(draw, copy.get("headline", ""), "", fonts, W - 144, head_bottom - head_top,
                             head=(102, 54, 5), body_cfg=(30, 22, 1), gap=0)
    canvas = paint_lines(canvas, block_lines(head, 72, head_top, head_bottom, 0, on, on, anchor="top"))

    draw = ImageDraw.Draw(canvas)
    body_top, body_bottom = split + 46, AREA_H - 44
    body_font, body_lines = fit_text(draw, copy.get("body", ""), fonts["regular"], 44, 28, W - 144 - 70, 5, balance=True)
    if body_lines:
        pitch = line_pitch(body_font, 1.38)
        y = body_top + max(0, (body_bottom - body_top - pitch * len(body_lines)) // 2)
        draw.rounded_rectangle([72, y + 6, 78, y + pitch * len(body_lines) - 8], radius=3, fill=theme["accent"])
        for line in body_lines:
            draw.text((104, y), line, font=body_font, fill=(238, 240, 246))
            y += pitch
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_aurora(item, copy, eyebrow, theme, fonts):
    """Vivid full-bleed colour mesh with the words straight on it - louder than the glass panel."""
    gradient = theme["gradient"]
    canvas = diagonal_gradient((W, H), gradient)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    for color, box in ((theme["accent"], (-200, -220, 560, 480)), (gradient[0], (620, 60, 1300, 700)),
                       (theme["accent_dark"], (200, 560, 1000, 1240))):
        gdraw.ellipse(box, fill=(*color, 170))
    canvas = overlay(canvas, soft_blur(glow, 110))
    canvas = overlay(canvas, scrim((W, H), 40, 175))
    canvas = darken_to(canvas, (80, 190, W - 80, AREA_H - 70))
    draw = ImageDraw.Draw(canvas)

    chip_font = _font(fonts["bold"], 28)
    label = eyebrow.upper()
    chip_w = tracked_width(draw, label, chip_font, 4) + 52
    canvas = overlay(canvas, rounded_layer((W, H), (80, 84, 80 + chip_w, 132), 24, (255, 255, 255, 52)))
    draw = ImageDraw.Draw(canvas)
    draw_tracked(draw, 106, 94, label, chip_font, (255, 255, 255), 4)

    m = 80
    top, bottom, gap = 190, AREA_H - 70, 38
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * m - 20, bottom - top,
                              head=(102, 54, 5), body_cfg=(42, 30, 4), gap=gap)
    canvas = paint_lines(canvas, block_lines(block, m, top, bottom, gap, (255, 255, 255), (240, 241, 246), anchor="middle"),
                         shadow=True)
    draw = ImageDraw.Draw(canvas)
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


# ---------------------------------------------------------------------------- listing layouts

def render_listing_frame(item, copy, theme, fonts):
    """A tilted white photo print on a colour gradient, with the price on a tag beneath it."""
    canvas = Image.new("RGB", (W, H), config.COLOR_WHITE)
    canvas.paste(diagonal_gradient((W, AREA_H), theme["gradient"]), (0, 0))
    draw = ImageDraw.Draw(canvas)

    meta = _meta_line(item).upper()
    if meta:
        header_color = (255, 255, 255) if mean_luma(canvas, (60, 36, W - 60, 92)) < 150 else ink_for(theme)
        meta_font, meta_lines = fit_text(draw, meta, fonts["bold"], 28, 18, W - 160, 1)
        draw_tracked(draw, 80, 50, meta_lines[0], meta_font, header_color, 3)

    photo_w, photo_h, pad, caption_h = 640, 440, 22, 122
    card_w, card_h = photo_w + pad * 2, photo_h + pad + caption_h
    card = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle([0, 0, card_w - 1, card_h - 1], radius=12, fill=(255, 255, 255, 255))
    card.paste(_photo_or_placeholder(item, photo_w, photo_h, theme), (pad, pad))
    cdraw = ImageDraw.Draw(card)
    title_font, title_lines = fit_text(cdraw, copy.get("headline", ""), fonts["bold"], 46, 30, photo_w, 2, balance=True)
    pitch = line_pitch(title_font)
    ty = pad + photo_h + (caption_h - pitch * len(title_lines)) // 2 - 4
    for line in title_lines:
        cdraw.text((pad, ty), line, font=title_font, fill=(28, 29, 33))
        ty += pitch

    tilt = card.rotate(3.2, expand=True, resample=Image.Resampling.BICUBIC)
    x = (W - tilt.width) // 2
    y = 104
    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow_layer.paste((0, 0, 0, 120), (x + 6, y + 22), tilt.split()[3])
    canvas = overlay(canvas, soft_blur(shadow_layer, 24))
    canvas.paste(tilt, (x, y), tilt)

    price = item.get("price", "")
    if price:
        draw = ImageDraw.Draw(canvas)
        badge_font, badge_lines = fit_text(draw, price, fonts["bold"], 46, 26, 520, 1)
        text = badge_lines[0]
        bw = int(draw.textlength(text, font=badge_font) + 64)
        bx0 = (W - bw) // 2
        by1 = min(AREA_H - 34, y + tilt.height + 36 + BADGE_H)
        canvas = drop_shadow(canvas, (bx0, by1 - BADGE_H, bx0 + bw, by1), 34, blur=12, offset=(0, 8), alpha=90)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle([bx0, by1 - BADGE_H, bx0 + bw, by1], radius=34, fill=theme["accent"])
        draw.text((bx0 + 32, by1 - BADGE_H + 13), text, font=badge_font, fill=theme["on_accent"])
    draw_footer_bar(canvas, ImageDraw.Draw(canvas), theme, fonts)
    return canvas


def render_listing_band(item, copy, theme, fonts):
    """Full-bleed photo with a solid colour band: the title on the left, the price in big type on the right."""
    canvas = Image.new("RGB", (W, H), config.COLOR_WHITE)
    canvas.paste(_photo_or_placeholder(item, W, AREA_H, theme), (0, 0))
    band_h = 262
    band_top = AREA_H - band_h
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, band_top, W, AREA_H], fill=theme["accent"])
    draw.rectangle([0, band_top - 8, W, band_top - 1], fill=theme["accent_dark"])
    on = theme["on_accent"]

    left_w, right_x = 590, 690
    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 54, 32, left_w, 3, balance=True)
    pitch = line_pitch(title_font)
    meta_font, meta_lines = fit_text(draw, _meta_line(item), fonts["regular"], 30, 21, left_w, 2)
    meta_pitch = line_pitch(meta_font, 1.3)
    block_h = pitch * len(title_lines) + (14 + meta_pitch * len(meta_lines) if meta_lines else 0)
    y = band_top + (band_h - block_h) // 2
    for line in title_lines:
        draw.text((50, y), line, font=title_font, fill=on)
        y += pitch
    y += 14
    for line in meta_lines:
        draw.text((50, y), line, font=meta_font, fill=mix(on, theme["accent"], 0.18))
        y += meta_pitch

    price = item.get("price", "")
    if price:
        draw.line([(right_x - 28, band_top + 40), (right_x - 28, AREA_H - 40)], fill=mix(on, theme["accent"], 0.55), width=2)
        p_font, p_lines = fit_prefer_one_line(draw, price, fonts["bold"], 78, 40, 34, W - right_x - 50, band_h - 80)
        p_pitch = line_pitch(p_font, 1.1)
        y = band_top + (band_h - p_pitch * len(p_lines)) // 2
        for line in p_lines:
            draw.text((W - 50 - draw.textlength(line, font=p_font), y), line, font=p_font, fill=on)
            y += p_pitch
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_listing_tiles(item, copy, theme, fonts):
    """Photo on top with the title over it; below, tidy tiles for price, rooms and location."""
    paper = paper_for(theme)
    canvas = Image.new("RGB", (W, H), paper)
    photo_h = 560
    photo = _photo_or_placeholder(item, W, photo_h, theme)
    canvas.paste(photo, (0, 0))
    wash = scrim((W, 320), 0, 225)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.paste(wash, (0, photo_h - 320))
    canvas = overlay(canvas, layer)
    draw = ImageDraw.Draw(canvas)

    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 66, 34, W - 100, 2, balance=True)
    pitch = line_pitch(title_font)
    y = photo_h - 36 - pitch * len(title_lines)
    canvas = paint_lines(canvas, [(50, y + i * pitch, line, title_font, (255, 255, 255)) for i, line in enumerate(title_lines)],
                         shadow=True)
    draw = ImageDraw.Draw(canvas)

    rooms = _spec_line(item) or (str(item["highlights"][0]) if item.get("highlights") else "")
    tiles = [(label, value, kind) for label, value, kind in (
        ("PRICE", item.get("price", ""), "accent"), ("ROOMS" if _spec_line(item) else "FEATURE", rooms, "soft"),
        ("LOCATION", item.get("location", ""), "soft"),
    ) if value]
    if tiles:
        gap_x, left = 20, 50
        tile_w = (W - 2 * left - gap_x * (len(tiles) - 1)) // len(tiles)
        tile_top, tile_h = photo_h + 34, 150
        for i, (label, value, kind) in enumerate(tiles):
            x0 = left + i * (tile_w + gap_x)
            fill = theme["accent"] if kind == "accent" else mix((255, 255, 255), theme["accent"], 0.13)
            fg = theme["on_accent"] if kind == "accent" else ink_for(theme)
            sub = mix(fg, fill, 0.35)
            draw.rounded_rectangle([x0, tile_top, x0 + tile_w, tile_top + tile_h], radius=22, fill=fill)
            draw_tracked(draw, x0 + 26, tile_top + 20, label, _font(fonts["bold"], 22), sub, 4)
            value_h = tile_h - 58 - 22
            v_font, v_lines = fit_prefer_one_line(draw, str(value), fonts["bold"], 48, 28, 24, tile_w - 52, value_h)
            v_pitch = line_pitch(v_font, 1.15)
            vy = tile_top + 58 + max(0, (value_h - v_pitch * len(v_lines)) // 2)
            for line in v_lines:
                draw.text((x0 + 26, vy), line, font=v_font, fill=fg)
                vy += v_pitch

    chips = [_sentence_case(h) for h in (item.get("highlights") or []) if str(h) != rooms][:3]
    if chips:
        cx, cy = 50, photo_h + 34 + 150 + 34
        chip_font = _font(fonts["regular"], 26)
        for text in chips:
            _, lines = fit_text(draw, text, fonts["regular"], 26, 18, 300, 1)
            label = lines[0] if lines else text
            cw = int(draw.textlength(label, font=chip_font) + 44)
            if cx + cw > W - 50 or cy + 52 > AREA_H - 12:
                break
            draw.rounded_rectangle([cx, cy, cx + cw, cy + 52], radius=26, outline=theme["accent_dark"], width=2)
            draw.text((cx + 22, cy + 10), label, font=chip_font, fill=ink_for(theme))
            cx += cw + 14
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


# ---------------------------------------------------------------------------- sample "photo" for the style gallery

def sample_photo(theme: dict, size: tuple[int, int] = (W, AREA_H)) -> Image.Image:
    """A simple skyline illustration. Used ONLY in the style gallery, so layouts can be judged with a photo-like
    picture - never substituted for a real property's photo."""
    w, h = size
    img = vertical_gradient((w, h), mix(theme["gradient"][0], (255, 255, 255), 0.35), mix(theme["gradient"][1], (255, 255, 255), 0.1))
    draw = ImageDraw.Draw(img)
    sun_x, sun_y = int(w * 0.72), int(h * 0.34)
    draw.ellipse([sun_x - 90, sun_y - 90, sun_x + 90, sun_y + 90], fill=mix(theme["gradient"][0], (255, 255, 255), 0.7))
    base = h - 40
    seed = sum(ord(c) for c in theme.get("label", "x"))
    x = -20
    tone = mix(theme["bg_top"], (0, 0, 0), 0.1)
    while x < w:
        bw = 90 + (seed * (x + 31)) % 90
        bh = 160 + (seed * (x + 57)) % 330
        draw.rectangle([x, base - bh, x + bw, base], fill=mix(tone, theme["gradient"][1], 0.15 + ((x // 90) % 3) * 0.07))
        for wy in range(base - bh + 22, base - 20, 34):
            for wx in range(x + 14, x + bw - 14, 26):
                if (wx * 7 + wy * 3 + seed) % 5:
                    draw.rectangle([wx, wy, wx + 10, wy + 16], fill=mix(theme["accent"], (255, 255, 255), 0.55))
        x += bw + 6
    draw.rectangle([0, base, w, h], fill=mix(tone, (0, 0, 0), 0.3))
    return img


# ---------------------------------------------------------------------------- registration

pg.TEXT_RENDERERS.update({
    "editorial": render_text_editorial,
    "quote": render_text_quote,
    "blueprint": render_text_blueprint,
    "split": render_text_split,
    "aurora": render_text_aurora,
})
pg.TEXT_CARD_TEMPLATES.update({
    "editorial": "Editorial (paper look, big type)",
    "quote": "Quote (big quotation mark, centered)",
    "blueprint": "Blueprint (drafting grid, dark)",
    "split": "Split (colour block over dark)",
    "aurora": "Aurora (vivid colour, text on top)",
})
pg.LISTING_RENDERERS.update({
    "frame": render_listing_frame,
    "band": render_listing_band,
    "tiles": render_listing_tiles,
})
pg.LISTING_TEMPLATES.update({
    "frame": "Frame (tilted photo print)",
    "band": "Band (colour bar with big price)",
    "tiles": "Tiles (price, rooms, location)",
})



import poster_more  # noqa: E402,F401  (registers the second batch of layouts; needs the helpers defined above)
