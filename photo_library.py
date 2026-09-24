"""The photo library: photos of your own (a building, an interior, a street in Ajman) that text posters can use as
their background, in the Photo layouts.

The photos are stored under content/library/, which is committed with the rest of the content: the GitHub runner can
only use files that are in the repository. Every photo goes in through photos.clean_upload(), so it is upright, has no
GPS location or camera details, and is not larger than it needs to be.

Each photo's verdict (photos.analyze) is kept in content/library/index.json when it is added, so choosing a photo
does not mean looking at every photo again. The automatic choice leaves out photos judged weak (unless all are).

A post's `background_photo` is one of:
  - nothing (automatic): a good-enough photo from the library, chosen by the post's id, so it is the same every time;
  - "none": no photo, the theme's colours only;
  - the name of a photo in the library.
"""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
import zlib
from pathlib import Path

import config
import photos
import store

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}\.jpg$")
MAX_PHOTOS = 200
NONE = "none"


def folder() -> Path:
    return config.LIBRARY_DIR


def names() -> list[str]:
    """The photos in the library, in name order."""
    try:
        return sorted(p.name for p in folder().iterdir() if p.is_file() and NAME.match(p.name))
    except OSError:
        return []


def count() -> int:
    return len(names())


INDEX = "index.json"


def _read_index() -> dict:
    try:
        data = json.loads((folder() / INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_index(index: dict) -> None:
    folder().mkdir(parents=True, exist_ok=True)
    store.atomic_write(folder() / INDEX, json.dumps(index, indent=1, sort_keys=True) + "\n")


def _entry(report: dict | None) -> dict:
    return {"verdict": (report or {}).get("verdict", "ok"), "score": (report or {}).get("score", 0)}


def verdicts() -> dict[str, str]:
    """{photo name: "good" | "ok" | "weak"} for every photo. A photo that isn't in the index yet (put in the folder by
    hand) is looked at now, and the index is brought up to date."""
    index, listed = _read_index(), names()
    fresh = {n: index[n] for n in listed if isinstance(index.get(n), dict) and "verdict" in index[n]}
    for name in listed:
        if name not in fresh:
            fresh[name] = _entry(photos.report_for(folder() / name))
    if fresh != {n: index.get(n) for n in listed} or set(index) - set(listed):
        _write_index(fresh)
    return {name: entry["verdict"] for name, entry in fresh.items()}


def path_for(name) -> Path | None:
    """The file for a photo name, or None if it isn't a valid name or isn't there."""
    if not isinstance(name, str) or not NAME.match(name):
        return None
    path = folder() / name
    return path if path.is_file() else None


def _slug(original: str) -> str:
    stem = Path(original or "").stem
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_stem.lower()).strip("-")[:40].strip("-")
    return slug or "photo"


def add(data: bytes, original_name: str = "") -> tuple[str, dict | None]:
    """Store an uploaded photo. Returns (its name, its photos.analyze() report). Raises OSError if it can't be read
    as a photo, ValueError if the library is full."""
    if count() >= MAX_PHOTOS:
        raise ValueError(f"The library holds at most {MAX_PHOTOS} photos. Delete some you no longer use.")
    clean, _ = photos.clean_upload(data)
    folder().mkdir(parents=True, exist_ok=True)
    name = f"{_slug(original_name)}-{uuid.uuid4().hex[:6]}.jpg"
    path = folder() / name
    path.write_bytes(clean)
    report = photos.report_for(path)
    _write_index({**_read_index(), name: _entry(report)})
    return name, report


def delete(name: str) -> bool:
    path = path_for(name)
    if path is None:
        return False
    path.unlink()
    index = _read_index()
    if index.pop(name, None) is not None:
        _write_index(index)
    return True


def resolve(item: dict) -> Path | None:
    """The photo a text post uses as its background: the one chosen for it, else (automatic) one picked by its id, else
    None (the library is empty, or the post asked for none)."""
    chosen = item.get("background_photo")
    if chosen == NONE:
        return None
    if chosen and (path := path_for(chosen)) is not None:
        return path
    graded = verdicts()
    available = [n for n in sorted(graded) if graded[n] != "weak"] or sorted(graded)      # unless every photo is weak
    if not available:
        return None
    return folder() / available[zlib.crc32(str(item.get("id", "")).encode()) % len(available)]


def usage(queue: list[dict]) -> dict[str, int]:
    """How many posts have each photo chosen by name (automatic choices aren't counted)."""
    used: dict[str, int] = {}
    for item in queue:
        name = item.get("background_photo")
        if isinstance(name, str) and name != NONE:
            used[name] = used.get(name, 0) + 1
    return used
