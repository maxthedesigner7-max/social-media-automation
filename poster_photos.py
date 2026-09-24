"""The Photo layouts: text posts (tips, awareness posts, offers) over a photo of your own from the photo library.

    photo_story  the photo full-bleed, a dark wash rising from the bottom, the headline large above the footer
    photo_tint   the photo turned into the theme's colours (a duotone), the headline big in the middle
    photo_frost  the photo full-bleed with a frosted card holding the words
    photo_split  the photo above, the words on the theme's dark colour below

Which photo: the post's own choice, else one from the library picked by the post's id (photo_library.resolve). With no
photo at all they fall back to the theme's colours, so a post never fails for want of one.

They draw text the way Glass does (layout_text_block + draw_text_block, no letter-spacing), so they are right-to-left
aware and Arabic posters can use them.
"""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageOps

import photo_library
import poster_generator as pg
from poster_designs import AREA_H, overlay, scrim
from poster_generator import (
    H,
    W,
    _font,
    diagonal_gradient,
    draw_eyebrow,
    draw_footer_bar,
    draw_text_block,
    glass_panel,
    glow_orbs,
    layout_text_block,
    new_draw,
    panel_palette,
    vertical_gradient,
)

WHITE = (255, 255, 255)


def _mix(a, b, t: float):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def background(item: dict, width: int, height: int, theme: dict) -> tuple[Image.Image, bool]:
    """(the picture, whether it is a photo): the post's background photo fitted and improved to width x height, or
    the theme's own gradient when there is no photo (or it can't be read)."""
    if item.get("_photo_image") is not None:                 # a sample picture: only ever set by the style gallery
        return pg.cover_resize(item["_photo_image"], width, height), True
    path = photo_library.resolve(item)
    if path is not None:
        try:
            return pg.fit_photo(pg._open_photo(path), width, height), True
        except RuntimeError:
            pass
    gradient = diagonal_gradient((width, height), theme["gradient"])
    return glow_orbs(gradient, [(theme["accent"], (-140, -160, 420, 340)),
                                (theme["gradient"][0], (width - 480, height - 640, width + 140, height - 120))]), False


def _wash(height: int, top_alpha: int, bottom_alpha: int, top: int) -> Image.Image:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.paste(scrim((W, height), top_alpha, bottom_alpha), (0, top))
    return layer


def _chip(canvas: Image.Image, draw, label: str, fonts: dict, theme: dict, x: int, y: int, filled: bool = True):
    """A rounded label; against the right edge (x is then its right end) for Arabic. Returns the drawing surface."""
    font = _font(fonts["bold"], 28)
    text = label.upper()
    width = int(draw.textlength(text, font=font) + 56)
    left = x - width if getattr(draw, "rtl", False) else x
    if filled:
        draw.rounded_rectangle([left, y, left + width, y + 56], radius=28, fill=theme["accent"])
        draw.text((left + 28, y + 9), text, font=font, fill=theme["on_accent"])
    else:
        draw.rounded_rectangle([left, y, left + width, y + 56], radius=28, outline=WHITE, width=3)
        draw.text((left + 28, y + 9), text, font=font, fill=WHITE)


def _bar(draw, theme: dict, x: int, y: int, width: int = 96) -> None:
    left = x - width if getattr(draw, "rtl", False) else x
    draw.rounded_rectangle([left, y, left + width, y + 8], radius=4, fill=theme["accent"])


def render_text_photo_story(item, copy, eyebrow, theme, fonts):
    """The photo full-bleed, a dark wash rising from the bottom and the headline large above the footer."""
    photo, _ = background(item, W, AREA_H, theme)
    canvas = Image.new("RGB", (W, H), WHITE)
    canvas.paste(photo, (0, 0))
    canvas = overlay(canvas, _wash(760, 0, 238, AREA_H - 760))
    canvas = overlay(canvas, _wash(200, 110, 0, 0))                   # a light wash at the top keeps the chip legible
    draw = new_draw(canvas)
    edge = 72
    _chip(canvas, draw, eyebrow, fonts, theme, W - edge if getattr(draw, "rtl", False) else edge, 64)
    bottom, gap = AREA_H - 56, 28
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * edge, 560,
                              head=(100, 54, 4), body_cfg=(40, 28, 3), gap=gap)
    top = bottom - block["height"]
    _bar(draw, theme, W - edge if getattr(draw, "rtl", False) else edge, top - 40)
    draw_text_block(draw, block, edge, top, bottom, gap, WHITE, (234, 237, 244))
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_photo_tint(item, copy, eyebrow, theme, fonts):
    """The photo turned into the theme's colours, with the headline big in the middle."""
    photo, is_photo = background(item, W, AREA_H, theme)
    if is_photo:
        light = _mix(theme["accent"], WHITE, 0.4)
        photo = ImageOps.colorize(ImageOps.autocontrast(ImageOps.grayscale(photo), cutoff=1), black=theme["bg_top"],
                                  mid=theme["accent_dark"], white=light).convert("RGB")
    canvas = Image.new("RGB", (W, H), WHITE)
    canvas.paste(photo, (0, 0))
    canvas = overlay(canvas, Image.new("RGBA", (W, H), (0, 0, 0, 86)))
    draw = new_draw(canvas)
    edge = 84
    _chip(canvas, draw, eyebrow, fonts, theme, W - edge if getattr(draw, "rtl", False) else edge, 72, filled=False)
    top, bottom, gap = 190, AREA_H - 80, 34
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * edge, bottom - top,
                              head=(116, 58, 5), body_cfg=(44, 30, 3), gap=gap)
    draw_text_block(draw, block, edge, top, bottom, gap, WHITE, (255, 242, 234))
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_photo_frost(item, copy, eyebrow, theme, fonts):
    """The photo full-bleed with a frosted card, lighter or darker as the photo needs, holding the words."""
    photo, _ = background(item, W, AREA_H, theme)
    canvas = Image.new("RGB", (W, H), WHITE)
    canvas.paste(photo, (0, 0))
    box = (56, 356, W - 56, AREA_H - 44)
    light = glass_panel(canvas, box, radius=36, blur_radius=34)
    draw = new_draw(canvas)
    pad = 42
    colors = panel_palette(canvas, box, theme, light)
    draw_eyebrow(draw, eyebrow, _font(fonts["bold"], 30), colors["eyebrow"], box[0] + pad, box[2] - pad, box[1] + 34)
    _bar(draw, theme, box[2] - pad if getattr(draw, "rtl", False) else box[0] + pad, box[1] + 78)
    top, bottom, gap = box[1] + 100, box[3] - 36, 24
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, box[2] - box[0] - 2 * pad,
                              bottom - top, head=(84, 48, 4), body_cfg=(38, 28, 3), gap=gap)
    draw_text_block(draw, block, box[0] + pad, top, bottom, gap, colors["head"], colors["body"])
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_photo_split(item, copy, eyebrow, theme, fonts):
    """The photo above, the words below on the theme's dark colour, the label straddling the seam."""
    split = 520
    photo, _ = background(item, W, split, theme)
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    canvas.paste(photo, (0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, split, W, split + 9], fill=theme["accent"])
    draw = new_draw(canvas)
    edge = 72
    _chip(canvas, draw, eyebrow, fonts, theme, W - edge if getattr(draw, "rtl", False) else edge, split - 28)
    top, bottom, gap = split + 64, AREA_H - 44, 24
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 2 * edge, bottom - top,
                              head=(86, 48, 3), body_cfg=(38, 28, 3), gap=gap)
    draw_text_block(draw, block, edge, top, bottom, gap, WHITE, (208, 214, 226))
    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


PHOTO_LAYOUTS = {
    "photo_story": (render_text_photo_story, "Photo story (photo, headline at the bottom)"),
    "photo_tint": (render_text_photo_tint, "Photo tint (photo in the theme's colours)"),
    "photo_frost": (render_text_photo_frost, "Photo frost (frosted card over the photo)"),
    "photo_split": (render_text_photo_split, "Photo split (photo above, words below)"),
}

pg.TEXT_RENDERERS.update({key: render for key, (render, _) in PHOTO_LAYOUTS.items()})
pg.TEXT_CARD_TEMPLATES.update({key: label for key, (_, label) in PHOTO_LAYOUTS.items()})
