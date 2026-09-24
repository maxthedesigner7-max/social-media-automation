"""Imagery in the dashboard: the Photos page, the editor's background photo, the photo setting, and the Photo layouts."""
import html as htmllib
import io
import random
import re

import pytest
from PIL import Image, ImageDraw

import approvals
import arabic
import config
import content_generator
import dashboard_app
import look_previews
import look_packs
import photo_library as lib
import poster_generator as pg
import store

needs_font = pytest.mark.skipif(not arabic.available(), reason="no font with Arabic letters on this machine")

COPY = {"headline": "Get your security deposit back in full", "body": "Document the condition on move-in.",
        "caption": "A caption.", "caption_ar": "تعليق.", "hashtags": ["ajman"],
        "headline_ar": "استرد مبلغ التأمين كاملًا", "body_ar": "وثّق حالة الشقة."}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


@pytest.fixture(autouse=True)
def no_claude(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("photos must not call Claude")
    monkeypatch.setattr(content_generator, "generate_copy", refuse)


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, url, **data):
    return client.post(url, data={"csrf_token": csrf(client), **data})


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def picture(size=(1400, 1000), seed=1, base=(120, 118, 112), fmt="JPEG", gps=False):
    rng = random.Random(seed)
    image = Image.new("RGB", size, base)
    draw = ImageDraw.Draw(image)
    for _ in range(int(size[0] * size[1] / 5000)):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        shift = rng.randrange(-110, 111)
        draw.rectangle([x, y, x + rng.randrange(20, 160), y + rng.randrange(20, 160)],
                       fill=tuple(max(0, min(255, c + shift)) for c in base))
    out = io.BytesIO()
    if gps:
        exif = Image.Exif()
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[1], gps_ifd[2], gps_ifd[3], gps_ifd[4] = "N", (25.0, 24.0, 0.0), "E", (55.0, 30.0, 0.0)
        image.save(out, fmt, exif=exif)
    else:
        image.save(out, fmt)
    return out.getvalue()


def solid(colour, size=(1200, 900)):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


def upload(client, *files, **extra):
    data = {"csrf_token": csrf(client), "photos": [(io.BytesIO(data), name) for name, data in files], **extra}
    return client.post("/library/upload", data=data, content_type="multipart/form-data", follow_redirects=True)


def tip(item_id="t1", **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", "copy_override": COPY, **extra}


def form(**extra):
    return {"action": "update", "template": "photo_story", "theme": "orange", "font": "arial", "headline": "H", "body": "b",
            "caption": "c", "caption_ar": "", "hashtags": "", "headline_ar": "", "body_ar": "", **extra}


# ---------------------------------------------------------------- the Photos page

def test_the_photos_page_starts_empty_and_explains_what_photos_are_for(client, isolated_project):
    html = client.get("/library").get_data(as_text=True)
    assert "No photos yet" in html and "Photo story" in html and 'name="photos"' in html and "multiple" in html
    assert '<a href="/library" aria-current="page">Photos</a>' in html


def test_uploaded_photos_are_stored_clean_and_shown_with_a_verdict(client, isolated_project):
    response = upload(client, ("Ajman Tower.jpg", picture(gps=True)))
    assert "Added 1 photo to your library." in notices(response)[0]
    name = lib.names()[0]
    stored = Image.open(config.LIBRARY_DIR / name)
    assert name.startswith("ajman-tower-") and not stored.getexif().get_ifd(0x8825)      # the GPS location is gone
    html = response.get_data(as_text=True)
    assert "Good photo" in html and f"/library/{name}/thumb.jpg" in html and "1 in your library" in html
    assert "Sharp, well lit and big enough." in html


def test_a_weak_photo_is_added_but_the_person_is_told_what_is_wrong_and_how_to_fix_it(client, isolated_project):
    response = upload(client, ("blurry-small.jpg", picture((500, 380))))
    texts = notices(response)
    assert "Added 1 photo" in texts[0] and any("blurry-small.jpg: Only 500 pixels across" in t for t in texts)
    assert "Use the original from the camera" in " ".join(texts)
    assert "Usable" in response.get_data(as_text=True)                       # 65 out of 100: usable, not good


def test_a_file_that_is_not_a_photo_is_refused_and_nothing_is_stored(client, isolated_project):
    response = upload(client, ("virus.jpg", b"MZ\x90\x00 not an image"))
    assert "isn't a readable image" in notices(response)[0] and lib.names() == []
    assert "Choose at least one photo" in notices(client.post("/library/upload", data={"csrf_token": csrf(client)},
                                                              follow_redirects=True))[0]


def test_only_twenty_photos_are_added_in_one_go(client, isolated_project, monkeypatch):
    small = picture((900, 700))
    response = upload(client, *[(f"p{n}.jpg", small) for n in range(23)])
    assert lib.count() == 20 and "Only the first 20 photos were added" in " ".join(notices(response))


def test_a_full_library_says_so_instead_of_growing(client, isolated_project, monkeypatch):
    monkeypatch.setattr(lib, "MAX_PHOTOS", 1)
    upload(client, ("a.jpg", picture(seed=1)))
    response = upload(client, ("b.jpg", picture(seed=2)))
    assert lib.count() == 1 and "holds at most 1 photo" in " ".join(notices(response))


def test_adding_and_deleting_need_the_csrf_token(client, isolated_project):
    assert client.post("/library/upload", data={"photos": (io.BytesIO(picture()), "a.jpg")},
                       content_type="multipart/form-data").status_code == 403
    upload(client, ("a.jpg", picture()))
    assert client.post(f"/library/{lib.names()[0]}/delete").status_code == 403 and lib.count() == 1


def test_deleting_a_photo_removes_it_and_sends_the_posts_that_chose_it_back_to_automatic(client, queue_file, isolated_project):
    upload(client, ("a.jpg", picture(seed=1)), ("b.jpg", picture(seed=2)))
    a, b = lib.names()
    queue_file.write([tip("t1", background_photo=a), tip("t2", background_photo=a), tip("t3", background_photo=b)])
    html = client.get("/library").get_data(as_text=True)
    assert "Chosen for 2 posts." in html and "2 posts that chose it will pick a photo automatically" in html
    response = post(client, f"/library/{a}/delete")
    assert response.status_code == 302 and lib.names() == [b]
    text = notices(client.get("/library"))[0]
    assert "Deleted the photo." in text and "2 posts that used it now pick a photo automatically" in text
    saved = {i["id"]: i.get("background_photo") for i in queue_file.read()}
    assert saved == {"t1": None, "t2": None, "t3": b}
    assert "isn't in the library" in notices(client.get(post(client, f"/library/{a}/delete").headers["Location"]))[0]


def test_thumbnails_and_full_photos_are_served_and_bad_names_are_a_404(client, isolated_project):
    upload(client, ("a.jpg", picture()))
    name = lib.names()[0]
    thumb = client.get(f"/library/{name}/thumb.jpg")
    assert thumb.status_code == 200 and thumb.mimetype == "image/jpeg"
    assert max(Image.open(io.BytesIO(thumb.data)).size) <= 480
    assert client.get(f"/library/{name}/thumb.jpg").data == thumb.data
    assert client.get(f"/library/{name}").status_code == 200
    for bad in ("nope.jpg", "..%2Fsecret.jpg", "a.png"):
        assert client.get(f"/library/{bad}/thumb.jpg").status_code == 404 and client.get(f"/library/{bad}").status_code == 404


# ---------------------------------------------------------------- the editor

def choices(html):
    return re.findall(r'name="background_photo" value="([^"]*)" data-instant( checked)?', html)


def test_a_text_post_in_a_photo_layout_can_pick_its_background_from_the_library(client, queue_file, isolated_project):
    upload(client, ("a.jpg", picture(seed=1)), ("b.jpg", picture(seed=2)))
    a, b = lib.names()
    queue_file.write([tip(template="photo_story", background_photo=b)])
    found = choices(client.get("/queue/t1/design").get_data(as_text=True))
    assert [value for value, _ in found] == ["", "none", a, b]
    assert [value for value, checked in found if checked] == [b]


def test_the_default_choice_is_automatic(client, queue_file, isolated_project):
    upload(client, ("a.jpg", picture()))
    queue_file.write([tip(template="photo_story")])
    assert [value for value, checked in choices(client.get("/queue/t1/design").get_data(as_text=True)) if checked] == [""]


def test_other_layouts_and_an_empty_library_explain_instead_of_offering_photos(client, queue_file, isolated_project):
    queue_file.write([tip(template="glass")])
    html = client.get("/queue/t1/design").get_data(as_text=True)
    assert "put a photo from" in html and choices(html) == []
    queue_file.write([tip(template="photo_story")])
    html = client.get("/queue/t1/design").get_data(as_text=True)
    assert "Your photo library is empty" in html and choices(html) == []


def test_choosing_a_background_saves_it_and_draws_the_poster_over_that_photo(client, queue_file, isolated_project):
    upload(client, ("red.jpg", solid((200, 30, 30))), ("blue.jpg", solid((30, 30, 200))))
    red, blue = sorted(lib.names())[1], sorted(lib.names())[0]                      # blue.jpg sorts before red.jpg
    queue_file.write([tip(template="glass")])
    post(client, "/queue/t1/design", **form(background_photo=red))
    assert queue_file.read()[0]["background_photo"] == red
    with Image.open(pg.latest_renders()["t1"]) as poster:
        r, _, b = poster.convert("RGB").getpixel((540, 400))
    assert r > b + 40
    post(client, "/queue/t1/design", **form(background_photo=blue))
    with Image.open(pg.latest_renders()["t1"]) as poster:
        r, _, b = poster.convert("RGB").getpixel((540, 400))
    assert b > r + 40


def test_automatic_and_none_and_unknown_choices(client, queue_file, isolated_project):
    upload(client, ("a.jpg", picture()))
    name = lib.names()[0]
    queue_file.write([tip(template="photo_story", background_photo=name)])
    post(client, "/queue/t1/design", **form(background_photo="none"))
    assert queue_file.read()[0]["background_photo"] == "none"
    post(client, "/queue/t1/design", **form(background_photo="../../etc/passwd"))
    assert queue_file.read()[0]["background_photo"] == "none"                          # an unknown name changes nothing
    post(client, "/queue/t1/design", **form(background_photo=""))
    assert "background_photo" not in queue_file.read()[0]                               # back to automatic
    post(client, "/queue/t1/design", **form(background_photo=name))
    post(client, "/queue/t1/design", **form(template="glass"))                          # not sent at all: left alone
    assert queue_file.read()[0]["background_photo"] == name


def test_a_listing_shows_a_photo_check_for_each_of_its_photos(client, queue_file, isolated_project):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    (photos_dir / "good.jpg").write_bytes(picture())
    (photos_dir / "tiny.jpg").write_bytes(picture((480, 360)))
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1", "location": "Ajman",
                       "photos": ["content/photos/good.jpg", "content/photos/tiny.jpg"], "copy_override": {"headline": "Flat"}}])
    html = client.get("/queue/l1/design").get_data(as_text=True)
    assert "Photo check" in html and "Photo 1 (cover): good" in html and "Photo 2: usable" in html
    assert "Only 480 pixels across" in html and "Sharp, well lit and big enough." in html
    queue_file.write([tip()])
    assert "Photo check" not in client.get("/queue/t1/design").get_data(as_text=True)


def test_the_post_preview_warns_about_a_weak_photo(client, queue_file, isolated_project):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    (photos_dir / "tiny.jpg").write_bytes(picture((480, 360)))
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1", "location": "Ajman",
                       "photos": ["content/photos/tiny.jpg"], "copy_override": {"headline": "Flat", "caption": "c"}}])
    html = client.get("/queue/l1/preview").get_data(as_text=True)
    assert "Photo 1: Only 480 pixels across" in htmllib.unescape(html)


# ---------------------------------------------------------------- the photo setting and approvals

def test_photos_are_improved_by_default_and_the_setting_can_switch_that_off(client, queue_file, isolated_project):
    assert pg.photo_mode() == "auto"
    html = client.get("/settings").get_data(as_text=True)
    assert 'id="poster-photos"' in html and 'name="mode" value="auto" checked' in html and "/library" in html
    assert post(client, "/settings/photo-enhance", mode="off").status_code == 302
    assert store.get_setting("photo_enhance") == "off" and pg.photo_mode() == "off"
    assert "Use my photos exactly as they are" in notices(client.get("/settings#poster-photos"))[0].replace("use", "Use")
    assert "Choose one of the options" in notices(client.get(post(client, "/settings/photo-enhance", mode="max").headers["Location"]))[0]
    assert client.post("/settings/photo-enhance", data={"mode": "off"}).status_code == 403


def test_an_unknown_stored_photo_mode_falls_back_to_the_default(isolated_project):
    store.set_setting("photo_enhance", "sparkle")
    assert pg.photo_mode() == "auto"


def test_a_listing_poster_shows_the_photo_as_uploaded_when_improving_is_off(isolated_project):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    dark = Image.open(io.BytesIO(picture())).point([round(v * 0.45) for v in range(256)] * 3)
    dark.save(photos_dir / "dark.jpg", "JPEG")
    item = {"id": "l1", "type": "listing", "photos": ["content/photos/dark.jpg"]}
    improved = pg._cover_photo(item, 1080, 930)
    store.set_setting("photo_enhance", "off")
    plain = pg._cover_photo(item, 1080, 930)
    assert list(plain.getdata()) == list(pg.cover_resize(pg._open_photo(photos_dir / "dark.jpg"), 1080, 930).getdata())
    from PIL import ImageStat
    assert ImageStat.Stat(improved.convert("L")).mean[0] > ImageStat.Stat(plain.convert("L")).mean[0] + 8


def test_a_poster_with_a_photo_needs_approving_again_when_the_photo_setting_or_photo_changes(isolated_project):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    (photos_dir / "a.jpg").write_bytes(picture())
    listing = {"id": "l1", "type": "listing", "title": "Flat", "photos": ["content/photos/a.jpg"], "copy_override": COPY}
    plain_tip = tip("t1", template="glass")
    before_listing, before_tip = approvals.fingerprint(listing), approvals.fingerprint(plain_tip)
    store.set_setting("photo_enhance", "off")
    assert approvals.fingerprint(listing) != before_listing        # its poster is drawn differently now
    assert approvals.fingerprint(plain_tip) == before_tip          # a post with no photo is unaffected
    store.set_setting("photo_enhance", "auto")
    story = tip("t2", template="photo_story")
    name_a, _ = lib.add(picture(seed=1), "a.jpg")
    name_b, _ = lib.add(picture(seed=2), "b.jpg")
    with_a = approvals.fingerprint({**story, "background_photo": name_a})
    assert with_a != approvals.fingerprint({**story, "background_photo": name_b}) != approvals.fingerprint(story)
    assert approvals.fingerprint({**story, "background_photo": lib.NONE}) != with_a


def test_the_automatic_photo_is_part_of_what_is_approved(isolated_project):
    story = tip("t9", template="photo_story")
    for n in range(4):
        lib.add(picture(seed=n), f"p{n}.jpg")
    first = approvals.fingerprint(story)
    picked = lib.resolve(story).name
    lib.delete(picked)                                              # the automatic choice changes when the library does
    assert lib.resolve(story).name != picked and approvals.fingerprint(story) != first


# ---------------------------------------------------------------- the Photo layouts

@pytest.mark.parametrize("template", pg.PHOTO_TEMPLATES)
def test_a_photo_layout_draws_over_a_library_photo_and_without_any_photo(template, isolated_project):
    item = tip(template=template)
    without = pg.render_poster_image({**item, "theme": "orange", "font": "arial"}, COPY)
    lib.add(picture(base=(30, 90, 200)), "sky.jpg")
    with_photo = pg.render_poster_image({**item, "theme": "orange", "font": "arial"}, COPY)
    assert without.size == with_photo.size == config.POSTER_SIZE and list(without.getdata()) != list(with_photo.getdata())


@needs_font
@pytest.mark.parametrize("template", pg.PHOTO_TEMPLATES)
def test_the_photo_layouts_work_in_arabic_too(template, isolated_project):
    assert template in pg.ARABIC_TEMPLATES
    lib.add(picture(), "a.jpg")
    item = {**tip(template=template), "poster_language": "ar"}
    assert pg.style_for(item, "ar")["template"] == template
    assert pg.render_poster_image(item, COPY).size == config.POSTER_SIZE


def test_photo_looks_and_the_photos_pack_wait_for_a_photo(isolated_project):
    plain = [look["key"] for look in pg.looks_for("tip")]
    assert not any(key.startswith("photo-") for key in plain)
    assert pg.pack_looks(pg.pack_by_key("photos"), "tip") == []
    assert not any(look["template"] in pg.PHOTO_TEMPLATES for look in pg.pack_looks(pg.pack_by_key("everything"), "tip"))
    lib.add(picture(), "a.jpg")
    assert {"photo-story", "photo-frost", "photo-split", "photo-tint"} <= {look["key"] for look in pg.looks_for("tip")}
    assert [look["template"] for look in pg.pack_looks(pg.pack_by_key("photos"), "tip")] == \
        ["photo_story", "photo_frost", "photo_split", "photo_tint"]


def test_restyling_the_queue_with_the_photos_pack_uses_the_photo_layouts(queue_file, isolated_project):
    lib.add(picture(), "a.jpg")
    queue_file.write([tip(f"t{n}") for n in range(1, 5)])
    plan = look_packs.plan(pg.pack_by_key("photos"), store.load_queue())
    assert [row["look"]["template"] for row in plan["rows"]] == ["photo_story", "photo_frost", "photo_split", "photo_tint"]


def test_the_style_gallery_previews_photo_layouts_with_a_sample_picture_never_your_photos(client, isolated_project):
    lib.add(solid_photo := picture(base=(200, 30, 30)), "red.jpg")
    response = client.get("/style-preview/text/photo_story/orange/arial.jpg")
    assert response.status_code == 200 and solid_photo
    image = Image.open(io.BytesIO(response.data)).convert("RGB")
    assert not all(image.getpixel((320, y))[0] > image.getpixel((320, y))[2] + 90 for y in range(120, 400, 40))
    html = client.get("/styles").get_data(as_text=True)
    assert all(f"/style-preview/text/{t}/" in html for t in pg.PHOTO_TEMPLATES)


def test_a_look_thumbnail_is_drawn_again_when_the_photo_setting_changes(client, queue_file, isolated_project):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    (photos_dir / "a.jpg").write_bytes(picture())
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1",
                       "location": "Ajman", "photos": ["content/photos/a.jpg"], "copy_override": {"headline": "Flat"}}])
    client.get("/queue/l1/look/ribbon/orange/arial.jpg")
    assert len(list(look_previews.folder().glob("*.jpg"))) == 1
    store.set_setting("photo_enhance", "off")
    client.get("/queue/l1/look/ribbon/orange/arial.jpg")
    assert len(list(look_previews.folder().glob("*.jpg"))) == 2


def test_the_photos_tab_sits_under_posts(client, isolated_project):
    assert 'aria-current="true">Posts' in client.get("/library").get_data(as_text=True)
