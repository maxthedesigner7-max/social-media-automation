"""Arabic on posters.

Pillow here can't shape Arabic itself (this build has no raqm/FriBiDi), so drawing Arabic directly gives
disconnected letters in the wrong order. Two small libraries do the shaping:

  * arabic-reshaper joins the letters (chooses the initial / middle / final form of each one)
  * python-bidi puts a line into visual right-to-left order, including embedded Latin words and digits
    such as "AED 40,000"

Shaping happens on a finished LINE, never on a whole paragraph: text is wrapped in its normal (logical) order,
then each line is shaped as it is measured or drawn. ArabicDraw does that transparently, so the layout code that
wraps and fits text needs no changes. Text with no Arabic in it is left exactly as it is.

Fonts: Arial (already the default poster font) has every Arabic letter form and the Latin letters, in regular and
bold; DejaVu Sans is the Linux fallback. Fonts are checked for real Arabic glyphs, so a font that would draw empty
boxes is never chosen.
"""
from __future__ import annotations

import re
from functools import lru_cache

import arabic_reshaper
from bidi import get_display
from PIL import Image, ImageDraw, ImageFont

_ARABIC = re.compile("[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
_RESHAPER = arabic_reshaper.ArabicReshaper()

_MAC = "/System/Library/Fonts/Supplemental"
_WIN = "C:/Windows/Fonts"
_DEJAVU = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu", "/usr/share/fonts/TTF"]
_CANDIDATES = {
    "bold": [f"{_MAC}/Arial Bold.ttf", f"{_WIN}/arialbd.ttf", *(f"{d}/DejaVuSans-Bold.ttf" for d in _DEJAVU)],
    "regular": [f"{_MAC}/Arial.ttf", f"{_WIN}/arial.ttf", *(f"{d}/DejaVuSans.ttf" for d in _DEJAVU)],
}
_PROBE = "\ufe8f\ufee0\ufeed\ufe91"  # letters in their joined forms: a font without them draws boxes


def has_arabic(text) -> bool:
    return bool(_ARABIC.search(str(text or "")))


_LATIN = re.compile("[A-Za-z]")


def mostly_arabic(text) -> bool:
    """True when at least half the letters are Arabic: text a screen reader should read with an Arabic voice."""
    text = str(text or "")
    count = len(_ARABIC.findall(text))
    return count > 0 and count >= len(_LATIN.findall(text))


@lru_cache(maxsize=2048)
def shape(text: str) -> str:
    """The line as it should be drawn left to right on screen: letters joined and in visual right-to-left order.
    Anything without Arabic in it comes back unchanged."""
    if not has_arabic(text):
        return text
    return get_display(_RESHAPER.reshape(text), base_dir="R")


class ArabicDraw(ImageDraw.ImageDraw):
    """An ImageDraw that shapes every string it measures or draws. `rtl` tells the layout code to right-align."""

    rtl = True

    def text(self, xy, text, *args, **kwargs):
        return super().text(xy, shape(str(text)), *args, **kwargs)

    def textlength(self, text, *args, **kwargs):
        return super().textlength(shape(str(text)), *args, **kwargs)

    def textbbox(self, xy, text, *args, **kwargs):
        return super().textbbox(xy, shape(str(text)), *args, **kwargs)


def _glyph(font: ImageFont.FreeTypeFont, char: str) -> bytes:
    canvas = Image.new("L", (90, 90), 0)
    ImageDraw.Draw(canvas).text((10, 10), char, font=font, fill=255)
    return canvas.tobytes()


def covers_arabic(path: str) -> bool:
    """Whether the font really has Arabic letter forms (a missing glyph and a real one must look different)."""
    try:
        font = ImageFont.truetype(path.partition("#")[0], 40)
    except OSError:
        return False
    missing = _glyph(font, "\U0010ffff")
    return all(_glyph(font, char) != missing for char in _PROBE)


@lru_cache(maxsize=1)
def font_paths() -> dict[str, str] | None:
    """{"bold": path, "regular": path} for an Arabic-capable font on this machine, or None if there isn't one."""
    found = {}
    for weight, options in _CANDIDATES.items():
        path = next((p for p in options if covers_arabic(p)), None)
        if path is None:
            return None
        found[weight] = path
    return found


def available() -> bool:
    return font_paths() is not None
