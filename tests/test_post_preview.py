"""The preview: a post as it will look on Facebook and on Instagram, with exactly the text posting sends."""
import html as htmllib
import json
import re

import pytest
from PIL import Image

import config
import content_generator
import dashboard_app
import facebook_poster
import post_preview
import poster_generator
import run_cycle
import setup_check
import store

COPY = {"headline": "Ejari explained", "body": "What to register", "caption": "Register your tenancy contract. "
        "It protects your deposit and your right to stay.", "caption_ar": "سجّل عقد الإيجار.",
        "hashtags": ["ejari", "ajman"]}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path):
    return client.get(path).get_data(as_text=True)


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", html))).strip()


def card(html, network):
    return re.search(rf'<article class="pv-card pv-{network}".*?</article>', html, re.S).group(0)


# ---------------------------------------------------------------- where the feed cuts it off

def test_text_that_fits_is_not_folded():
    assert post_preview.fold("Short and sweet.", 150, 3) == ("Short and sweet.", "")


def test_the_fold_ends_on_a_whole_word_and_the_rest_keeps_its_space():
    shown, rest = post_preview.fold("one two three four five", 12, 3)
    assert (shown, rest) == ("one two", " three four five") and shown + rest == "one two three four five"


def test_the_fold_comes_after_the_last_line_that_fits():
    assert post_preview.fold("a\nb\nc\nd", 150, 3) == ("a\nb\nc", "\nd")
    assert post_preview.fold("first line\n" + "x" * 200, 20, 3) == ("first line", "\n" + "x" * 200)


def test_one_long_first_word_is_cut_where_the_room_ends():
    assert post_preview.fold("x" * 20, 8, 2) == ("x" * 8, "x" * 12)


def test_lines_mark_the_fold_and_hide_what_comes_after_it():
    found = post_preview.lines_for("one two three\n\nسجّل عقد الإيجار #ejari", (8, 3))
    lines = found["lines"]
    assert found["folded"] and [line["hidden"] for line in lines] == [False, True, True]
    assert lines[0]["fold_here"] and lines[0]["rest"] == [("text", " three")]
    assert lines[1]["blank"] and lines[2]["arabic"] and ("tag", "#ejari") in lines[2]["segments"]


def test_hashtags_and_links_are_picked_out_arabic_ones_too():
    assert post_preview._segments("Rent #عجمان at https://wa.me/1 now") == [
        ("text", "Rent "), ("tag", "#عجمان"), ("text", " at "), ("link", "https://wa.me/1"), ("text", " now")]


# ---------------------------------------------------------------- what to check before it goes out

def tones(found):
    return {c["tone"] + ": " + c["text"] for c in found}


def test_checks_say_what_goes_out_and_what_instagram_will_do_with_it():
    base = dict(gallery=0, permit_needed=None, instagram_linked=True)
    quiet = post_preview.checks({"type": "tip"}, COPY, "Hi", "Hi", **base)
    assert tones(quiet) == {"ok: The Arabic caption goes out with it, after the English one."}
    long = "x " * 1200 + " ".join(f"#t{n}" for n in range(31))
    loud = tones(post_preview.checks({"type": "tip"}, {**COPY, "caption_ar": ""}, long + " https://x.y",
                                     facebook_poster.ig_caption(long), **{**base, "instagram_linked": False}))
    assert "info: English only: this post has no Arabic caption." in loud
    assert any(t.startswith("warning: Instagram allows 30 hashtags; this has 31") for t in loud)
    assert any(t.startswith("warning: The caption is 2,") and "Instagram stops at 2,200" in t for t in loud)
    assert "info: Links can be tapped on Facebook but not in an Instagram caption." in loud
    assert any("Instagram isn't linked yet" in t for t in loud)


def test_checks_for_videos_photo_posts_and_permits():
    base = dict(permit_needed=None, instagram_linked=True)
    video = tones(post_preview.checks({"type": "video"}, COPY, "c", "c", gallery=0, **base))
    assert "info: Videos go to Facebook only; Instagram gets nothing for this post." in video
    photos = tones(post_preview.checks({"type": "listing"}, COPY, "c", "c", gallery=11, **base))
    assert any("12 pictures" in t and "Instagram takes the first 10" in t for t in photos)
    permit = post_preview.checks({"type": "listing"}, COPY, "c", "c", gallery=0, permit_needed="Add the permit.",
                                 instagram_linked=True)
    assert {"tone": "warning", "text": "Add the permit."} in permit


# ---------------------------------------------------------------- the page

def test_the_page_shows_the_post_on_both_feeds_with_exactly_the_text_that_goes_out(client, queue_file, tip):
    queue_file.write([tip("tip-1", copy_override=COPY)])
    poster_for("tip-1")
    html = page(client, "/queue/tip-1/preview")
    expected = run_cycle.final_caption(tip("tip-1"), COPY)
    assert text(card(html, "fb")).count("Register your tenancy contract.") == 1
    for network in ("fb", "ig"):
        body = card(html, network)
        assert 'src="/posters/20260101-120000_tip-1.png"' in body and 'alt="Poster: Property Tip. Ejari explained.' in body
        caption = re.search(r'<div class="pv-text[^"]*" data-fold="[^"]*">(.*?)</div>', body, re.S).group(1)
        lines = re.findall(r"<p [^>]*>(.*?)</p>", caption, re.S)
        assert "\n".join(text(line) for line in lines) == expected, network     # every character, in order
    assert 'data-fold="See more"' in card(html, "fb") and 'data-fold="more"' in card(html, "ig")
    assert '<p class="pv-line" dir="auto" lang="ar"' in html                    # the Arabic caption, marked
    assert '<span class="pv-tag">#ejari</span>' in html
    assert "Expected to go out" in html and "The Arabic caption goes out with it" in html


def test_the_page_is_part_of_the_queue_tab_and_reached_from_the_post(client, queue_file, tip):
    queue_file.write([tip("tip-1", copy_override=COPY)])
    html = page(client, "/queue/tip-1/preview")
    assert 'aria-current="true">Posts' in html and 'aria-current="page">Queue' in html
    assert 'href="/queue?item=tip-1">' in html and 'href="/queue/tip-1/design"' in html
    assert 'href="/queue/tip-1/preview"' in page(client, "/queue?item=tip-1")      # the inspector's Preview


def test_the_page_reads_and_writes_nothing_and_asks_claude_nothing(client, queue_file, tip, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the preview page must not ask Claude or draw a poster")
    monkeypatch.setattr(content_generator, "generate_copy", refuse)
    monkeypatch.setattr(run_cycle, "preview", refuse)
    monkeypatch.setattr(poster_generator, "generate_poster", refuse)
    queue_file.write([tip("tip-1", copy_override=COPY), tip("tip-2")])
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    for item_id in ("tip-1", "tip-2"):
        assert client.get(f"/queue/{item_id}/preview").status_code == 200
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before and not config.OUTPUT_DIR.exists()


def test_without_saved_text_it_offers_to_write_it_or_points_at_the_editor(client, queue_file, tip):
    queue_file.write([tip("tip-1"), tip("d-1", status="draft")])
    pending = page(client, "/queue/tip-1/preview")
    assert "There is nothing to preview yet" in pending and 'class="pv-card' not in pending
    assert re.search(r'<form method="post" action="/queue/tip-1/preview".*?data-busy="Preparing…"', pending, re.S)
    draft = page(client, "/queue/d-1/preview")
    assert "Write it in the poster editor" in draft and 'action="/queue/d-1/preview"' not in draft


def test_writing_it_takes_you_back_to_the_preview(client, queue_file, tip, monkeypatch):
    queue_file.write([tip("tip-1")])
    monkeypatch.setattr(run_cycle, "post_item_now", lambda item_id, dry_run=False: {"final_caption": "c"})
    client.get("/")
    with client.session_transaction() as s:
        token = s["csrf"]
    response = client.post("/queue/tip-1/preview", data={"csrf_token": token})
    assert response.status_code == 302 and response.headers["Location"].endswith("/queue/tip-1/preview")


def test_a_listing_with_photos_is_a_photo_post_on_both(client, queue_file):
    photos = config.BASE_DIR / "content" / "photos"
    photos.mkdir(parents=True, exist_ok=True)
    names = [f"p{n}.jpg" for n in range(6)]
    for name in names:
        Image.new("RGB", (8, 8), "blue").save(photos / name)
    queue_file.write([{"id": "l-1", "type": "listing", "status": "pending", "title": "2BHK", "price": "AED 1",
                       "location": "Ajman", "photos": [f"content/photos/{n}" for n in names], "copy_override": COPY}])
    poster_for("l-1")
    html = page(client, "/queue/l-1/preview")
    fb = card(html, "fb")
    assert fb.count('<div class="pv-fb-cell">') == 3 and "+2<span" in fb and 'alt="Photo 2 of 6"' in fb
    assert "1/6<span" in card(html, "ig") and len(re.findall(r"<i(?: class=\"is-on\")?></i>", card(html, "ig"))) == 6
    assert "A photo post with 6 pictures" in html


def test_a_video_goes_to_facebook_only(client, queue_file):
    queue_file.write([{"id": "v-1", "type": "video", "status": "pending", "title": "Tour",
                       "video_path": "content/videos/none.mp4", "copy_override": COPY}])
    html = page(client, "/queue/v-1/preview")
    assert "The video file isn't in the project folder." in card(html, "fb")
    assert 'class="pv-card pv-ig"' not in html and "Videos are posted to Facebook only" in html


def test_a_posted_post_says_when_and_links_to_it(client, queue_file, tip):
    queue_file.write([tip("pr-1", status="posted", fb_post_id="PAGE_1", posted_at=store.now_iso(), copy_override=COPY)])
    html = page(client, "/queue/pr-1/preview")
    assert "Posted just now." in text(html)
    assert 'href="https://www.facebook.com/PAGE_1" target="_blank" rel="noopener noreferrer"' in html
    assert "Expected to go out" not in html


def test_the_page_name_comes_from_the_last_connection_test(client, queue_file, tip):
    queue_file.write([tip("tip-1", copy_override=COPY)])
    assert "<strong>Swiss Properties</strong>" in page(client, "/queue/tip-1/preview")        # never tested: brand
    config.SETUP_CHECK_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.SETUP_CHECK_PATH.write_text(json.dumps({"at": "2026-09-20T10:00:00+04:00", "results": {
        "facebook_connection": {"state": "done", "detail": 'Connected to the Page "Swiss Properties Ajman".'},
        "instagram_connection": {"state": "attention", "detail": "No Instagram account is linked."}}}))
    assert setup_check.tested_connections() == {"page_name": "Swiss Properties Ajman", "instagram": False}
    html = page(client, "/queue/tip-1/preview")
    assert "<strong>Swiss Properties Ajman</strong>" in html and "Instagram isn't linked yet" in text(html)
