import json
from types import SimpleNamespace

import pytest
from PIL import Image

import config
import content_generator
import facebook_poster
import poster_generator
import run_cycle
import store
import sync_listings
import topic_refill

COPY = {"headline": "Headline", "body": "Body", "caption": "Caption", "caption_ar": "عربي", "hashtags": ["ajman", "rent"]}


@pytest.fixture
def pipeline(monkeypatch, isolated_project):
    """Fake Claude, poster renderer and Facebook/Instagram - records what was called."""
    calls = SimpleNamespace(copy=[], fb_photo=[], fb_carousel=[], fb_video=[], ig=[], ig_carousel=[], fail_fb=None,
                            fail_ig=None)
    for name, value in (("FB_PAGE_ID", "PAGE"), ("FB_PAGE_ACCESS_TOKEN", "TOKEN"), ("ANTHROPIC_API_KEY", "KEY")):
        monkeypatch.setattr(config, name, value)         # a real run needs them (and refuses to start without)

    def no_topic_top_up(queue):                          # with a key set, the top-up would try (and retry) a real call
        raise RuntimeError("Claude is not reachable in tests.")
    monkeypatch.setattr(topic_refill, "generate_topics", no_topic_top_up)

    def fake_copy(item):
        calls.copy.append(item["id"])
        return dict(COPY)

    def fake_poster(item, copy):
        path = isolated_project / f"{item['id']}.png"
        Image.new("RGB", (8, 8)).save(path)
        return path

    def fb_photo(path, caption):
        if calls.fail_fb:
            raise calls.fail_fb
        calls.fb_photo.append(caption)
        return f"PAGE_{len(calls.fb_photo)}"

    def ig(path, caption):
        if calls.fail_ig:
            raise calls.fail_ig
        calls.ig.append(caption)
        return f"IG_{len(calls.ig)}"

    monkeypatch.setattr(content_generator, "generate_copy", fake_copy)
    monkeypatch.setattr(poster_generator, "generate_poster", fake_poster)
    monkeypatch.setattr(facebook_poster, "post_photo", fb_photo)
    monkeypatch.setattr(facebook_poster, "post_carousel",
                        lambda paths, cap: (calls.fb_carousel.append((paths, cap)), "PAGE_C")[1])
    monkeypatch.setattr(facebook_poster, "post_video",
                        lambda path, cap: (calls.fb_video.append((path, cap)), "PAGE_V")[1])
    monkeypatch.setattr(facebook_poster, "post_instagram_photo", ig)
    monkeypatch.setattr(facebook_poster, "post_instagram_carousel",
                        lambda paths, cap: (calls.ig_carousel.append((paths, cap)), "IG_C")[1])
    return calls


def logged():
    lines: list[str] = []
    return lines, lines.append


def test_happy_path_posts_logs_and_cross_posts(pipeline, queue_file, tip):
    queue_file.write([tip()])
    lines, log = logged()
    assert run_cycle.run(log=log) == 0

    item = queue_file.read()[0]
    assert item["status"] == "posted" and item["fb_post_id"] == "PAGE_1" and item["ig_post_id"] == "IG_1"
    caption = pipeline.fb_photo[0]
    assert "Caption" in caption and "عربي" in caption and "#ajman #rent" in caption
    row = store.read_log()[0]
    assert row["fb_post_id"] == "PAGE_1" and row["ig_post_id"] == "IG_1"
    assert any("Posted to Facebook: PAGE_1" in m for m in lines)


def test_dry_run_changes_nothing_and_posts_nothing(pipeline, queue_file, tip):
    queue_file.write([tip()])
    run_cycle.run(dry_run=True, log=lambda m: None)
    assert queue_file.read()[0]["status"] == "pending"
    assert not pipeline.fb_photo and not store.read_log()
    assert pipeline.copy == ["tip-1"]


def test_empty_queue_is_a_clean_no_op(pipeline, queue_file):
    queue_file.write([])
    lines, log = logged()
    assert run_cycle.run(log=log) == 0
    assert any("No pending content" in m for m in lines)


def test_facebook_failure_releases_the_item_for_a_later_retry(pipeline, queue_file, tip):
    queue_file.write([tip()])
    pipeline.fail_fb = RuntimeError("Facebook API error (190): token expired")
    with pytest.raises(RuntimeError, match="token expired"):
        run_cycle.run(log=lambda m: None)
    item = queue_file.read()[0]
    assert item["status"] == "pending" and item["attempts"] == 1 and "token expired" in item["last_error"]
    assert not store.read_log()


def test_failing_item_does_not_block_the_queue_and_is_eventually_parked(pipeline, queue_file, tip):
    queue_file.write([tip("bad"), tip("good")])
    pipeline.fail_fb = RuntimeError("nope")
    with pytest.raises(RuntimeError):
        run_cycle.run(log=lambda m: None)            # bad: attempt 1
    pipeline.fail_fb = None
    run_cycle.run(log=lambda m: None)                # good goes next, not bad again
    by_id = {i["id"]: i for i in queue_file.read()}
    assert by_id["good"]["status"] == "posted" and by_id["bad"]["status"] == "pending"

    pipeline.fail_fb = RuntimeError("nope")
    for _ in range(config.MAX_ATTEMPTS - 1):
        with pytest.raises(RuntimeError):
            run_cycle.run(log=lambda m: None)
    assert {i["id"]: i["status"] for i in queue_file.read()}["bad"] == "failed"
    lines, log = logged()
    run_cycle.run(log=log)                           # nothing pending any more
    assert any("No pending" in m for m in lines)


def test_ambiguous_network_failure_never_auto_retries(pipeline, queue_file, tip):
    queue_file.write([tip()])
    pipeline.fail_fb = facebook_poster.GraphError("connection dropped", ambiguous=True)
    with pytest.raises(RuntimeError, match="may or may not have gone out"):
        run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posting"       # held for a human, not released
    pipeline.fail_fb = None
    run_cycle.run(log=lambda m: None)
    assert not pipeline.fb_photo                              # and never posted again


def test_instagram_failure_keeps_the_facebook_post(pipeline, queue_file, tip):
    queue_file.write([tip()])
    pipeline.fail_ig = RuntimeError("Instagram API error (10): permission denied")
    lines, log = logged()
    assert run_cycle.run(log=log) == 0
    item = queue_file.read()[0]
    assert item["status"] == "posted" and "permission denied" in item["ig_error"] and "ig_post_id" not in item
    assert store.read_log()[0]["fb_post_id"] == "PAGE_1"
    assert any("Instagram post skipped" in m for m in lines)


def test_override_without_headline_or_caption_is_ignored(pipeline, queue_file, tip):
    queue_file.write([tip("a", copy_override={"headline": "", "caption": ""}),
                      tip("b", copy_override={"headline": "Mine", "caption": "My caption", "hashtags": []})])
    run_cycle.run(log=lambda m: None)
    run_cycle.run(log=lambda m: None)
    assert pipeline.copy == ["a"]                     # only a needed a fresh Claude call
    assert pipeline.fb_photo[1].startswith("My caption")


def test_listing_with_gallery_posts_a_carousel(pipeline, queue_file, isolated_project):
    photos = isolated_project / "content" / "photos"
    photos.mkdir(parents=True)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        Image.new("RGB", (8, 8)).save(photos / name)
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 1", "location": "L",
                       "permit_number": "AJ-1234", "permit_expires": "2999-01-01",   # property ads need a valid permit
                       "photos": ["content/photos/a.jpg", "content/photos/b.jpg", "content/photos/c.jpg"]}])
    run_cycle.run(log=lambda m: None)
    paths, _ = pipeline.fb_carousel[0]
    assert [p.name for p in paths] == ["l1.png", "b.jpg", "c.jpg"]     # poster first, cover photo not repeated
    assert queue_file.read()[0]["fb_post_id"] == "PAGE_C"
    ig_paths, _ = pipeline.ig_carousel[0]                               # Instagram gets the same set, as a carousel
    assert [p.name for p in ig_paths] == ["l1.png", "b.jpg", "c.jpg"] and not pipeline.ig
    assert queue_file.read()[0]["ig_post_id"] == "IG_C"


def test_instagram_gets_at_most_ten_images_of_a_big_gallery(pipeline, queue_file, isolated_project):
    photos = isolated_project / "content" / "photos"
    photos.mkdir(parents=True)
    names = [f"p{n:02d}.jpg" for n in range(13)]
    for name in names:
        Image.new("RGB", (8, 8)).save(photos / name)
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 1", "location": "L",
                       "permit_number": "AJ-1234", "permit_expires": "2999-01-01",
                       "photos": [f"content/photos/{n}" for n in names]}])
    run_cycle.run(log=lambda m: None)
    assert len(pipeline.fb_carousel[0][0]) == 13                       # the poster and the 12 extra photos
    assert len(pipeline.ig_carousel[0][0]) == 10                       # Instagram's limit: the poster and 9 more


def test_video_posts_natively_without_instagram(pipeline, queue_file, isolated_project):
    videos = isolated_project / "content" / "videos"
    videos.mkdir(parents=True)
    (videos / "v.mp4").write_bytes(b"....ftypmp42")
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/v.mp4"}])
    run_cycle.run(log=lambda m: None)
    assert pipeline.fb_video and not pipeline.ig and queue_file.read()[0]["status"] == "posted"
    assert store.read_log()[0]["poster_template"] == ""  # a video has no poster, so no look


def test_a_post_records_the_look_its_poster_was_drawn_with(pipeline, queue_file, tip):
    queue_file.write([tip(template="editorial", theme="ocean"), tip("tip-2")])
    run_cycle.run(log=lambda m: None)
    run_cycle.run(log=lambda m: None)
    first, second = store.read_log()
    # A choice saved on the post wins field by field; the rest comes from the style mode (brand in tests).
    assert (first["poster_template"], first["poster_theme"], first["poster_font"]) == ("editorial", "ocean", "arial")
    assert (second["poster_template"], second["poster_theme"], second["poster_font"]) == ("glass", "orange", "arial")
    assert first["poster_language"] == second["poster_language"] == "en"


def test_video_with_missing_file_fails_cleanly(pipeline, queue_file):
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/nope.mp4"}])
    with pytest.raises(RuntimeError, match="Video file not found"):
        run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "pending"


def test_post_item_now_requires_pending_and_jumps_the_queue(pipeline, queue_file, tip):
    queue_file.write([tip("first"), tip("second"), tip("parked", status="draft")])
    with pytest.raises(store.QueueError, match="not 'pending'"):
        run_cycle.post_item_now("parked")
    with pytest.raises(store.QueueError, match="not 'pending'"):
        run_cycle.post_item_now("parked", dry_run=True)
    result = run_cycle.post_item_now("second", log=lambda m: None)
    assert result["fb_post_id"] == "PAGE_1"
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"first": "pending", "second": "posted", "parked": "draft"}


def test_pms_outage_does_not_stop_the_cycle(pipeline, queue_file, tip, monkeypatch):
    monkeypatch.setattr(config, "PMS_API_URL", "http://pms")
    monkeypatch.setattr(config, "PMS_API_KEY", "k")
    monkeypatch.setattr(sync_listings, "fetch_units", lambda: (_ for _ in ()).throw(RuntimeError("PMS down")))
    queue_file.write([tip()])
    lines, log = logged()
    run_cycle.run(log=log)
    assert any("PMS listing sync skipped" in m for m in lines)
    assert queue_file.read()[0]["status"] == "posted"
    assert json.loads(config.PMS_SYNC_PATH.read_text())["error"] == "PMS down"  # the setup check shows it


def test_no_pms_means_no_sync_record(pipeline, queue_file, tip):
    queue_file.write([tip()])
    run_cycle.run(log=lambda m: None)
    assert not config.PMS_SYNC_PATH.exists()


def test_pms_sync_adds_listings_before_posting(pipeline, queue_file, monkeypatch):
    monkeypatch.setattr(config, "PMS_API_URL", "http://pms")
    monkeypatch.setattr(config, "PMS_API_KEY", "k")
    monkeypatch.setattr(sync_listings, "fetch_units", lambda: [
        {"id": "u1", "title": "2 Bedroom - Tower", "price": "AED 40,000/year", "location": "Street, Ajman", "bedrooms": 2}])
    store.set_setting("permit_rule", "off")  # this test is about the sync order; permits have their own tests
    queue_file.write([])
    run_cycle.run(log=lambda m: None)
    item = queue_file.read()[0]
    assert item["id"] == "listing-pms-u1" and item["status"] == "posted"


def test_low_topic_queue_is_refilled_before_selecting(pipeline, queue_file, tip, monkeypatch):
    monkeypatch.setattr(topic_refill, "generate_topics", lambda q: ["Renewing a tenancy contract step by step", "Why an inspection checklist protects your deposit"])
    queue_file.write([tip("only")])
    lines, log = logged()
    run_cycle.run(log=log)
    items = queue_file.read()
    assert len(items) == 3 and sum(i.get("source") == "auto" for i in items) == 2
    assert any("added 2 new evergreen" in m for m in lines)


def test_refill_failure_is_reported_but_not_fatal(pipeline, queue_file, tip, monkeypatch):
    monkeypatch.setattr(topic_refill, "generate_topics", lambda q: (_ for _ in ()).throw(RuntimeError("no key")))
    queue_file.write([tip()])
    lines, log = logged()
    run_cycle.run(log=log)
    assert any("Topic refill skipped" in m for m in lines) and queue_file.read()[0]["status"] == "posted"


def test_run_and_record_writes_status_for_live_runs_only(pipeline, queue_file, tip):
    queue_file.write([tip()])
    run_cycle.run_and_record(dry_run=True, log=lambda m: None)
    assert not config.LAST_RUN_PATH.exists()                 # a dry run must not overwrite the real status
    run_cycle.run_and_record(dry_run=False, log=lambda m: None)
    data = json.loads(config.LAST_RUN_PATH.read_text())
    assert data["status"] == "success" and data["message"].startswith("Posted to Facebook")

    queue_file.write([tip("t2")])
    pipeline.fail_fb = RuntimeError("bad token")
    with pytest.raises(RuntimeError):
        run_cycle.run_and_record(dry_run=False, log=lambda m: None)
    assert json.loads(config.LAST_RUN_PATH.read_text()) == {**json.loads(config.LAST_RUN_PATH.read_text()), "status": "error"}


def test_main_returns_1_and_reports_errors(pipeline, queue_file, tip, capsys):
    queue_file.write([tip()])
    pipeline.fail_fb = RuntimeError("bad token")
    assert run_cycle.main([]) == 1
    assert "ERROR: bad token" in capsys.readouterr().err
    pipeline.fail_fb = None
    assert run_cycle.main(["--dry-run"]) == 0


def test_override_with_a_headline_but_no_caption_is_not_posted_as_approved(pipeline, queue_file, tip):
    # Regression: a saved override of {"headline": "hi", "caption": ""} once slipped through and would have posted a blank caption.
    queue_file.write([tip("half", copy_override={"headline": "hi", "body": "", "caption": "   ", "caption_ar": "", "hashtags": []})])
    run_cycle.run(log=lambda m: None)
    assert pipeline.copy == ["half"]                               # fresh copy was generated instead
    assert pipeline.fb_photo[0].startswith("Caption")              # ...and that is what was posted


def test_video_override_only_needs_a_caption(pipeline, queue_file, isolated_project):
    videos = isolated_project / "content" / "videos"
    videos.mkdir(parents=True)
    (videos / "v.mp4").write_bytes(b"....ftypmp42")
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/v.mp4",
                       "copy_override": {"headline": "", "caption": "Watch our tour", "hashtags": []}}])
    run_cycle.run(log=lambda m: None)
    assert pipeline.copy == [] and pipeline.fb_video[0][1].startswith("Watch our tour")


# ---------------------------------------------------------------- ad permits: property ads without a valid one are held back

def listing(item_id="l1", **extra):
    return {"id": item_id, "type": "listing", "status": "pending", "title": f"Flat {item_id}", "price": "AED 1",
            "location": "Ajman", **extra}


GOOD = {"permit_number": "AJ-1234", "permit_expires": "2999-01-01"}


def test_an_ad_without_a_permit_is_skipped_and_the_next_post_goes_out(pipeline, queue_file, tip):
    queue_file.write([listing("blocked"), tip("t1")])
    lines, log = logged()
    assert run_cycle.run(log=log) == 0
    by_id = {i["id"]: i for i in queue_file.read()}
    assert by_id["t1"]["status"] == "posted" and by_id["blocked"]["status"] == "pending"
    assert "attempts" not in by_id["blocked"] and pipeline.copy == ["t1"]        # not even a Claude request for it
    assert not any("waiting for a valid ad permit" in m for m in lines)          # something else went out, so no alarm


def test_when_only_held_back_ads_are_left_nothing_is_posted_and_it_says_why(pipeline, queue_file):
    queue_file.write([listing("a"), {**listing("b"), "type": "promotion", "title": "Zero commission"}])
    lines, log = logged()
    assert run_cycle.run(log=log) == 0
    assert pipeline.fb_photo == [] and pipeline.copy == [] and all(i["status"] == "pending" for i in queue_file.read())
    message = next(m for m in lines if "Nothing posted" in m)
    assert "2 pending property ads are waiting for a valid ad permit" in message and "Flat a" in message
    assert "Zero commission" in message and "Settings" in message


def test_the_message_is_singular_for_one_ad_and_the_plain_one_for_an_empty_queue(pipeline, queue_file):
    queue_file.write([listing("only")])
    lines, log = logged()
    run_cycle.run(log=log)
    assert any("1 pending property ad is waiting for a valid ad permit" in m for m in lines)
    queue_file.write([])
    lines, log = logged()
    run_cycle.run(log=log)
    assert any("No pending content in the queue" in m for m in lines)


def test_an_expired_permit_holds_the_ad_back_even_though_it_had_one_when_saved(pipeline, queue_file):
    queue_file.write([listing("old", permit_number="AJ-1", permit_expires="2020-01-01")])
    lines, log = logged()
    run_cycle.run(log=log)
    assert queue_file.read()[0]["status"] == "pending" and pipeline.fb_photo == []
    assert any("waiting for a valid ad permit" in m for m in lines)


def test_an_ad_with_a_valid_permit_posts_with_the_permit_in_the_caption(pipeline, queue_file):
    queue_file.write([listing("ok", **GOOD)])
    run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posted"
    caption = pipeline.fb_photo[0]
    assert caption == "Caption\n\nعربي\n\nAd permit no. AJ-1234\nرقم تصريح الإعلان: AJ-1234\n\n#ajman #rent"
    assert pipeline.ig[0] == caption                                              # Instagram gets the same text


def test_the_caption_has_no_permit_line_when_printing_is_off_or_the_post_is_not_an_ad(pipeline, queue_file, tip):
    store.set_setting("permit_print", False)
    queue_file.write([listing("ok", **GOOD), tip("t1", permit_number="AJ-9")])
    run_cycle.run(log=lambda m: None)
    run_cycle.run(log=lambda m: None)
    assert len(pipeline.fb_photo) == 2 and all("permit" not in c.lower() for c in pipeline.fb_photo)
    store.set_setting("permit_print", True)
    queue_file.write([tip("t2", permit_number="AJ-9")])
    run_cycle.run(log=lambda m: None)
    assert "permit" not in pipeline.fb_photo[-1].lower()                          # a tip is never a property ad


@pytest.mark.parametrize("rule", ["warn", "off"])
def test_the_other_rules_let_an_ad_without_a_permit_go_out(pipeline, queue_file, rule):
    store.set_setting("permit_rule", rule)
    queue_file.write([listing("free")])
    run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posted" and "permit" not in pipeline.fb_photo[0].lower()


def test_videos_and_tips_are_never_held_back(pipeline, queue_file, tip, isolated_project):
    videos = isolated_project / "content" / "videos"
    videos.mkdir(parents=True)
    (videos / "v.mp4").write_bytes(b"x")
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/v.mp4"},
                      tip("t1")])
    run_cycle.run(log=lambda m: None)
    run_cycle.run(log=lambda m: None)
    assert [i["status"] for i in queue_file.read()] == ["posted", "posted"]


def test_a_dry_run_skips_held_back_ads_too_and_generates_nothing_for_them(pipeline, queue_file, tip):
    queue_file.write([listing("blocked"), tip("t1")])
    lines, log = logged()
    run_cycle.run(dry_run=True, log=log)
    assert any("Selected: t1" in m for m in lines) and pipeline.copy == ["t1"] and pipeline.fb_photo == []
    queue_file.write([listing("blocked")])
    pipeline.copy.clear()
    lines, log = logged()
    run_cycle.run(dry_run=True, log=log)
    assert any("waiting for a valid ad permit" in m for m in lines) and pipeline.copy == []


def test_post_now_refuses_a_held_back_ad_but_can_still_preview_it(pipeline, queue_file):
    queue_file.write([listing("blocked")])
    with pytest.raises(store.QueueError, match="blocked can't be posted: No ad permit number"):
        run_cycle.post_item_now("blocked", log=lambda m: None)
    assert queue_file.read()[0]["status"] == "pending" and pipeline.fb_photo == []
    assert "attempts" not in queue_file.read()[0]
    result = run_cycle.post_item_now("blocked", dry_run=True)                    # look, don't post
    assert result["final_caption"].startswith("Caption") and "permit" not in result["final_caption"].lower()


def test_post_now_posts_an_ad_that_has_its_permit(pipeline, queue_file):
    queue_file.write([listing("ok", **GOOD)])
    run_cycle.post_item_now("ok", log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posted" and "Ad permit no. AJ-1234" in pipeline.fb_photo[0]


def test_the_preview_shows_exactly_what_would_be_posted_permit_included(pipeline, queue_file):
    item = listing("ok", **GOOD)
    queue_file.write([item])
    result = run_cycle.preview(item)
    assert result["final_caption"].endswith("Ad permit no. AJ-1234\nرقم تصريح الإعلان: AJ-1234\n\n#ajman #rent")


# ---------------------------------------------------------------- approval before posting

def approved(item):
    """The item as it would be after someone approved it (the fingerprint of exactly what it is now)."""
    import approvals
    return {**item, "approved_hash": approvals.fingerprint(item)}


def test_with_approval_off_unapproved_posts_go_out_as_always(pipeline, queue_file, tip):
    queue_file.write([tip("t1")])
    run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posted"


def test_an_unapproved_post_is_skipped_and_an_approved_one_goes_out(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    queue_file.write([tip("waits"), approved(tip("ok"))])
    lines, log = logged()
    run_cycle.run(log=log)
    by_id = {i["id"]: i for i in queue_file.read()}
    assert by_id["ok"]["status"] == "posted" and by_id["waits"]["status"] == "pending" and "attempts" not in by_id["waits"]
    assert pipeline.copy == ["ok"] and not any("waiting for your approval" in m for m in lines)   # something went out


def test_when_only_unapproved_posts_are_left_nothing_goes_out_and_it_says_why(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    queue_file.write([tip("a"), tip("b")])
    lines, log = logged()
    assert run_cycle.run(log=log) == 0
    assert pipeline.fb_photo == [] and pipeline.copy == [] and all(i["status"] == "pending" for i in queue_file.read())
    message = next(m for m in lines if "Nothing posted" in m)
    assert "2 pending posts are waiting for your approval (Topic for a, Topic for b)" in message and "Queue" in message
    queue_file.write([tip("only")])
    lines, log = logged()
    run_cycle.run(log=log)
    assert any("1 pending post is waiting for your approval (Topic for only)" in m for m in lines)


def test_a_post_edited_after_approval_is_held_again(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    item = approved(tip("a", copy_override={"headline": "H", "caption": "C", "hashtags": []}))
    queue_file.write([{**item, "copy_override": {"headline": "H edited", "caption": "C", "hashtags": []}}])
    lines, log = logged()
    run_cycle.run(log=log)
    assert queue_file.read()[0]["status"] == "pending" and pipeline.fb_photo == []
    assert any("waiting for your approval" in m for m in lines)


def test_ads_mode_lets_tips_through_and_holds_property_ads(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "ads")
    ad = {"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1", "location": "Ajman",
          "permit_number": "AJ-1", "permit_expires": "2999-01-01"}
    queue_file.write([ad, tip("t1")])
    run_cycle.run(log=lambda m: None)
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"l1": "pending", "t1": "posted"}
    queue_file.write([approved(ad)])
    run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["status"] == "posted"


def test_the_message_names_both_reasons_when_a_permit_and_an_approval_are_missing(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1", "location": "A"},
                      tip("t1")])
    lines, log = logged()
    run_cycle.run(log=log)
    message = next(m for m in lines if "Nothing posted" in m)
    assert "1 pending property ad is waiting for a valid ad permit (Flat)" in message
    assert "1 pending post is waiting for your approval (Topic for t1)" in message


def test_a_dry_run_previews_the_next_approved_post_only(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    queue_file.write([tip("waits"), approved(tip("ok"))])
    lines, log = logged()
    run_cycle.run(dry_run=True, log=log)
    assert any("Selected: ok" in m for m in lines) and pipeline.copy == ["ok"]


def test_post_now_is_a_persons_decision_and_needs_no_approval_but_still_respects_permits(pipeline, queue_file, tip):
    store.set_setting("approval_mode", "all")
    queue_file.write([tip("t1"), {"id": "l1", "type": "listing", "status": "pending", "title": "Flat", "price": "AED 1",
                                  "location": "Ajman"}])
    run_cycle.post_item_now("t1", log=lambda m: None)
    assert {i["id"]: i["status"] for i in queue_file.read()}["t1"] == "posted"
    with pytest.raises(store.QueueError, match="No ad permit number"):
        run_cycle.post_item_now("l1", log=lambda m: None)


def test_a_posted_post_never_needs_approval_again(pipeline, queue_file, tip):
    import gates
    store.set_setting("approval_mode", "all")
    done = {**tip("t1"), "status": "posted"}
    assert gates.eligible(done)


# ---------------------------------------------------------------- missing settings never cost a post an attempt

SAVED = {"headline": "Headline", "body": "Body", "caption": "Caption", "caption_ar": "", "hashtags": ["ajman"]}


def unset(monkeypatch, *names):
    for name in names:
        monkeypatch.setattr(config, name, None)


def test_missing_facebook_settings_stop_a_live_run_before_it_touches_the_queue(pipeline, queue_file, tip, monkeypatch):
    queue_file.write([tip("a", copy_override=SAVED), tip("b", copy_override=SAVED)])
    before = queue_file.read()
    unset(monkeypatch, "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    for _ in range(5):                                        # five scheduled runs in a row
        with pytest.raises(RuntimeError, match=r"Missing required environment variable\(s\): FB_PAGE_ID, "
                                               r"FB_PAGE_ACCESS_TOKEN"):
            run_cycle.run(log=lambda m: None)
    assert queue_file.read() == before                        # nothing claimed, no attempt counted, no error stored
    assert pipeline.copy == [] and pipeline.fb_photo == []


def test_only_the_missing_facebook_setting_is_named(pipeline, queue_file, tip, monkeypatch):
    queue_file.write([tip("a", copy_override=SAVED)])
    unset(monkeypatch, "FB_PAGE_ACCESS_TOKEN")
    with pytest.raises(RuntimeError) as info:
        run_cycle.run(log=lambda m: None)
    assert "FB_PAGE_ACCESS_TOKEN." in str(info.value) and "FB_PAGE_ID" not in str(info.value)


def test_the_claude_key_is_only_needed_for_a_post_that_has_no_saved_text(pipeline, queue_file, tip, monkeypatch):
    unset(monkeypatch, "ANTHROPIC_API_KEY")
    queue_file.write([tip("needs-claude")])
    before = queue_file.read()
    with pytest.raises(RuntimeError, match=r"Missing required environment variable\(s\): ANTHROPIC_API_KEY\."):
        run_cycle.run(log=lambda m: None)
    assert queue_file.read() == before and pipeline.fb_photo == []
    queue_file.write([tip("saved", copy_override=SAVED)])
    assert run_cycle.run(log=lambda m: None) == 0
    assert queue_file.read()[0]["status"] == "posted" and pipeline.copy == []


def test_a_video_needs_the_claude_key_only_without_a_saved_caption(pipeline, queue_file, monkeypatch):
    unset(monkeypatch, "ANTHROPIC_API_KEY")
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "x.mp4"}])
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0].get("attempts") is None


def test_a_dashboard_post_now_also_stops_before_the_claim(pipeline, queue_file, tip, monkeypatch):
    queue_file.write([tip("a", copy_override=SAVED)])
    before = queue_file.read()
    unset(monkeypatch, "FB_PAGE_ID")
    with pytest.raises(RuntimeError, match="FB_PAGE_ID"):
        run_cycle.post_item_now("a", log=lambda m: None)
    assert queue_file.read() == before


def test_post_now_still_reports_a_missing_or_unpostable_item_before_anything_about_settings(pipeline, queue_file, tip,
                                                                                            monkeypatch):
    queue_file.write([{**tip("draft", copy_override=SAVED), "status": "draft"}])
    unset(monkeypatch, "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    with pytest.raises(store.QueueError, match="not found"):
        run_cycle.post_item_now("ghost", log=lambda m: None)
    with pytest.raises(store.QueueError, match="not 'pending'"):
        run_cycle.post_item_now("draft", log=lambda m: None)


def test_a_dry_run_needs_no_facebook_settings_because_it_posts_nothing(pipeline, queue_file, tip, monkeypatch):
    queue_file.write([tip("a", copy_override=SAVED)])
    unset(monkeypatch, "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    lines, log = logged()
    assert run_cycle.run(dry_run=True, log=log) == 0 and "Selected: a (tip)" in lines
    assert pipeline.fb_photo == [] and queue_file.read()[0]["status"] == "pending"


def test_an_empty_queue_is_reported_as_empty_not_as_a_missing_setting(pipeline, queue_file, monkeypatch):
    queue_file.write([])
    unset(monkeypatch, "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    lines, log = logged()
    assert run_cycle.run(log=log) == 0 and lines[-1].startswith("No pending content")


def test_the_every_few_minutes_job_stays_quiet_until_something_is_due_and_then_stops_before_the_claim(
        pipeline, queue_file, tip, monkeypatch):
    from datetime import datetime, timedelta, timezone
    unset(monkeypatch, "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN")
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec="minutes")
    queue_file.write([tip("waiting", copy_override=SAVED, scheduled_for=later)])
    lines, log = logged()
    assert run_cycle.run(log=log, scheduled_only=True) == 0 and lines == ["No scheduled post is due."]
    due = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="minutes")
    queue_file.write([tip("due", copy_override=SAVED, scheduled_for=due)])
    before = queue_file.read()
    with pytest.raises(RuntimeError, match="FB_PAGE_ID"):
        run_cycle.run(log=lambda m: None, scheduled_only=True)
    assert queue_file.read() == before


def test_the_failure_is_still_recorded_for_the_dashboard_and_the_command_line(pipeline, queue_file, tip, monkeypatch,
                                                                              capsys):
    queue_file.write([tip("a", copy_override=SAVED)])
    unset(monkeypatch, "FB_PAGE_ID")
    recorded = []
    monkeypatch.setattr(run_cycle, "_write_last_run", lambda status, message: recorded.append((status, message)))
    assert run_cycle.main([]) == 1
    assert recorded[0][0] == "error" and "FB_PAGE_ID" in recorded[0][1]
    assert "ERROR: Missing required environment variable(s): FB_PAGE_ID" in capsys.readouterr().err


def test_a_failure_after_the_claim_still_counts_as_an_attempt(pipeline, queue_file, tip):
    """The guard is only for missing settings: a real Facebook failure keeps its retry-then-park behaviour."""
    queue_file.write([tip("a", copy_override=SAVED)])
    pipeline.fail_fb = facebook_poster.GraphError("Token expired", code=190)
    with pytest.raises(facebook_poster.GraphError):
        run_cycle.run(log=lambda m: None)
    assert queue_file.read()[0]["attempts"] == 1 and queue_file.read()[0]["status"] == "pending"


def _gallery_listing(isolated_project, queue_file):
    photos_dir = isolated_project / "content" / "photos"
    photos_dir.mkdir(parents=True)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        Image.new("RGB", (64, 48), (30, 60, 90)).save(photos_dir / name)
    queue_file.write([{"id": "l1", "type": "listing", "status": "pending", "title": "T", "price": "AED 1", "location": "L",
                       "permit_number": "AJ-1234", "permit_expires": "2999-01-01",
                       "photos": ["content/photos/a.jpg", "content/photos/b.jpg", "content/photos/c.jpg"]}])
    return photos_dir


def _record_carousels(monkeypatch):
    seen = {"facebook": [], "instagram": []}

    def record(kind, result):
        def call(paths, cap):
            seen[kind].append([(p.name, p.parent, p.is_file()) for p in paths])      # looked at while it is being posted
            return result
        return call
    monkeypatch.setattr(facebook_poster, "post_carousel", record("facebook", "PAGE_C"))
    monkeypatch.setattr(facebook_poster, "post_instagram_carousel", record("instagram", "IG_C"))
    return seen


def test_carousel_photos_go_out_as_improved_copies_that_are_gone_afterwards(pipeline, queue_file, isolated_project, monkeypatch):
    photos_dir = _gallery_listing(isolated_project, queue_file)
    seen = _record_carousels(monkeypatch)
    run_cycle.run(log=lambda m: None)
    for kind in ("facebook", "instagram"):
        (poster, second, third), = seen[kind]
        assert [poster[0], second[0], third[0]] == ["l1.png", "b.jpg", "c.jpg"]        # same names, same order
        assert second[1] != photos_dir and third[1] != photos_dir and second[2] and third[2]   # copies, and they existed
        assert second[1] == third[1] and not second[1].exists()                          # cleaned up after posting
    assert sorted(p.name for p in photos_dir.iterdir()) == ["a.jpg", "b.jpg", "c.jpg"]     # the stored photos are untouched


def test_with_improving_switched_off_the_stored_photos_themselves_are_posted(pipeline, queue_file, isolated_project, monkeypatch):
    photos_dir = _gallery_listing(isolated_project, queue_file)
    store.set_setting("photo_enhance", "off")
    seen = _record_carousels(monkeypatch)
    run_cycle.run(log=lambda m: None)
    for kind in ("facebook", "instagram"):
        (_, second, third), = seen[kind]
        assert second[1] == third[1] == photos_dir
