"""The photo library: your own photos for text posts to use as a background (Posts, Photos)."""
from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, send_from_directory, url_for
from PIL import Image, ImageOps

import config
import look_previews
import photo_library
import photos
import poster_generator
import store

from web.common import _check_photo
from web.core import app

MAX_PER_UPLOAD = 20
THUMB = 480
VERDICT_BADGES = {"good": "badge-posted", "ok": "badge-info", "weak": "badge-failed"}
VERDICT_WORDS = {"good": "Good photo", "ok": "Usable", "weak": "Weak photo"}


def _card(name: str, used: dict[str, int]) -> dict:
    path = photo_library.path_for(name)
    report = photos.report_for(path) if path else None
    return {"name": name, "report": report, "used": used.get(name, 0),
            "verdict": (report or {}).get("verdict", "ok"), "notes": photos.notes(report)}


@app.route("/library")
def photos_page():
    """The library: every photo with what is good or weak about it, and how many posts chose it."""
    used = photo_library.usage(store.load_queue())
    cards = [_card(name, used) for name in photo_library.names()]
    return render_template("photos.html", cards=cards, mode=poster_generator.photo_mode(),
                           limit=photo_library.MAX_PHOTOS, per_upload=MAX_PER_UPLOAD,
                           photo_layouts=[poster_generator.TEXT_CARD_TEMPLATES[t].split(" (")[0]
                                          for t in poster_generator.PHOTO_TEMPLATES],
                           verdict_badges=VERDICT_BADGES, verdict_words=VERDICT_WORDS)


@app.route("/library/upload", methods=["POST"])
def photos_upload():
    """Add photos: each is checked, cleaned (upright, no GPS or camera details) and looked at."""
    uploads = [u for u in request.files.getlist("photos") if u and u.filename]
    if not uploads:
        flash("Choose at least one photo.", "error")
        return redirect(url_for("photos_page"))
    problems, notes, added = [], [], 0
    for upload in uploads[:MAX_PER_UPLOAD]:
        _, error = _check_photo(upload)
        if error:
            problems.append(error)
            continue
        try:
            _, report = photo_library.add(upload.read(), upload.filename)
        except ValueError as e:                                # the library is full
            problems.append(str(e))
            break
        except (OSError, Image.DecompressionBombError):
            problems.append(f"{upload.filename} couldn't be read as a photo.")
            continue
        added += 1
        notes += photos.notes(report, upload.filename)[:2]
    if len(uploads) > MAX_PER_UPLOAD:
        problems.append(f"Only the first {MAX_PER_UPLOAD} photos were added; add the rest in another go.")
    if added:
        flash(f"Added {added} photo{'' if added == 1 else 's'} to your library.", "success")
    for note in notes[:6]:
        flash(note, "info")
    if problems:
        flash(" ".join(problems), "error")
    return redirect(url_for("photos_page"))


@app.route("/library/<name>/delete", methods=["POST"])
def photos_delete(name):
    """Remove a photo. Posts that had chosen it go back to picking one automatically."""
    if photo_library.path_for(name) is None:
        flash("That photo isn't in the library.", "error")
        return redirect(url_for("photos_page"))
    cleared = 0
    with store.transaction() as queue:
        for item in queue:
            if item.get("background_photo") == name:
                del item["background_photo"]
                cleared += 1
    photo_library.delete(name)
    message = "Deleted the photo."
    if cleared:
        message += f" {cleared} post{'' if cleared == 1 else 's'} that used it now pick a photo automatically."
    flash(message, "success")
    return redirect(url_for("photos_page"))


def _thumb(name: str):
    path = photo_library.path_for(name)
    if path is None:
        abort(404, "Unknown photo.")
    target = config.OUTPUT_DIR / "library-thumbs" / f"{path.stem}-{path.stat().st_mtime_ns}.jpg"
    if not target.is_file():
        with Image.open(path) as img:
            picture = ImageOps.exif_transpose(img).convert("RGB")
        picture.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
        target.parent.mkdir(parents=True, exist_ok=True)
        picture.save(target, "JPEG", quality=84)
        look_previews.prune(target.parent)
    return target


@app.route("/library/<name>/thumb.jpg")
def library_thumb(name):
    target = _thumb(name)
    return send_from_directory(target.parent, target.name, max_age=3600)


@app.route("/library/<name>")
def library_file(name):
    """The photo itself (to look at it full size)."""
    if photo_library.path_for(name) is None:
        abort(404, "Unknown photo.")
    return send_from_directory(photo_library.folder(), name, max_age=3600)
