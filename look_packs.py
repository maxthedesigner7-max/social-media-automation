"""Restyling the queue with a look pack.

A look pack (poster_generator.LOOK_PACKS) is a set of ready-made looks with one mood. Choosing one for *new* posts is
a setting; this module is the other half: giving the posts that are already in the queue a look from the pack.

- plan() works out the look each restylable post would get: the pack's looks in order, one per post in queue order,
  going round again at the end, so no two posts next to each other look the same. It changes nothing, so the page can
  show exactly what applying would do (and the person can untick any post).
- apply() saves the looks that were picked, one entry per post, checks each against the pack, remembers what every
  post looked like before, and redraws the posters that already exist so the editor and the queue match.
- undo() puts those earlier looks back.

Only a post's layout, colour theme and font change: never its text, photos, schedule or status. A post that was
approved and is restyled needs approving again (the approval covers how the poster is drawn), which the approval
rules already do on their own.
"""
from __future__ import annotations

import json
from datetime import datetime

import approvals
import config
import poster_generator as pg
import store

RESTYLABLE = ("pending", "draft")          # posts that haven't gone out and aren't stuck
STYLE_FIELDS = ("template", "theme", "font")
MAX_RESTYLE = 60                           # posts restyled per click; a redrawn poster takes a moment


def kind_of(item: dict) -> str:
    return "listing" if item.get("type") == "listing" else "text"


def title_of(item: dict) -> str:
    copy = item.get("copy_override") if isinstance(item.get("copy_override"), dict) else {}
    return str(copy.get("headline") or item.get("title") or item.get("topic") or item.get("id") or "Untitled post")


def _restylable(item: dict) -> bool:
    return item.get("status") in RESTYLABLE and item.get("type") in store.VALID_TYPES and item.get("type") != "video"


def _has_text(item: dict) -> bool:
    copy = item.get("copy_override")
    return isinstance(copy, dict) and bool(copy.get("headline"))


def plan(pack: dict, queue: list[dict]) -> dict:
    """{"rows": [...], "no_text": [...]}: the look each restylable post with saved text would get, in queue order.
    Posts without saved text have nothing to draw yet; they are listed apart and follow the pack once made."""
    rows, no_text = [], []
    counters = {"text": 0, "listing": 0}
    for item in queue:
        if not _restylable(item):
            continue
        if not _has_text(item):
            no_text.append(item)
            continue
        language = pg.language_for(item, item["copy_override"])
        looks = pg.pack_looks(pack, item["type"], language)
        if not looks:
            continue
        kind = kind_of(item)
        look = looks[counters[kind] % len(looks)]
        counters[kind] += 1
        current = pg.style_for(item, language)
        rows.append({"item": item, "id": item["id"], "title": title_of(item), "look": look, "current": current,
                     "same": current == {k: look[k] for k in STYLE_FIELDS}})
    return {"rows": rows, "no_text": no_text}


def _redraw(item_ids: list[str]) -> tuple[int, int]:
    """Draw again the posters that already exist for these posts (so what the editor shows matches the new look).
    Returns (redrawn, failed)."""
    done = failed = 0
    queue = store.load_queue()
    for item_id in item_ids:
        item = store.find_item(queue, item_id)
        if item is None or not pg.renders_for(item_id) or not _has_text(item):
            continue
        try:
            pg.generate_poster(item, item["copy_override"])
            done += 1
        except Exception:
            failed += 1
    return done, failed


def apply(pack: dict, picks: dict[str, str]) -> dict:
    """Give each post in `picks` ({post id: look key}) that look. A pick that isn't valid (the post is gone, has
    gone out, has no text, or the look isn't in the pack for it) is skipped and counted, never guessed at."""
    picks = dict(list(picks.items())[:MAX_RESTYLE])
    applied: list[str] = []
    before: dict[str, dict] = {}
    skipped = 0
    with store.transaction() as queue:
        for item_id, look_key in picks.items():
            item = store.find_item(queue, item_id)
            if item is None or not _restylable(item) or not _has_text(item):
                skipped += 1
                continue
            language = pg.language_for(item, item["copy_override"])
            look = next((c for c in pg.pack_looks(pack, item["type"], language) if c["key"] == look_key), None)
            if look is None:
                skipped += 1
                continue
            before[item_id] = {field: item.get(field) for field in STYLE_FIELDS}
            for field in STYLE_FIELDS:
                item[field] = look[field]
            applied.append(item_id)
        needing_approval = sum(1 for item_id in applied
                               if approvals.state(store.find_item(queue, item_id)) == "changed")
    if applied:
        store.atomic_write(config.PACK_UNDO_PATH, json.dumps(
            {"at": datetime.now().astimezone().isoformat(timespec="minutes"), "pack": pack["key"], "items": before},
            indent=2) + "\n")
    redrawn, failed = _redraw(applied)
    return {"applied": len(applied), "skipped": skipped, "redrawn": redrawn, "failed": failed,
            "approve_again": needing_approval}


def last_restyle() -> dict | None:
    """What the last restyle changed ({"at", "pack", "items"}), or None if there is nothing to put back."""
    try:
        data = json.loads(config.PACK_UNDO_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict) or not data["items"]:
        return None
    return data


def undo() -> dict:
    """Put back the looks the last restyle replaced. Posts that have gone out or been deleted since are left alone."""
    data = last_restyle()
    if data is None:
        return {"restored": 0, "skipped": 0, "redrawn": 0, "failed": 0}
    restored: list[str] = []
    skipped = 0
    with store.transaction() as queue:
        for item_id, earlier in data["items"].items():
            item = store.find_item(queue, item_id)
            if item is None or not _restylable(item) or not isinstance(earlier, dict):
                skipped += 1
                continue
            for field in STYLE_FIELDS:
                if earlier.get(field) is None:
                    item.pop(field, None)
                else:
                    item[field] = earlier[field]
            restored.append(item_id)
    try:
        config.PACK_UNDO_PATH.unlink()
    except OSError:
        pass
    redrawn, failed = _redraw(restored)
    return {"restored": len(restored), "skipped": skipped, "redrawn": redrawn, "failed": failed}
