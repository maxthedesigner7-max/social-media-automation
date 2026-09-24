"""The photo pipeline (photos.py): looking at a photo, improving it, cropping it, and cleaning an upload."""
import io
import random

import pytest
from PIL import Image, ImageDraw, ImageFilter

import photos


def textured(size=(1600, 1200), seed=1, base=(120, 118, 112), spread=110):
    """A photo-like picture with plenty of real edges (so it counts as sharp) and a good spread of light."""
    rng = random.Random(seed)
    image = Image.new("RGB", size, base)
    draw = ImageDraw.Draw(image)
    for _ in range(int(size[0] * size[1] / 5000)):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        w, h = rng.randrange(20, 160), rng.randrange(20, 160)
        shift = rng.randrange(-spread, spread + 1)
        colour = tuple(max(0, min(255, c + shift + rng.randrange(-20, 21))) for c in base)
        draw.rectangle([x, y, x + w, y + h], fill=colour)
    return image


def darken(image, factor):
    return image.point([round(v * factor) for v in range(256)] * 3)


def codes(report):
    return {issue["code"] for issue in report["issues"]}


# ---------------------------------------------------------------- looking at a photo

def test_a_sharp_well_lit_photo_is_good_and_a_blurred_copy_is_not():
    sharp = textured()
    assert photos.sharpness(sharp) > 0.85
    assert photos.sharpness(sharp.filter(ImageFilter.GaussianBlur(6))) < photos.SOFT_BAD
    good = photos.analyze(sharp)
    assert good["verdict"] == "good" and good["score"] == 100 and good["issues"] == []
    soft = photos.analyze(sharp.filter(ImageFilter.GaussianBlur(6)))
    assert "soft" in codes(soft) and any(i["code"] == "soft" and i["level"] == "bad" for i in soft["issues"])
    assert soft["verdict"] in ("ok", "weak") and soft["score"] < good["score"]


def _through_jpeg(image, quality):
    out = io.BytesIO()
    image.save(out, "JPEG", quality=quality)
    return Image.open(io.BytesIO(out.getvalue())).convert("RGB")


def test_a_blurry_photo_is_still_caught_after_jpeg_compression_fakes_fine_detail():
    sharp = textured()
    for quality in (60, 75, 90):
        assert photos.sharpness(_through_jpeg(sharp, quality)) > 0.85              # compression doesn't make it "soft"
        blurred = _through_jpeg(sharp.filter(ImageFilter.GaussianBlur(6)), quality)
        assert photos.sharpness(blurred) < photos.SOFT_WARN, quality
    assert "soft" in codes(photos.analyze(_through_jpeg(sharp.filter(ImageFilter.GaussianBlur(8)), 60)))


def test_each_problem_is_named_in_words_a_person_can_act_on():
    sharp = textured()
    assert "small" in codes(photos.analyze(sharp.resize((480, 360))))
    assert "dark" in codes(photos.analyze(darken(sharp, 0.4)))
    assert "bright" in codes(photos.analyze(sharp.point([min(255, v + 110) for v in range(256)] * 3)))
    assert "flat" in codes(photos.analyze(Image.new("RGB", (1600, 1200), (128, 128, 128))))
    assert "shape" in codes(photos.analyze(sharp.crop((0, 0, 600, 1200))))
    for issue in photos.analyze(darken(sharp, 0.4))["issues"]:
        assert issue["text"].endswith((".", "!")) and issue["tip"]


def test_the_size_checks_judge_the_real_photo_not_the_small_copy_used_for_speed():
    tiny_copy = textured((400, 300))
    assert "small" in codes(photos.analyze(tiny_copy))
    assert "small" not in codes(photos.analyze(tiny_copy, full_size=(2400, 1800)))


def test_scores_lose_15_for_a_warning_and_35_for_a_bad_problem():
    report = photos.analyze(textured((900, 700)))
    assert [(i["code"], i["level"]) for i in report["issues"]] == [("small", "warn")] and report["score"] == 85
    assert photos.analyze(textured((500, 400)))["score"] == 65 and photos.analyze(textured((500, 400)))["verdict"] == "ok"


def test_a_plain_or_odd_image_never_crashes_the_analysis():
    assert photos.sharpness(Image.new("RGB", (400, 300), (10, 10, 10))) == 1.0      # nothing to blur away: not "soft"
    for mode in ("L", "RGBA", "P"):
        assert photos.analyze(Image.new(mode, (900, 700)).convert("RGB"))["width"] == 900


def test_a_photo_file_is_analysed_once_and_again_when_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "a.jpg"
    textured((1300, 1000)).save(path, "JPEG")
    calls = []
    real = photos.analyze
    monkeypatch.setattr(photos, "analyze", lambda *a, **k: calls.append(1) or real(*a, **k))
    photos._report_for.cache_clear()
    first = photos.report_for(path)
    assert photos.report_for(path) == first and len(calls) == 1
    textured((1300, 1000), seed=9).save(path, "JPEG")
    import os
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 5))
    photos.report_for(path)
    assert len(calls) == 2


def test_a_file_that_is_not_a_photo_has_no_report(tmp_path):
    (tmp_path / "x.jpg").write_bytes(b"not a photo")
    assert photos.report_for(tmp_path / "x.jpg") is None and photos.report_for(tmp_path / "missing.jpg") is None


def test_a_sideways_phone_photo_is_judged_by_its_real_shape(tmp_path):
    path = tmp_path / "sideways.jpg"
    image = textured((1600, 900))
    exif = Image.Exif()
    exif[0x0112] = 6                                         # rotate 90 degrees when shown
    image.save(path, "JPEG", exif=exif)
    report = photos.report_for(path)
    assert (report["width"], report["height"]) == (900, 1600)


def test_notes_are_sentences_with_the_photos_name():
    report = photos.analyze(darken(textured(), 0.4))
    notes = photos.notes(report, "kitchen.jpg")
    assert notes and all(n.startswith("kitchen.jpg: ") for n in notes) and photos.notes(None) == []


# ---------------------------------------------------------------- improving it

def mean(image):
    from PIL import ImageStat
    return ImageStat.Stat(image.convert("L")).mean[0]


def test_a_dark_photo_is_lifted_and_a_bright_one_is_not_made_brighter():
    dark = darken(textured(), 0.55)
    assert mean(photos.enhance(dark)) > mean(dark) + 8
    bright = textured(base=(200, 198, 190))
    assert mean(photos.enhance(bright)) <= mean(bright) + 1


def test_a_flat_photo_gains_contrast():
    from PIL import ImageStat
    flat = textured(base=(128, 126, 122)).point([round(100 + v * 0.25) for v in range(256)] * 3)
    before = ImageStat.Stat(flat.convert("L")).stddev[0]
    assert ImageStat.Stat(photos.enhance(flat).convert("L")).stddev[0] > before * 1.4


def test_a_photo_in_the_sweet_spot_comes_back_almost_as_it_went_in():
    from PIL import ImageChops, ImageEnhance, ImageStat
    good = ImageEnhance.Color(textured(base=(128, 120, 105), spread=150).resize((800, 600))).enhance(2.6)
    report = photos.analyze(good)
    assert report["contrast"] >= 58 and 118 <= report["brightness"] <= 178 and report["saturation"] >= 0.40, report
    diff = ImageStat.Stat(ImageChops.difference(good, photos.enhance(good)).convert("L")).mean[0]
    assert diff < 6                                           # only a touch of sharpening


def test_enhancing_keeps_the_size_and_accepts_any_mode():
    for mode in ("RGB", "RGBA", "L"):
        source = textured((400, 300)).convert(mode)
        assert photos.enhance(source).size == (400, 300)


# ---------------------------------------------------------------- cropping it

def test_a_crop_keeps_the_detailed_part_not_just_the_middle():
    wide = Image.new("RGB", (1600, 600), (128, 128, 128))
    detail = textured((500, 600), seed=3)
    wide.paste(detail, (1100, 0))                            # all the detail is at the far right
    from PIL import ImageStat
    centre = ImageStat.Stat(photos.ImageOps.fit(wide, (600, 600)).convert("L")).stddev[0]
    smart = ImageStat.Stat(photos.smart_fit(wide, 600, 600).convert("L")).stddev[0]
    assert photos.smart_fit(wide, 600, 600).size == (600, 600) and smart > centre + 10


def test_a_photo_that_would_lose_most_of_itself_is_shown_whole_over_a_blurred_copy():
    tall = Image.new("RGB", (300, 1200), (40, 200, 40))
    ImageDraw.Draw(tall).rectangle([0, 0, 300, 100], fill=(220, 30, 30))          # a red top band
    ImageDraw.Draw(tall).rectangle([0, 1100, 300, 1200], fill=(30, 30, 220))      # a blue bottom band
    assert photos.kept_share(tall.size, (1080, 930)) < photos.BLUR_FILL_BELOW
    fitted = photos.smart_fit(tall, 1080, 930)
    assert fitted.size == (1080, 930)
    colours = {fitted.getpixel((540, y)) for y in range(0, 930, 6)}
    assert any(r > 180 and g < 90 for r, g, b in colours) and any(b > 180 and r < 90 for r, g, b in colours)   # both ends


def test_kept_share_is_the_part_of_the_photo_a_cover_crop_keeps():
    assert photos.kept_share((1000, 1000), (500, 500)) == pytest.approx(1.0)
    assert photos.kept_share((2000, 1000), (1000, 1000)) == pytest.approx(0.5)
    assert photos.kept_share((1000, 2000), (1000, 1000)) == pytest.approx(0.5)


def test_prepare_fits_and_improves_and_can_skip_the_improving():
    dark = darken(textured((1400, 1000)), 0.5)
    improved, plain = photos.prepare(dark, 540, 465), photos.prepare(dark, 540, 465, improve=False)
    assert improved.size == plain.size == (540, 465) and mean(improved) > mean(plain) + 8


# ---------------------------------------------------------------- what an upload becomes

def jpeg_with_gps(size=(1600, 900), orientation=6):
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "SomeCameraMaker"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (25.0, 24.0, 0.0), "E", (55.0, 30.0, 0.0)
    out = io.BytesIO()
    textured(size).save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_an_upload_is_turned_upright_and_loses_its_gps_and_camera_details():
    data = jpeg_with_gps()
    assert Image.open(io.BytesIO(data)).getexif().get_ifd(0x8825)              # the original does carry a location
    clean, size = photos.clean_upload(data)
    stored = Image.open(io.BytesIO(clean))
    assert stored.format == "JPEG" and size == (900, 1600) == stored.size      # turned upright
    assert not stored.getexif() and "exif" not in stored.info and b"SomeCameraMaker" not in clean


def test_a_huge_photo_is_reduced_and_a_transparent_png_is_put_on_white():
    huge, size = photos.clean_upload(_png((5000, 3000), (10, 120, 200, 255)))
    assert max(size) == photos.MAX_SIDE
    clear = Image.open(io.BytesIO(photos.clean_upload(_png((40, 40), (0, 0, 0, 0)))[0])).convert("RGB")
    assert clear.getpixel((20, 20))[0] > 240 and huge


def _png(size, colour):
    out = io.BytesIO()
    Image.new("RGBA", size, colour).save(out, "PNG")
    return out.getvalue()


def test_something_that_is_not_a_photo_is_refused():
    with pytest.raises(OSError):
        photos.clean_upload(b"definitely not an image")


# ---------------------------------------------------------------- photos as they are posted

def test_publishable_copies_are_improved_named_alike_and_removed_afterwards(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.png"
    darken(textured((900, 700)), 0.5).save(a, "JPEG")
    darken(textured((900, 700), seed=2), 0.5).save(b, "PNG")
    with photos.publishable([a, b]) as ready:
        assert [p.name for p in ready] == ["a.jpg", "b.jpg"] and all(p.is_file() for p in ready)
        assert ready[0].parent != tmp_path and mean(Image.open(ready[0])) > mean(Image.open(a)) + 5
        folder = ready[0].parent
    assert not folder.exists() and a.is_file() and b.is_file()            # the originals are untouched, the copies gone


def test_publishable_passes_the_originals_through_when_off_or_when_a_photo_cannot_be_read(tmp_path):
    good, bad = tmp_path / "g.jpg", tmp_path / "bad.jpg"
    textured((600, 400)).save(good, "JPEG")
    bad.write_bytes(b"broken")
    with photos.publishable([good, bad], improve=False) as ready:
        assert ready == [good, bad]
    with photos.publishable([good, bad]) as ready:
        assert ready[1] == bad and ready[0] != good                        # the unreadable one is posted as it is
    with photos.publishable([]) as ready:
        assert ready == []
