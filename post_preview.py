"""A post as it will look on Facebook and on Instagram, worked out from plain data.

The caption is exactly what posting sends (run_cycle.final_caption; Instagram's copy trimmed the way
facebook_poster.ig_caption trims it). The feeds fold long text behind "See more" / "more"; the fold here is an
approximation of where a phone shows it (both apps cut by lines and characters, and it varies by screen), so the page
says "about". Nothing here reads or writes a file, calls Claude or talks to Facebook.
"""
from __future__ import annotations

import re

import arabic

# Roughly what a phone shows before the fold: (characters, lines).
FB_FOLD = (150, 3)
IG_FOLD = (125, 2)
IG_HASHTAG_LIMIT = 30
IG_CAPTION_LIMIT = 2200

_TOKEN = re.compile(r"(https?://\S+|www\.\S+|#[\w\u0600-\u06ff]+)")


def fold(text: str, chars: int, lines: int) -> tuple[str, str]:
    """Split `text` where a feed cuts it off: after `lines` lines, or about `chars` characters, on a whole word.
    Returns (shown, rest). The rest starts with the newline or the space the cut fell on; it is "" when all fits."""
    used, start = 0, 0                     # characters shown so far; where the current line starts in `text`
    for index, line in enumerate(text.split("\n")):
        if index >= lines:
            return text[:start - 1], text[start - 1:]
        if used + len(line) > chars:
            room = chars - used
            cut = line.rfind(" ", 0, room + 1)
            if cut > 0:
                return text[:start + cut], text[start + cut:]
            if index == 0:                 # one long first word: cut it where the room ends
                return text[:room], text[room:]
            return text[:start - 1], text[start - 1:]      # nothing of this line fits: fold before it
        used += len(line)
        start += len(line) + 1
    return text, ""


def _segments(text: str) -> list[tuple[str, str]]:
    """The text as (kind, text) pieces: "text", "tag" (a hashtag) or "link"."""
    out = []
    for piece in _TOKEN.split(text):
        if not piece:
            continue
        kind = "tag" if piece.startswith("#") else "link" if piece.startswith(("http", "www.")) else "text"
        out.append((kind, piece))
    return out


def _line(text: str, hidden: bool = False) -> dict:
    return {"segments": _segments(text), "rest": [], "hidden": hidden, "blank": not text.strip(),
            "arabic": arabic.mostly_arabic(text), "fold_here": False}


def lines_for(text: str, fold_at: tuple[int, int]) -> dict:
    """The caption as lines for the page: the ones shown before the fold, the line the fold falls in (its hidden
    remainder in "rest"), and the hidden ones after. Without JavaScript every line simply shows."""
    shown, rest = fold(text, *fold_at)
    lines = [_line(part) for part in shown.split("\n")] if shown else []
    if rest:
        if rest.startswith("\n"):                    # the fold falls between lines
            after = rest[1:].split("\n")
        else:                                        # it falls inside a line: that line goes on, hidden
            first, *after = rest.split("\n")
            if not lines:
                lines = [_line("")]
            lines[-1]["rest"] = _segments(first)
        if lines:
            lines[-1]["fold_here"] = True
        lines += [_line(part, hidden=True) for part in after]
    return {"lines": lines, "folded": bool(rest)}


def checks(item: dict, copy: dict, caption: str, ig_caption: str, *, gallery: int, permit_needed: str | None,
           instagram_linked: bool) -> list[dict]:
    """What to look at before it goes out: {"tone": "ok" | "warning" | "info", "text"}."""
    out = []

    def add(tone, text):
        out.append({"tone": tone, "text": text})
    if str(copy.get("caption_ar") or "").strip():
        add("ok", "The Arabic caption goes out with it, after the English one.")
    else:
        add("info", "English only: this post has no Arabic caption.")
    if permit_needed:
        add("warning", permit_needed)
    tags = re.findall(r"#[\w\u0600-\u06ff]+", caption)
    if len(tags) > IG_HASHTAG_LIMIT:
        add("warning", f"Instagram allows {IG_HASHTAG_LIMIT} hashtags; this has {len(tags)}, so Instagram will refuse "
                       "the post.")
    if len(caption) > IG_CAPTION_LIMIT:
        add("warning", f"The caption is {len(caption):,} characters; Instagram stops at {IG_CAPTION_LIMIT:,}, so its "
                       f"copy ends at “{ig_caption[-40:].strip()}”.")
    if re.search(r"https?://|www\.", caption):
        add("info", "Links can be tapped on Facebook but not in an Instagram caption.")
    if item.get("type") == "video":
        add("info", "Videos go to Facebook only; Instagram gets nothing for this post.")
    elif gallery:
        add("info", f"A photo post with {gallery + 1} pictures: the poster first, then the listing photos"
                    + (". Instagram takes the first 10." if gallery + 1 > 10 else "."))
    if item.get("type") != "video" and not instagram_linked:
        add("info", "Instagram isn't linked yet (Settings, Channels), so for now it goes to Facebook only.")
    return out
