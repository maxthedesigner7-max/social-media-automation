"""Renders branded 1080x1080 Facebook posters with Pillow.

No AI image generation involved - every poster is composed from the real
Swiss Properties LLC logo, chosen color theme/font, and whatever text the
caller supplies. That keeps output on-brand and avoids AI-generated images
with garbled or fabricated text.

Each item can pick its own "template" (layout), "theme" (color palette) and
"font" (typeface pairing) - see THEMES / FONT_PAIRS / TEMPLATES below. All
three are optional per item; unset falls back to the brand default.

Text never gets silently cut off: headlines/bodies shrink to fit their box
(down to a readable minimum) and only then end in an ellipsis.
"""
from __future__ import annotations

import contextvars
import re
import sys
import zlib
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

import arabic
import config
import permits
import store

W, H = config.POSTER_SIZE

# Each typeface is searched for on macOS, Windows, then Linux (Liberation is
# metric-compatible with Arial; the GitHub Actions runner has it - the
# workflow also installs it explicitly). If nothing is found Pillow's built-in
# font is used, so a poster always renders, just less pretty.
_LIBERATION = "/usr/share/fonts/truetype/liberation"
_LIBERATION2 = "/usr/share/fonts/truetype/liberation2"
_DEJAVU = "/usr/share/fonts/truetype/dejavu"
_MAC = "/System/Library/Fonts/Supplemental"
_WIN = "C:/Windows/Fonts"

_FONT_SEARCH = {
    "arial": {
        "bold": [f"{_MAC}/Arial Bold.ttf", f"{_WIN}/arialbd.ttf", f"{_LIBERATION}/LiberationSans-Bold.ttf",
                 f"{_LIBERATION2}/LiberationSans-Bold.ttf", f"{_DEJAVU}/DejaVuSans-Bold.ttf"],
        "regular": [f"{_MAC}/Arial.ttf", f"{_WIN}/arial.ttf", f"{_LIBERATION}/LiberationSans-Regular.ttf",
                    f"{_LIBERATION2}/LiberationSans-Regular.ttf", f"{_DEJAVU}/DejaVuSans.ttf"],
    },
    "georgia": {
        "bold": [f"{_MAC}/Georgia Bold.ttf", f"{_WIN}/georgiab.ttf", f"{_LIBERATION}/LiberationSerif-Bold.ttf",
                 f"{_LIBERATION2}/LiberationSerif-Bold.ttf", f"{_DEJAVU}/DejaVuSerif-Bold.ttf"],
        "regular": [f"{_MAC}/Georgia.ttf", f"{_WIN}/georgia.ttf", f"{_LIBERATION}/LiberationSerif-Regular.ttf",
                    f"{_LIBERATION2}/LiberationSerif-Regular.ttf", f"{_DEJAVU}/DejaVuSerif.ttf"],
    },
    "trebuchet": {
        "bold": [f"{_MAC}/Trebuchet MS Bold.ttf", f"{_WIN}/trebucbd.ttf", f"{_LIBERATION}/LiberationSans-Bold.ttf",
                 f"{_LIBERATION2}/LiberationSans-Bold.ttf", f"{_DEJAVU}/DejaVuSans-Bold.ttf"],
        "regular": [f"{_MAC}/Trebuchet MS.ttf", f"{_WIN}/trebuc.ttf", f"{_LIBERATION}/LiberationSans-Regular.ttf",
                    f"{_LIBERATION2}/LiberationSans-Regular.ttf", f"{_DEJAVU}/DejaVuSans.ttf"],
    },
}
_FONT_LABELS = {"arial": "Arial (default)", "georgia": "Georgia (serif)", "trebuchet": "Trebuchet (friendly)"}


_SYS = "/System/Library/Fonts"


def _face_index(path: str, styles: tuple[str, ...]) -> int | None:
    """Which face inside a .ttc collection has one of these style names (tried in order)."""
    for wanted in styles:
        for index in range(40):
            try:
                face = ImageFont.truetype(path, 12, index=index)
            except OSError:
                break
            if face.getname()[1] == wanted:
                return index
    return None


def _first_existing(candidates: list) -> str:
    """First usable font. A candidate is a file path, or (path-to-.ttc, (style names...)) which resolves to
    'path#face-index'."""
    for candidate in candidates:
        if isinstance(candidate, tuple):
            path, styles = candidate
            if Path(path).is_file() and (index := _face_index(path, styles)) is not None:
                return f"{path}#{index}"
        elif Path(candidate).is_file():
            return candidate
    return ""


def _collection(file: str, bold: tuple[str, ...], regular: tuple[str, ...],
                sans: bool = True, root: str = _MAC) -> dict:
    """Search lists for a typeface that ships as a macOS .ttc collection, with a Linux fallback."""
    family = "Sans" if sans else "Serif"
    fallback_bold = [f"{_LIBERATION}/Liberation{family}-Bold.ttf", f"{_DEJAVU}/DejaVu{family}-Bold.ttf"]
    fallback_regular = [f"{_LIBERATION}/Liberation{family}-Regular.ttf", f"{_DEJAVU}/DejaVu{family}.ttf"]
    path = f"{root}/{file}"
    return {"bold": [(path, bold), *fallback_bold], "regular": [(path, regular), *fallback_regular]}


_FONT_SEARCH.update({
    "futura": _collection("Futura.ttc", ("Bold",), ("Medium",)),
    "avenir": _collection("Avenir Next.ttc", ("Demi Bold", "Bold"), ("Regular",), root=_SYS),
    "baskerville": _collection("Baskerville.ttc", ("Bold",), ("Regular",), sans=False),
    # Didot's hairlines vanish at body sizes, so its text face is Baskerville (a classic Didone + transitional pairing).
    "didot": {**_collection("Didot.ttc", ("Bold",), ("Regular",), sans=False),
              "regular": [(f"{_MAC}/Baskerville.ttc", ("Regular",)), f"{_LIBERATION}/LiberationSerif-Regular.ttf",
                          f"{_DEJAVU}/DejaVuSerif.ttf"]},
    "rockwell": _collection("Rockwell.ttc", ("Bold",), ("Regular",), sans=False),
    "impact": {
        "bold": [f"{_MAC}/Impact.ttf", f"{_WIN}/impact.ttf",
                 f"{_LIBERATION}/LiberationSans-Bold.ttf", f"{_DEJAVU}/DejaVuSans-Bold.ttf"],
        "regular": [f"{_MAC}/Arial.ttf", f"{_WIN}/arial.ttf",
                    f"{_LIBERATION}/LiberationSans-Regular.ttf", f"{_DEJAVU}/DejaVuSans.ttf"],
    },
})
_FONT_LABELS.update({
    "futura": "Futura (modern geometric)", "avenir": "Avenir (clean modern)", "didot": "Didot (elegant serif)",
    "baskerville": "Baskerville (classic serif)", "rockwell": "Rockwell (friendly slab)",
    "impact": "Impact (bold poster)",
})

FONT_PAIRS = {
    key: {"label": _FONT_LABELS[key], "bold": _first_existing(v["bold"]), "regular": _first_existing(v["regular"])}
    for key, v in _FONT_SEARCH.items()
}
DEFAULT_FONT = "arial"

# accent: the brand-color element (eyebrow text, price badge, accent line,
# "bold" template's fill). on_accent: text color used ON TOP of an
# accent-filled badge - dark for light accents, white for saturated ones.
THEMES = {
    "orange": {
        "label": "Swiss Orange (default)",
        "accent": (255, 69, 0), "accent_dark": (230, 62, 0), "on_accent": (255, 255, 255),
        "bg_top": (17, 24, 39), "bg_bottom": (10, 14, 22),
        "gradient": [(255, 145, 82), (255, 69, 0), (94, 18, 56)],
    },
    "navy_gold": {
        "label": "Navy & Gold",
        "accent": (198, 161, 91), "accent_dark": (163, 130, 64), "on_accent": (20, 20, 20),
        "bg_top": (10, 20, 35), "bg_bottom": (5, 10, 20),
        "gradient": [(126, 104, 201), (44, 54, 110), (10, 14, 28)],
    },
    "emerald": {
        "label": "Emerald",
        "accent": (16, 185, 129), "accent_dark": (5, 150, 105), "on_accent": (4, 32, 24),
        "bg_top": (6, 35, 28), "bg_bottom": (3, 20, 16),
        "gradient": [(102, 235, 184), (16, 150, 105), (5, 40, 45)],
    },
    "charcoal": {
        "label": "Charcoal Mono",
        "accent": (229, 231, 235), "accent_dark": (200, 203, 209), "on_accent": (20, 20, 20),
        "bg_top": (30, 30, 32), "bg_bottom": (15, 15, 17),
        "gradient": [(158, 161, 168), (70, 72, 78), (18, 18, 20)],
    },
}
THEMES.update({
    "royal": {
        "label": "Royal Violet",
        "accent": (168, 85, 247), "accent_dark": (126, 34, 206), "on_accent": (255, 255, 255),
        "bg_top": (30, 14, 58), "bg_bottom": (14, 6, 30),
        "gradient": [(216, 180, 254), (139, 92, 246), (30, 10, 64)],
    },
    "ocean": {
        "label": "Ocean Blue",
        "accent": (14, 165, 233), "accent_dark": (3, 105, 161), "on_accent": (5, 24, 44),
        "bg_top": (7, 33, 54), "bg_bottom": (4, 18, 32),
        "gradient": [(125, 211, 252), (14, 116, 190), (6, 28, 60)],
    },
    "sunset": {
        "label": "Sunset Rose",
        "accent": (244, 63, 94), "accent_dark": (190, 18, 60), "on_accent": (255, 255, 255),
        "bg_top": (46, 16, 32), "bg_bottom": (24, 8, 20),
        "gradient": [(253, 186, 116), (244, 63, 94), (76, 17, 80)],
    },
    "midnight": {
        "label": "Midnight Indigo",
        "accent": (99, 102, 241), "accent_dark": (67, 56, 202), "on_accent": (255, 255, 255),
        "bg_top": (12, 14, 32), "bg_bottom": (6, 7, 18),
        "gradient": [(129, 140, 248), (49, 46, 129), (8, 8, 24)],
    },
    "terracotta": {
        "label": "Terracotta",
        "accent": (205, 105, 60), "accent_dark": (160, 72, 32), "on_accent": (255, 255, 255),
        "bg_top": (44, 26, 18), "bg_bottom": (24, 14, 10),
        "gradient": [(251, 191, 146), (205, 105, 60), (66, 30, 20)],
    },
    "lime": {
        "label": "Fresh Lime",
        "accent": (163, 230, 53), "accent_dark": (101, 163, 13), "on_accent": (20, 30, 5),
        "bg_top": (14, 26, 12), "bg_bottom": (8, 16, 8),
        "gradient": [(217, 249, 157), (101, 163, 13), (10, 30, 14)],
    },
})
DEFAULT_THEME = "orange"

TEXT_CARD_TEMPLATES = {
    "glass": "Glass (frosted panel, rich gradient - default)",
    "classic": "Classic (eyebrow + centered text)",
    "bold": "Bold (full-color, huge headline)",
}
LISTING_TEMPLATES = {
    "glass": "Glass (frosted detail panel - default)",
    "classic": "Classic (photo + detail card)",
    "magazine": "Magazine (full photo, text overlay)",
}
DEFAULT_TEMPLATE = "glass"


def theme_for(item: dict) -> dict:
    return THEMES.get(item.get("theme"), THEMES[DEFAULT_THEME])


def fonts_for(item: dict) -> dict:
    return FONT_PAIRS.get(item.get("font"), FONT_PAIRS[DEFAULT_FONT])


@lru_cache(maxsize=256)
def _font(path: str, size: int) -> ImageFont.FreeTypeFont:
    """`path` may be 'file.ttc#3' to pick face 3 of a font collection."""
    if path:
        file, _, index = path.partition("#")
        try:
            return ImageFont.truetype(file, size, index=int(index) if index else 0)
        except OSError:
            pass
    return ImageFont.load_default(size)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """Greedy word wrap. A single word wider than the box (a long URL, say) is broken by character."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
            continue
        if current:
            lines.append(current)
        current = ""
        while draw.textlength(word, font=font) > max_width and len(word) > 1:
            low, high = 1, len(word) - 1  # longest prefix that fits, by binary search
            while low < high:
                mid = (low + high + 1) // 2
                if draw.textlength(word[:mid], font=font) <= max_width:
                    low = mid
                else:
                    high = mid - 1
            lines.append(word[:low])
            word = word[low:]
        current = word
    if current:
        lines.append(current)
    return lines


def _ellipsize(draw: ImageDraw.ImageDraw, line: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    """The longest start of `line` that still fits with an ellipsis after it (binary search - `line` can be
    thousands of characters when a very long text is being cut down)."""
    low, high = 0, len(line)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(line[:mid].rstrip() + "…", font=font) <= max_width:
            low = mid
        else:
            high = mid - 1
    return line[:low].rstrip() + "…"


def fit_text(draw: ImageDraw.ImageDraw, text: str, font_path: str, start_size: int, min_size: int,
             max_width: int, max_lines: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """Largest font size (start_size down to min_size) at which `text` wraps into
    at most `max_lines` lines. If it still doesn't fit at min_size, the last
    line ends in an ellipsis - text is shortened visibly, never dropped silently."""
    size = start_size
    while True:
        font = _font(font_path, size)
        lines = wrap_text(draw, text, font, max_width)
        if len(lines) <= max_lines:
            return font, lines
        if size <= min_size:
            break
        size = max(min_size, size - 2)
    kept = lines[:max_lines]
    kept[-1] = _ellipsize(draw, kept[-1] + " " + " ".join(lines[max_lines:]), font, max_width)
    return font, kept


def line_pitch(font: ImageFont.FreeTypeFont, ratio: float = 1.18) -> int:
    return round(font.size * ratio)


def layout_text_block(draw: ImageDraw.ImageDraw, headline: str, body: str, fonts: dict, max_w: int, avail_h: int,
                      head: tuple[int, int, int], body_cfg: tuple[int, int, int], gap: int) -> dict:
    """Fit a headline + body pair into a box: shrinks both (never below their
    minimums) until they satisfy the line limits AND the available height.
    head / body_cfg are (start_size, min_size, max_lines)."""
    h_size, b_size = head[0], body_cfg[0]
    while True:
        hf, hl = fit_text(draw, headline, fonts["bold"], h_size, head[1], max_w, head[2])
        bf, bl = fit_text(draw, body, fonts["regular"], b_size, body_cfg[1], max_w, body_cfg[2])
        h_pitch, b_pitch = line_pitch(hf), line_pitch(bf, 1.35)
        content_h = len(hl) * h_pitch + (gap + len(bl) * b_pitch if bl else 0)
        if content_h <= avail_h or (h_size <= head[1] and b_size <= body_cfg[1]):
            return {"head_font": hf, "head_lines": hl, "head_pitch": h_pitch,
                    "body_font": bf, "body_lines": bl, "body_pitch": b_pitch, "height": content_h,
                    "rtl": bool(getattr(draw, "rtl", False)), "max_w": max_w}
        h_size, b_size = max(head[1], h_size - 2), max(body_cfg[1], b_size - 1)


def draw_text_block(draw: ImageDraw.ImageDraw, block: dict, x: int, top: int, bottom: int, gap: int,
                    head_fill, body_fill) -> None:
    """Draws a layout_text_block() result vertically centered between top and bottom."""
    y = max(top, top + (bottom - top - block["height"]) // 2)
    right = x + block.get("max_w", 0)  # right-to-left text lines up on the right edge of the block

    def put(line: str, font, fill) -> None:
        left = right - draw.textlength(line, font=font) if block.get("rtl") else x
        draw.text((left, y), line, font=font, fill=fill)

    for line in block["head_lines"]:
        put(line, block["head_font"], head_fill)
        y += block["head_pitch"]
    if block["body_lines"]:
        y += gap
        for line in block["body_lines"]:
            put(line, block["body_font"], body_fill)
            y += block["body_pitch"]


def vertical_gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    w, h = size
    base = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(h - 1, 1)
        r = round(top[0] + (bottom[0] - top[0]) * t)
        g = round(top[1] + (bottom[1] - top[1]) * t)
        b = round(top[2] + (bottom[2] - top[2]) * t)
        base.putpixel((0, y), (r, g, b))
    return base.resize((w, h))


def diagonal_gradient(size: tuple[int, int], colors: list[tuple[int, int, int]]) -> Image.Image:
    """Smooth 3-color diagonal blend: colors[0] top-left, colors[2] bottom-right,
    colors[1] along the anti-diagonal. Cheap trick: paint a 2x2 image and let
    bicubic upscaling do the blending - looks like a proper mesh gradient."""
    base = Image.new("RGB", (2, 2))
    base.putpixel((0, 0), colors[0])
    base.putpixel((1, 1), colors[2])
    base.putpixel((1, 0), colors[1])
    base.putpixel((0, 1), colors[1])
    return base.resize(size, Image.BICUBIC)


def soft_blur(image: Image.Image, radius: float) -> Image.Image:
    """Gaussian blur, done on a shrunken copy for big radii (a 100px blur of a 1080px poster is otherwise the
    slowest thing in the whole renderer, and at that softness nobody can tell the difference)."""
    if radius < 16:
        return image.filter(ImageFilter.GaussianBlur(radius))
    factor = 4 if radius >= 40 else 2
    small = image.resize((image.width // factor, image.height // factor), Image.BILINEAR)
    return small.filter(ImageFilter.GaussianBlur(radius / factor)).resize(image.size, Image.BICUBIC)


def glass_panel(canvas: Image.Image, box: tuple[int, int, int, int], radius: int = 32,
                 blur_radius: int = 32, tint_alpha: int = 50) -> None:
    """Frosted-glass effect in place on an RGB canvas: blurs whatever is
    currently behind `box`, tints it translucent white, and clips to rounded
    corners - the whole visual trick behind glassmorphism in three steps."""
    x0, y0, x1, y1 = box
    region = canvas.crop(box).convert("RGBA")
    blurred = region.filter(ImageFilter.GaussianBlur(blur_radius))
    tint = Image.new("RGBA", blurred.size, (255, 255, 255, tint_alpha))
    glass = Image.alpha_composite(blurred, tint).convert("RGB")

    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, x1 - x0 - 1, y1 - y0 - 1], radius=radius, fill=255)
    canvas.paste(glass, (x0, y0), mask)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(box, radius=radius, outline=(255, 255, 255), width=2)


def readable_on_light(color: tuple[int, int, int]) -> tuple[int, int, int]:
    """The glass panel is always light (white-tinted), regardless of theme -
    a theme accent that's itself light (e.g. Charcoal Mono's) would vanish on
    it, so darken anything too light to read reliably."""
    luminance = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
    if luminance <= 140:
        return color
    return tuple(int(c * 0.35) for c in color)


def panel_palette(canvas: Image.Image, box: tuple[int, int, int, int], theme: dict) -> dict:
    """Text colors for a frosted panel that stay readable whatever is behind it.

    The glass tint is only ~20% white, so over a dark theme or a dark photo the
    panel itself is dark - fixed dark text would vanish. Measure the finished
    panel's brightness and pick dark or light text (and eyebrow) to match."""
    mean = ImageStat.Stat(canvas.crop(box).convert("L").resize((48, 48))).mean[0]
    if mean >= 135:
        return {"dark": False, "head": (26, 27, 30), "body": (60, 61, 67), "meta": (70, 71, 77),
                "eyebrow": readable_on_light(theme["accent_dark"])}
    return {"dark": True, "head": (255, 255, 255), "body": (228, 230, 236), "meta": (232, 234, 238),
            "eyebrow": (255, 255, 255)}


def glow_orbs(canvas: Image.Image, spots: list[tuple[tuple[int, int, int], tuple[int, int, int, int]]]) -> Image.Image:
    """Soft blurred color blooms behind the glass panel - spots: [(color, bbox), ...]."""
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    for color, bbox in spots:
        draw.ellipse(bbox, fill=(*color, 140))
    glow = soft_blur(glow, 90)
    return Image.alpha_composite(canvas.convert("RGBA"), glow).convert("RGB")


def cover_resize(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    scale = max(target_w / img.width, target_h / img.height)
    new_size = (round(img.width * scale), round(img.height * scale))
    img = img.resize(new_size, Image.LANCZOS)
    left = (img.width - target_w) // 2
    top = (img.height - target_h) // 2
    return img.crop((left, top, left + target_w, top + target_h))


def paste_logo(canvas: Image.Image, box_left: int, box_top: int, box_w: int, box_h: int) -> None:
    logo = Image.open(config.LOGO_PATH).convert("RGBA")
    scale = min(box_w / logo.width, box_h / logo.height)
    logo = logo.resize((round(logo.width * scale), round(logo.height * scale)), Image.LANCZOS)
    canvas.paste(logo, (box_left, box_top + (box_h - logo.height) // 2), logo)


_permit_line: contextvars.ContextVar[str] = contextvars.ContextVar("permit_line", default="")
_rtl: contextvars.ContextVar[bool] = contextvars.ContextVar("poster_rtl", default=False)


def new_draw(canvas: Image.Image) -> ImageDraw.ImageDraw:
    """A drawing surface for a poster: shapes and right-aligns Arabic while an Arabic poster is being drawn."""
    return arabic.ArabicDraw(canvas) if _rtl.get() else ImageDraw.Draw(canvas)


def draw_eyebrow(draw: ImageDraw.ImageDraw, text: str, font, fill, left: int, right: int, y: int) -> None:
    """The small label above a headline: at the left margin, or against the right margin for Arabic."""
    label = text.upper()
    x = right - draw.textlength(label, font=font) if getattr(draw, "rtl", False) else left
    draw.text((x, y), label, font=font, fill=fill)


def draw_footer_bar(canvas: Image.Image, draw: ImageDraw.ImageDraw, theme: dict, fonts: dict) -> None:
    """White contact strip shared by every layout: logo + phone/website.

    Stays neutral regardless of theme - the logo's own colors are fixed, and
    keeping this bar consistent avoids clashing with whatever accent is
    chosen for the rest of the poster.
    """
    bar_h = 150
    bar_top = H - bar_h
    draw.rectangle([0, bar_top, W, H], fill=config.COLOR_WHITE)
    draw.rectangle([0, bar_top, W, bar_top + 4], fill=theme["accent"])

    paste_logo(canvas, 40, bar_top + 20, 260, bar_h - 40)

    contact_font = _font(fonts["bold"], 26)
    sub_font = _font(fonts["regular"], 22)
    right_x = W - 40
    line1 = config.PHONE
    line2 = f"{config.WEBSITE}  ·  {config.EMAIL}"
    w1 = draw.textlength(line1, font=contact_font)
    w2 = draw.textlength(line2, font=sub_font)
    permit = _permit_line.get()
    up = 14 if permit else 0  # make room for the permit line under the contact details
    draw.text((right_x - w1, bar_top + 38 - up), line1, font=contact_font, fill=config.COLOR_NAVY)
    draw.text((right_x - w2, bar_top + 78 - up), line2, font=sub_font, fill=(90, 90, 90))
    if permit:
        permit_font = _font(fonts["regular"], 24)
        draw.text((right_x - draw.textlength(permit, font=permit_font), bar_top + 108), permit, font=permit_font,
                  fill=(60, 60, 60))


def render_text_card_classic(item: dict, copy: dict, eyebrow: str, theme: dict, fonts: dict) -> Image.Image:
    """Dark gradient card, eyebrow label, vertically-centered headline + body."""
    canvas = vertical_gradient((W, H), theme["bg_top"], theme["bg_bottom"])
    draw = new_draw(canvas)

    draw.rectangle([0, 0, W, 14], fill=theme["accent"])
    draw_eyebrow(draw, eyebrow, _font(fonts["bold"], 30), theme["accent"], 60, W - 60, 90)

    top, bottom, gap = 200, H - 150 - 40, 30
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 120, bottom - top,
                              head=(64, 40, 5), body_cfg=(32, 24, 6), gap=gap)
    draw_text_block(draw, block, 60, top, bottom, gap, config.COLOR_WHITE, (210, 214, 222))

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_card_bold(item: dict, copy: dict, eyebrow: str, theme: dict, fonts: dict) -> Image.Image:
    """Full-color accent background, huge headline - punchier/louder alternative."""
    canvas = Image.new("RGB", (W, H), theme["accent"])
    draw = new_draw(canvas)

    draw_eyebrow(draw, eyebrow, _font(fonts["bold"], 26), theme["on_accent"], 60, W - 60, 70)

    top, bottom, gap = 150, H - 150 - 40, 26
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts, W - 120, bottom - top,
                              head=(76, 46, 5), body_cfg=(30, 22, 5), gap=gap)
    body_color = theme["on_accent"] if theme["on_accent"] != (255, 255, 255) else (255, 240, 235)
    draw_text_block(draw, block, 60, top, bottom, gap, theme["on_accent"], body_color)

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_text_card_glass(item: dict, copy: dict, eyebrow: str, theme: dict, fonts: dict) -> Image.Image:
    """Frosted glass panel floating over a rich diagonal gradient with soft
    color blooms behind it - the default look."""
    gradient = theme["gradient"]
    canvas = diagonal_gradient((W, H), gradient)
    canvas = glow_orbs(canvas, [
        (theme["accent"], (-140, -160, 420, 340)),
        (gradient[0], (W - 480, H - 640, W + 140, H - 120)),
    ])

    panel_box = (56, 150, W - 56, H - 150 - 40)
    glass_panel(canvas, panel_box, radius=36, blur_radius=34, tint_alpha=54)
    draw = new_draw(canvas)

    pad = 42
    colors = panel_palette(canvas, panel_box, theme)
    draw_eyebrow(draw, eyebrow, _font(fonts["bold"], 27), colors["eyebrow"], panel_box[0] + pad, panel_box[2] - pad,
                 panel_box[1] + 36)
    if colors["dark"]:  # white eyebrow keeps it legible; a short accent bar keeps the theme color present
        bar_x = (panel_box[2] - pad - 64) if getattr(draw, "rtl", False) else panel_box[0] + pad
        bar_y = panel_box[1] + 78
        draw.rounded_rectangle([bar_x, bar_y, bar_x + 64, bar_y + 5], radius=2, fill=theme["accent"])

    top, bottom, gap = panel_box[1] + 96, panel_box[3] - 40, 24
    block = layout_text_block(draw, copy.get("headline", ""), copy.get("body", ""), fonts,
                              (panel_box[2] - panel_box[0]) - pad * 2, bottom - top,
                              head=(56, 38, 5), body_cfg=(30, 22, 5), gap=gap)
    draw_text_block(draw, block, panel_box[0] + pad, top, bottom, gap, colors["head"], colors["body"])

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def _open_photo(path: Path) -> Image.Image:
    """Load an uploaded photo upright: phones store portrait shots sideways plus an
    EXIF 'rotate me' flag that a plain Image.open() ignores."""
    try:
        with Image.open(path) as img:
            if img.format == "JPEG":
                img.draft("RGB", (W * 2, H * 2))  # decode big JPEGs at reduced size - much faster
            return ImageOps.exif_transpose(img).convert("RGB")
    except (OSError, Image.DecompressionBombError) as e:
        raise RuntimeError(f"Photo {path.name} could not be read ({e}). Re-upload it as a JPEG or PNG.") from e


def _listing_cover_photo(item: dict) -> Path:
    cover = item.get("photo") or next(iter(item.get("photos") or []), "")
    return config.BASE_DIR / cover if cover else Path("")


def _cover_photo(item: dict, width: int, height: int) -> Image.Image | None:
    """The listing's cover photo cropped to width x height, or None (-> gradient placeholder)."""
    if item.get("_photo_image") is not None:  # in-memory sample picture, only ever set by the style gallery
        return cover_resize(item["_photo_image"], width, height)
    path = _listing_cover_photo(item)
    if not path.is_file():
        if path != Path(""):  # a photo was set but the file isn't there - worth knowing about
            print(f"WARNING: photo {path} not found - using the placeholder background.", file=sys.stderr)
        return None
    return cover_resize(_open_photo(path), width, height)


BADGE_H = 68  # price badge: 36px text + 16px padding top and bottom


def _draw_price_badge(draw: ImageDraw.ImageDraw, price: str, x: int, bottom_y: int, theme: dict, fonts: dict,
                      max_w: int = W - 80) -> None:
    if not price:
        return
    pad_x, pad_y = 26, 16
    badge_font, lines = fit_text(draw, price, fonts["bold"], 36, 22, max_w - pad_x * 2, 1)
    text = lines[0] if lines else price
    badge_w = int(draw.textlength(text, font=badge_font) + pad_x * 2)
    draw.rounded_rectangle([x, bottom_y - BADGE_H, x + badge_w, bottom_y], radius=14, fill=theme["accent"])
    draw.text((x + pad_x, bottom_y - BADGE_H + pad_y), text, font=badge_font, fill=theme["on_accent"])


def _spec_line(item: dict) -> str:
    beds, baths = item.get("bedrooms"), item.get("bathrooms")
    if beds or baths:
        return "  ·  ".join(filter(None, [f"{beds} Bed" if beds else "", f"{baths} Bath" if baths else ""]))
    return ""


def _meta_line(item: dict) -> str:
    bits = [b for b in (item.get("location", ""), _spec_line(item)) if b]
    return "   •   ".join(bits)


def render_listing_classic(item: dict, copy: dict, theme: dict, fonts: dict) -> Image.Image:
    """Photo up top, white detail card below - the original layout."""
    canvas = Image.new("RGB", (W, H), config.COLOR_WHITE)
    draw = ImageDraw.Draw(canvas)

    photo_h = 620
    photo = _cover_photo(item, W, photo_h)
    if photo is not None:
        canvas.paste(photo, (0, 0))
        scrim = Image.new("RGBA", (W, 180), (0, 0, 0, 120))
        canvas.paste(Image.alpha_composite(photo.crop((0, photo_h - 180, W, photo_h)).convert("RGBA"), scrim),
                     (0, photo_h - 180))
    else:
        canvas.paste(vertical_gradient((W, photo_h), theme["accent_dark"], theme["bg_bottom"]), (0, 0))

    _draw_price_badge(draw, item.get("price", ""), 40, photo_h - 30, theme, fonts)

    panel_top = photo_h + 24
    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 46, 30, W - 80, 2)
    pitch = line_pitch(title_font)
    for i, line in enumerate(title_lines):
        draw.text((40, panel_top + i * pitch), line, font=title_font, fill=config.COLOR_NAVY)

    meta_y = panel_top + pitch * len(title_lines) + 14
    location = item.get("location", "")
    if location:
        meta_font, loc_lines = fit_text(draw, location, fonts["regular"], 30, 22, W - 64 - 40, 1)
        draw.ellipse([40, meta_y + 8, 52, meta_y + 20], fill=theme["accent"])
        draw.text((64, meta_y), loc_lines[0], font=meta_font, fill=(80, 80, 80))

    next_y = meta_y + 42
    spec_line = _spec_line(item)
    if spec_line:
        draw.text((64, next_y), spec_line, font=_font(fonts["regular"], 30), fill=(80, 80, 80))
        next_y += 44

    line_h = 38
    next_y += 14
    footer_margin = H - 150 - 12
    max_highlights = max(0, (footer_margin - next_y) // line_h)
    for highlight in item.get("highlights", [])[:max_highlights]:
        hl_font, hl_lines = fit_text(draw, str(highlight), fonts["regular"], 26, 18, W - 64 - 40, 1)
        if not hl_lines:
            continue
        draw.ellipse([44, next_y + 6, 54, next_y + 16], fill=config.COLOR_NAVY)
        draw.text((64, next_y), hl_lines[0], font=hl_font, fill=(60, 60, 60))
        next_y += line_h

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_listing_magazine(item: dict, copy: dict, theme: dict, fonts: dict) -> Image.Image:
    """Full-bleed photo with all text overlaid near the bottom - editorial feel."""
    photo_h = H - 150
    canvas = Image.new("RGB", (W, H), config.COLOR_WHITE)
    draw = ImageDraw.Draw(canvas)

    photo = _cover_photo(item, W, photo_h)
    if photo is None:
        photo = vertical_gradient((W, photo_h), theme["accent_dark"], theme["bg_bottom"])
    canvas.paste(photo, (0, 0))

    # Measure the text block bottom-up first, so the scrim can be sized to
    # exactly cover it regardless of how many title lines/highlights there are.
    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 50, 32, W - 80, 2)
    title_pitch = line_pitch(title_font)
    meta_font, meta_lines = fit_text(draw, _meta_line(item), fonts["regular"], 28, 20, W - 80, 1)
    meta_line = meta_lines[0] if meta_lines else ""

    price = item.get("price", "")
    badge_h = BADGE_H if price else 0
    bottom_margin = 34
    gap = 14
    title_h = len(title_lines) * title_pitch
    meta_h = 36 if meta_line else 0

    block_h = title_h + (gap + meta_h if meta_line else 0) + (gap + badge_h if price else 0)
    scrim_h = min(photo_h, block_h + bottom_margin + 120)

    scrim_col = Image.new("RGBA", (1, scrim_h))
    for y in range(scrim_h):
        scrim_col.putpixel((0, y), (0, 0, 0, int(215 * (y / scrim_h) ** 1.4)))
    scrim = scrim_col.resize((W, scrim_h))
    region = photo.crop((0, photo_h - scrim_h, W, photo_h)).convert("RGBA")
    canvas.paste(Image.alpha_composite(region, scrim), (0, photo_h - scrim_h))

    # Now draw bottom-up: price badge, then specs, then title.
    y_cursor = photo_h - bottom_margin
    if price:
        _draw_price_badge(draw, price, 40, y_cursor, theme, fonts)
        y_cursor -= badge_h + gap
    if meta_line:
        draw.text((40, y_cursor - meta_h + 6), meta_line, font=meta_font, fill=(230, 230, 230))
        y_cursor -= meta_h + gap
    y_cursor -= title_h
    for i, line in enumerate(title_lines):
        draw.text((40, y_cursor + i * title_pitch), line, font=title_font, fill=config.COLOR_WHITE)

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


def render_listing_glass(item: dict, copy: dict, theme: dict, fonts: dict) -> Image.Image:
    """Full photo (or rich gradient placeholder) with a frosted glass detail
    panel near the bottom - the default look for listings."""
    photo_h = H - 150
    canvas = Image.new("RGB", (W, H), config.COLOR_WHITE)

    photo = _cover_photo(item, W, photo_h)
    if photo is None:
        photo = diagonal_gradient((W, photo_h), theme["gradient"])
    canvas.paste(photo, (0, 0))
    draw = ImageDraw.Draw(canvas)

    panel_pad = 30
    panel_left, panel_right = 40, W - 40
    text_w = (panel_right - panel_left) - panel_pad * 2
    title_font, title_lines = fit_text(draw, copy.get("headline", ""), fonts["bold"], 42, 28, text_w, 2)
    title_pitch = line_pitch(title_font)
    meta_font, meta_lines = fit_text(draw, _meta_line(item), fonts["regular"], 26, 18, text_w, 1)
    meta_line = meta_lines[0] if meta_lines else ""

    price = item.get("price", "")
    title_h = len(title_lines) * title_pitch
    meta_h = 36 if meta_line else 0
    badge_h = BADGE_H - 10 if price else 0  # 58: a slightly tighter badge inside the panel
    panel_h = panel_pad * 2 + title_h + (12 + meta_h if meta_line else 0) + (18 + badge_h if price else 0)

    panel_top = photo_h - panel_h - 30
    panel_box = (panel_left, panel_top, panel_right, panel_top + panel_h)
    glass_panel(canvas, panel_box, radius=28, blur_radius=30, tint_alpha=62)
    draw = ImageDraw.Draw(canvas)
    colors = panel_palette(canvas, panel_box, theme)

    y = panel_top + panel_pad
    for line in title_lines:
        draw.text((panel_left + panel_pad, y), line, font=title_font, fill=colors["head"])
        y += title_pitch
    if meta_line:
        y += 12
        draw.text((panel_left + panel_pad, y), meta_line, font=meta_font, fill=colors["meta"])
        y += meta_h
    if price:
        y += 18
        _draw_price_badge(draw, price, panel_left + panel_pad, y + badge_h, theme, fonts, max_w=text_w)

    draw_footer_bar(canvas, draw, theme, fonts)
    return canvas


_RENDER_NAME = re.compile(r"^\d{8}-\d{6}_(?P<item_id>.+)\.png$")


def renders_for(item_id: str) -> list[Path]:
    """Every saved poster render of one queue item, newest first."""
    if not config.OUTPUT_DIR.is_dir():
        return []
    found = [p for p in config.OUTPUT_DIR.glob("*.png")
             if (m := _RENDER_NAME.match(p.name)) and m.group("item_id") == item_id]
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


def latest_renders() -> dict[str, Path]:
    """{item id: its newest poster} in one pass over the folder (for the queue grid)."""
    if not config.OUTPUT_DIR.is_dir():
        return {}
    newest: dict[str, Path] = {}
    for path in sorted(config.OUTPUT_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True):
        match = _RENDER_NAME.match(path.name)
        if match and match.group("item_id") not in newest:
            newest[match.group("item_id")] = path
    return newest


THUMB_SIZE = 480


def thumb_path(poster: Path) -> Path:
    return poster.parent / "thumbs" / f"{poster.stem}.jpg"


def ensure_thumb(poster: Path) -> Path | None:
    """A small JPEG of a poster for grids (a 1080px PNG per card would make the queue page heavy).
    Created on first use, so posters rendered before thumbnails existed work too."""
    if not poster.is_file():
        return None
    thumb = thumb_path(poster)
    if thumb.is_file() and thumb.stat().st_mtime >= poster.stat().st_mtime:
        return thumb
    thumb.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(poster) as img:
        small = img.convert("RGB")
        small.thumbnail((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
        small.save(thumb, "JPEG", quality=85, optimize=True)
    return thumb


def _prune_renders(item_id: str) -> None:
    """The dashboard editor re-renders on every tweak - keep only the newest few per item."""
    for old in renders_for(item_id)[config.POSTERS_KEPT_PER_ITEM:]:
        old.unlink(missing_ok=True)
        thumb_path(old).unlink(missing_ok=True)


TEXT_RENDERERS = {"glass": render_text_card_glass, "classic": render_text_card_classic, "bold": render_text_card_bold}
LISTING_RENDERERS = {
    "glass": render_listing_glass, "classic": render_listing_classic, "magazine": render_listing_magazine,
}

# Curated (layout, colour theme, font) looks handed out to posts that don't have an explicit style, so a feed
# doesn't look like the same poster repeated. Chosen so every combination is legible and on-brand.
TEXT_ROTATION = [
    ("glass", "orange", "arial"), ("editorial", "orange", "georgia"), ("aurora", "midnight", "avenir"),
    ("blueprint", "ocean", "futura"), ("split", "sunset", "avenir"), ("quote", "royal", "baskerville"),
    ("bold", "emerald", "trebuchet"), ("editorial", "terracotta", "didot"), ("glass", "navy_gold", "georgia"),
    ("split", "orange", "impact"), ("aurora", "sunset", "futura"), ("blueprint", "lime", "rockwell"),
]
LISTING_ROTATION = [
    ("glass", "orange", "arial"), ("frame", "sunset", "avenir"), ("band", "ocean", "futura"),
    ("tiles", "midnight", "avenir"), ("magazine", "navy_gold", "georgia"), ("frame", "royal", "baskerville"),
    ("band", "terracotta", "rockwell"), ("tiles", "orange", "trebuchet"),
]
STYLE_MODES = {
    "rotate": "Vary the look from post to post",
    "brand": "Always use the brand look (Glass, Swiss Orange, Arial)",
}


# ---- poster language ----------------------------------------------------------------------------------
# An Arabic poster is the same design with Arabic text, right-aligned. Only the three original text layouts are
# right-to-left aware (the newer ones draw letter-spaced text piece by piece, which would break Arabic joining), and
# only text posters have an Arabic version: a listing is a sheet of facts (price, place, rooms) that stay English.
ARABIC_TEMPLATES = ("glass", "classic", "bold")
ARABIC_TYPES = ("tip", "awareness", "promotion")
POSTER_LANGUAGES = {"en": "English", "ar": "Arabic"}
LANGUAGE_MODES = {"en": "English", "ar": "Arabic", "mix": "Mix: alternate English and Arabic"}
ARABIC_EYEBROWS = {"promotion": "عرض خاص", "tip": "نصيحة عقارية", "awareness": "هل تعلم؟"}
EYEBROWS = {"promotion": "Promotion", "tip": "Property Tip"}            # anything else: "Did You Know"


def language_mode() -> str:
    mode = store.get_setting("poster_language", "en")
    return mode if isinstance(mode, str) and mode in LANGUAGE_MODES else "en"


def language_choice(item: dict) -> str:
    """The language asked for: the one saved on the post (poster editor), else what the Settings mode gives it."""
    saved = item.get("poster_language")
    if isinstance(saved, str) and saved in POSTER_LANGUAGES:
        return saved
    mode = language_mode()
    if mode == "mix":  # deterministic per post, so the preview is exactly what gets posted
        return "ar" if zlib.crc32(f"lang-{item.get('id', '')}".encode()) % 2 else "en"
    return mode


def arabic_problem(item: dict, copy: dict | None = None) -> str | None:
    """Why an Arabic poster can't be drawn for this post (None if it can)."""
    if item.get("type") not in ARABIC_TYPES:
        return "Only tips, awareness posts and promotions have Arabic posters; listings stay English."
    if not arabic.available():
        return "No font with Arabic letters was found on this computer."
    if copy is not None and not str(copy.get("headline_ar") or "").strip():
        return "There is no Arabic headline yet."
    return None


def language_for(item: dict, copy: dict | None = None) -> str:
    """The language the poster will actually be drawn in: Arabic only when it was asked for AND can be drawn."""
    return "ar" if language_choice(item) == "ar" and arabic_problem(item, copy) is None else "en"


def style_mode() -> str:
    mode = store.get_setting("poster_style", config.POSTER_STYLE_DEFAULT)
    return mode if isinstance(mode, str) and mode in STYLE_MODES else "rotate"


def style_for(item: dict, language: str = "en") -> dict:
    """The layout, colour theme and font this post will be drawn with.

    A choice saved on the post (from the poster editor) always wins, field by field. Anything not chosen comes
    from the curated rotation (deterministic per post id, so the preview is exactly what posts) or, in "brand"
    mode, from the defaults. An Arabic poster can only use the layouts that are right-to-left aware.
    """
    is_listing = item.get("type") == "listing"
    templates = LISTING_TEMPLATES if is_listing else TEXT_CARD_TEMPLATES
    rotation = LISTING_ROTATION if is_listing else TEXT_ROTATION
    if language == "ar" and not is_listing:
        templates = {k: v for k, v in templates.items() if k in ARABIC_TEMPLATES}
        rotation = [r for r in rotation if r[0] in ARABIC_TEMPLATES]
    if style_mode() == "rotate":
        base = rotation[zlib.crc32(str(item.get("id", "")).encode()) % len(rotation)]
    else:
        base = (DEFAULT_TEMPLATE, DEFAULT_THEME, DEFAULT_FONT)
    template = item.get("template") if item.get("template") in templates else base[0]
    theme = item.get("theme") if item.get("theme") in THEMES else base[1]
    font = item.get("font") if item.get("font") in FONT_PAIRS else base[2]
    return {"template": template, "theme": theme, "font": font}


def look_for(item: dict, copy: dict) -> dict:
    """Everything that decides how this post's poster looks: layout, colour theme, font and poster language - the
    same choices generate_poster() draws with, so the posting log can record them."""
    language = language_for(item, copy)
    return {**style_for(item, language), "language": language}


def _sentence(text) -> str:
    text = " ".join(str(text or "").split())
    return text if not text or text[-1] in ".!?\u061f\u2026:" else text + "."


def describe(item: dict, copy: dict | None, language: str | None = None) -> dict:
    """What a poster says, for someone who can't see it: {"text", "lang"}. Built from the fields the poster is drawn
    from (its label, headline and supporting line, in the language it is drawn in; for a listing, the headline, price,
    place, rooms and highlights), so the words match the picture. `language` is the one it was drawn in, when known
    (the posting log records it); otherwise the one it would be drawn in now. No saved copy: no text ("")."""
    if not copy:
        return {"text": "", "lang": "en"}
    if item.get("type") == "listing":
        facts = [copy.get("headline"), item.get("price"), item.get("location"),
                 _spec_line(item).replace("  ·  ", ", "), *(item.get("highlights") or [])]
        return {"text": "Poster: " + " ".join(_sentence(f) for f in facts if str(f or "").strip()), "lang": "en"}
    if (language or language_for(item, copy)) == "ar" and str(copy.get("headline_ar") or "").strip():
        parts = [ARABIC_EYEBROWS.get(item.get("type"), ARABIC_EYEBROWS["awareness"]), copy.get("headline_ar"),
                 copy.get("body_ar")]
        return {"text": " ".join(_sentence(p) for p in parts if str(p or "").strip()), "lang": "ar"}
    parts = [EYEBROWS.get(item.get("type"), "Did You Know"), copy.get("headline"), copy.get("body")]
    return {"text": "Poster: " + " ".join(_sentence(p) for p in parts if str(p or "").strip()), "lang": "en"}


def render_poster_image(item: dict, copy: dict, style: dict | None = None) -> Image.Image:
    """Draw a poster and return it (no file written). `style` overrides style_for(item) - the gallery uses that
    (and always draws English). Otherwise the language comes from language_for(item, copy)."""
    language = "en" if style else language_for(item, copy)
    style = style or style_for(item, language)
    theme, fonts, template = THEMES[style["theme"]], FONT_PAIRS[style["font"]], style["template"]
    eyebrow = EYEBROWS.get(item["type"], "Did You Know")
    if language == "ar":
        fonts = {**fonts, **arabic.font_paths()}
        copy = {**copy, "headline": copy["headline_ar"], "body": copy.get("body_ar", "")}
        eyebrow = ARABIC_EYEBROWS.get(item["type"], ARABIC_EYEBROWS["awareness"])
    # The footer bar every layout shares reads these, so no layout needs to know about permits or direction.
    permit_token, rtl_token = _permit_line.set(permits.poster_line(item, language)), _rtl.set(language == "ar")
    try:
        if item["type"] == "listing":
            return LISTING_RENDERERS.get(template, render_listing_glass)(item, copy, theme, fonts)
        return TEXT_RENDERERS.get(template, render_text_card_glass)(item, copy, eyebrow, theme, fonts)
    finally:
        _permit_line.reset(permit_token)
        _rtl.reset(rtl_token)


def generate_poster(item: dict, copy: dict) -> Path:
    """copy needs "headline" (all types) and "body" (text-card types only)."""
    img = render_poster_image(item, copy)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = config.OUTPUT_DIR / f"{ts}_{item['id']}.png"
    img.save(out_path, "PNG")
    ensure_thumb(out_path)
    _prune_renders(item["id"])
    return out_path


if __name__ == "__main__":
    # Quick local preview - does not call any API or post anywhere.
    sample_item = {"id": "preview", "type": "tip"}
    sample_copy = {
        "headline": "3 things to check before signing a rental contract in Ajman",
        "body": "A quick checklist so you don't get surprised after you've already signed.",
    }
    path = generate_poster(sample_item, sample_copy)
    print(f"Saved preview poster to {path}")


import poster_designs  # noqa: E402,F401  (registers the extra layouts; must come after everything above)
