"""Drawn artwork for the poster layouts: line icons, a city skyline and a lattice pattern.

Everything is drawn in code (no image files) at four times the size and shrunk, so edges are smooth. Nothing here
knows about themes or layouts: each function takes colours and sizes and returns an RGBA layer to paste.
"""
from __future__ import annotations

import random
import re

from PIL import Image, ImageDraw

SS = 4                                          # supersampling factor


# ---------------------------------------------------------------------------- line icons
# Every icon is drawn on a 100 x 100 grid: strokes are round-capped lines, so they read as one family.

def _stroke(draw: ImageDraw.ImageDraw, points, k: float, width: float, color, closed: bool = False) -> None:
    pts = [(x * k, y * k) for x, y in points]
    joined = pts + pts[:2] if closed else pts
    draw.line(joined, fill=color, width=round(width * k), joint="curve")
    r = width * k / 2
    for x, y in pts:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def _ring(draw: ImageDraw.ImageDraw, box, k: float, width: float, color) -> None:
    draw.ellipse([v * k for v in box], outline=color, width=round(width * k))


def _dot(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, k: float, color) -> None:
    draw.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=color)


def _house(d, k, c, w):
    _stroke(d, [(12, 48), (50, 16), (88, 48)], k, w, c)
    _stroke(d, [(22, 42), (22, 86), (78, 86), (78, 42)], k, w, c)
    _stroke(d, [(43, 86), (43, 62), (57, 62), (57, 86)], k, w, c)


def _key(d, k, c, w):
    _ring(d, (14, 32, 48, 66), k, w, c)
    _stroke(d, [(48, 49), (88, 49)], k, w, c)
    _stroke(d, [(72, 49), (72, 64)], k, w, c)
    _stroke(d, [(84, 49), (84, 60)], k, w, c)


def _document(d, k, c, w):
    _stroke(d, [(24, 10), (56, 10), (76, 30), (76, 90), (24, 90)], k, w, c, closed=True)
    _stroke(d, [(56, 10), (56, 30), (76, 30)], k, w, c)
    for y, end in ((54, 64), (67, 64), (80, 50)):
        _stroke(d, [(36, y), (end, y)], k, w * 0.8, c)


def _magnifier(d, k, c, w):
    _ring(d, (14, 14, 70, 70), k, w, c)
    _stroke(d, [(62, 62), (88, 88)], k, w * 1.4, c)


def _shield(d, k, c, w):
    _stroke(d, [(50, 8), (84, 20), (84, 48), (50, 92), (16, 48), (16, 20)], k, w, c, closed=True)
    _stroke(d, [(33, 48), (46, 62), (68, 36)], k, w, c)


def _banknote(d, k, c, w):
    d.rounded_rectangle([8 * k, 26 * k, 92 * k, 74 * k], radius=8 * k, outline=c, width=round(w * k))
    _ring(d, (37, 37, 63, 63), k, w * 0.8, c)
    _dot(d, 22, 50, 4, k, c)
    _dot(d, 78, 50, 4, k, c)


def _chat(d, k, c, w):
    d.rounded_rectangle([10 * k, 14 * k, 90 * k, 68 * k], radius=14 * k, outline=c, width=round(w * k))
    _stroke(d, [(30, 68), (30, 88), (52, 68)], k, w, c)
    for x in (34, 50, 66):
        _dot(d, x, 41, 4.5, k, c)


def _building(d, k, c, w):
    _stroke(d, [(26, 90), (26, 10), (74, 10), (74, 90)], k, w, c)
    _stroke(d, [(14, 90), (86, 90)], k, w, c)
    for y in (26, 42, 58):
        for x in (37, 55):
            d.rectangle([x * k, y * k, (x + 9) * k, (y + 8) * k], fill=c)
    d.rectangle([44 * k, 74 * k, 56 * k, 90 * k], fill=c)


def _clock(d, k, c, w):
    _ring(d, (12, 12, 88, 88), k, w, c)
    _stroke(d, [(50, 50), (50, 26)], k, w, c)
    _stroke(d, [(50, 50), (66, 60)], k, w, c)


def _snow(d, k, c, w):
    for dx, dy in ((0, 38), (33, 19), (33, -19)):
        _stroke(d, [(50 - dx, 50 - dy), (50 + dx, 50 + dy)], k, w, c)
    for dx, dy in ((0, 38), (33, 19), (33, -19), (0, -38), (-33, -19), (-33, 19)):
        _dot(d, 50 + dx, 50 + dy, 5, k, c)


def _tick(d, k, c, w):
    _stroke(d, [(22, 52), (42, 72), (78, 30)], k, w * 1.25, c)


def _check(d, k, c, w):
    _ring(d, (10, 10, 90, 90), k, w, c)
    _stroke(d, [(30, 52), (45, 67), (72, 36)], k, w, c)


_ICONS = {"house": _house, "key": _key, "document": _document, "magnifier": _magnifier, "shield": _shield,
          "banknote": _banknote, "chat": _chat, "building": _building, "clock": _clock, "snow": _snow,
          "check": _check, "tick": _tick}
ICON_NAMES = tuple(_ICONS)

# What a post is about picks its icon: the first line that matches the headline wins.
_ICON_WORDS = (
    ("snow", r"chiller|cooling|air.?con|\bac\b|heat|summer|cool"),
    ("banknote", r"deposit|payment|\bpay\b|price|cost|fee|bill|refund|afford|budget|money|cheque|instal"),
    ("document", r"contract|ejari|agreement|document|lease|paperwork|registr|renew|sign|legal|permit"),
    ("shield", r"secur|safe|protect|insur|guarant|trust"),
    ("chat", r"whatsapp|chat|message|talk|contact|call|reply|ask us"),
    ("magnifier", r"viewing|inspect|check|ask|question|spot|search|find|choose|compare|look"),
    ("building", r"building|tower|communit|neighbou?rhood|manage|rashidiya|nuaimia"),
    ("key", r"\bkeys?\b|move|moving|handover|furnished|landlord|tenan"),
    ("clock", r"time|fast|quick|deadline|notice|hour|day"),
)


def icon_for(text: str, default: str = "house") -> str:
    """The icon that suits a headline: "security deposit" gets the banknote, "viewing" the magnifier... `default`
    is what comes back when nothing matches (pass "" to tell)."""
    lowered = str(text or "").lower()
    return next((name for name, words in _ICON_WORDS if re.search(words, lowered)), default)


def icon_layer(name: str, size: int, color, stroke: float = 7.0) -> Image.Image:
    """The icon as an RGBA layer, size x size, in one colour."""
    big = size * SS
    rgb = tuple(color)[:3]
    layer = Image.new("RGBA", (big, big), rgb + (0,))          # clear, but already in the icon's colour: shrinking
    _ICONS.get(name, _house)(ImageDraw.Draw(layer), big / 100, rgb + (255,), stroke)   # can't leave dark fringes
    return layer.resize((size, size), Image.Resampling.BOX)    # a plain average: exact colour, no ringing at the edges


# ---------------------------------------------------------------------------- skyline

def skyline_layer(width: int, height: int, colors: tuple, window, seed: int = 7) -> Image.Image:
    """Towers rising from the bottom edge in three rows (back to front, each row a colour from `colors`), with
    lit windows on the nearer two. Deterministic for a seed, so a poster redraws identically."""
    rng = random.Random(seed)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    rows = ((0.55, 0.95, 0.0), (0.35, 0.7, 0.32), (0.16, 0.45, 0.4))         # (min, max height share, window rate)
    for (low, high, lit), color in zip(rows, colors, strict=True):
        x = -rng.randint(0, 60)
        while x < width:
            bw = rng.randint(64, 128)
            bh = int(height * rng.uniform(low, high))
            top = height - bh
            style = rng.choice(("flat", "flat", "step", "spire", "slant"))
            draw.rectangle([x, top, x + bw, height], fill=color)
            if style == "step":
                draw.rectangle([x + bw * 0.2, top - bh * 0.08, x + bw * 0.8, top], fill=color)
            elif style == "spire":
                draw.polygon([(x + bw * 0.42, top), (x + bw * 0.5, top - bh * 0.14), (x + bw * 0.58, top)], fill=color)
            elif style == "slant":
                draw.polygon([(x, top), (x + bw, top), (x, top - bh * 0.07)], fill=color)
            if lit:
                for wy in range(top + 20, height - 14, 30):
                    for wx in range(x + 12, x + bw - 16, 22):
                        if rng.random() < lit:
                            draw.rectangle([wx, wy, wx + 9, wy + 14], fill=window)
            x += bw + rng.randint(2, 14)
    return layer


# ---------------------------------------------------------------------------- lattice

def lattice_layer(size: tuple[int, int], color, cell: int = 120, width: int = 2) -> Image.Image:
    """A field of eight-point stars (two overlapping squares) drawn as thin lines: a quiet geometric backdrop."""
    w, h = size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    r = cell * 0.34
    for row, cy in enumerate(range(cell // 2, h + cell, cell)):
        for cx in range(cell // 2 + (cell // 2 if row % 2 else 0), w + cell, cell):
            for turn in (False, True):
                pts = ([(cx, cy - r * 1.35), (cx + r * 1.35, cy), (cx, cy + r * 1.35), (cx - r * 1.35, cy)] if turn
                       else [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)])
                draw.line(pts + [pts[0]], fill=color, width=width)
    return layer
