"""Thumbnails for the poster editor's picker: THIS post drawn in any layout, colour theme or font.

The editor shows every choice as a small picture of the post itself (so a layout is judged on the real headline, the
real photo), instead of a word on a button. Each thumbnail is drawn the first time it is asked for and kept in
output/posters/looks/, under a name made from everything that shapes the picture, so:

- an edit to the headline, the photo, the permit or the language simply produces a new file (the old one is never
  shown for the new text), and the same picture is never drawn twice;
- nothing here writes to the queue, calls Claude or posts anything; it only draws and saves small JPEGs.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from PIL import Image, ImageDraw

import config
import permits
import poster_generator as pg

VERSION = 1                     # bump when a layout's drawing changes, so kept thumbnails are drawn again
THUMB = 360                     # pixels: the picker shows them at about a third of this, so they stay sharp on phones
MAX_KEPT = 900                  # thumbnails kept on disk; the oldest go first when there are more
FONT_SAMPLE_SIZE = (440, 150)

_FACT_KEYS = ("price", "location", "bedrooms", "bathrooms", "highlights", "title", "topic")
_DRAWING_CODE = ("poster_generator.py", "poster_designs.py", "poster_more.py", "poster_art.py", "arabic.py",
                 "photos.py", "look_previews.py")


def code_stamp() -> list:
    """When the code that draws posters last changed. It is part of every thumbnail's name, so changing a layout can
    never leave the old picture on show: nobody has to remember to bump VERSION."""
    here = Path(__file__).parent
    stamp = []
    for name in _DRAWING_CODE:
        try:
            stamp.append((here / name).stat().st_mtime_ns)
        except OSError:
            stamp.append(0)
    return stamp


def _photo_stamp(item: dict) -> list:
    """The listing's photos with their modification times: a replaced photo must produce a new thumbnail."""
    paths = [item.get("photo"), *(item.get("photos") or [])]
    stamp = []
    for name in paths:
        if not name:
            continue
        try:
            stamp.append([name, (config.BASE_DIR / name).stat().st_mtime_ns])
        except OSError:
            stamp.append([name, 0])
    return stamp


def cache_key(item: dict, copy: dict, template: str, theme: str, font: str, language: str) -> str:
    """A short name for exactly this picture: everything that changes what the poster looks like goes into it."""
    facts = {k: item.get(k) for k in _FACT_KEYS}
    text = {k: copy.get(k) for k in ("headline", "body", "headline_ar", "body_ar")}
    payload = {"v": VERSION, "code": code_stamp(), "type": item.get("type"), "template": template, "theme": theme,
               "font": font, "language": language, "text": text, "facts": facts, "photos": _photo_stamp(item),
               "permit": permits.poster_line(item, language), "photo_mode": pg.photo_mode()}
    return hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:20]


def code_digest() -> str:
    """code_stamp() as a short name, for file names elsewhere (the Styles gallery's kept previews)."""
    return hashlib.sha1(json.dumps(code_stamp()).encode()).hexdigest()[:8]


def folder() -> Path:
    return config.OUTPUT_DIR / "looks"


def prune(directory: Path) -> None:
    """Keep the newest MAX_KEPT pictures in a folder of kept thumbnails; the oldest go first."""
    files = sorted((p for p in directory.glob("*.jpg")), key=lambda p: p.stat().st_mtime)
    for old in files[:max(0, len(files) - MAX_KEPT)]:
        old.unlink(missing_ok=True)


def _save(image: Image.Image, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.stem}.{uuid.uuid4().hex[:8]}.tmp")     # unique: two requests may draw at once
    image.convert("RGB").save(tmp, "JPEG", quality=84, optimize=True)
    tmp.replace(target)                                     # atomic: a browser never fetches half a file
    prune(target.parent)
    return target


def look_thumbnail(item: dict, copy: dict, template: str, theme: str, font: str, language: str) -> Path:
    """The thumbnail of `item` in this look (drawn now if it is not kept yet). The caller has checked the names."""
    target = folder() / f"{cache_key(item, copy, template, theme, font, language)}.jpg"
    if not target.is_file():
        probe = {**item, "template": template, "theme": theme, "font": font, "poster_language": language}
        image = pg.render_poster_image(probe, copy)
        image.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
        _save(image, target)
    return target


def font_sample(font: str, headline: str, body: str = "") -> Path:
    """The post's own words set in one typeface, on a plain light card: fonts are compared by their letters, which a
    whole-poster thumbnail is too small to show."""
    digest = hashlib.sha1(json.dumps([VERSION, code_stamp(), FONT_SAMPLE_SIZE, font, headline, body]).encode()
                          ).hexdigest()[:20]
    target = folder() / f"font-{digest}.jpg"
    if not target.is_file():
        face = pg.FONT_PAIRS[font]
        width, height = FONT_SAMPLE_SIZE
        image = Image.new("RGB", (width, height), (248, 247, 244))
        draw = ImageDraw.Draw(image)
        head_font, head_lines = pg.fit_text(draw, headline or "Property tip", face["bold"], 40, 26, width - 40, 2,
                                            balance=True)
        pitch = pg.line_pitch(head_font)
        for n, line in enumerate(head_lines):
            draw.text((20, 14 + n * pitch), line, font=head_font, fill=(26, 27, 30))
        if body:
            body_font, body_lines = pg.fit_text(draw, body, face["regular"], 24, 16, width - 40, 1)
            draw.text((20, 14 + pitch * len(head_lines) + 8), body_lines[0], font=body_font, fill=(90, 92, 98))
        _save(image, target)
    return target
