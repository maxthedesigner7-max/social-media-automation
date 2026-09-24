import html as htmllib
import io
import re

import pytest
from PIL import Image

import config
import content_generator
import dashboard_app
import run_cycle
import store
import undo_last_post

HOST = "localhost"


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def token(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, path, data=None, *, csrf=True, follow=True, **kwargs):
    data = dict(data or {})
    if csrf:
        data["csrf_token"] = token(client)
    return client.post(path, data=data, follow_redirects=follow, **kwargs)


def toasts(response):
    """The flash notices at the top of the page (not the notices that belong to the selected post)."""
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def page_text(response):
    return htmllib.unescape(response.get_data(as_text=True))


# ---------------------------------------------------------------- security

def test_index_renders_with_a_csrf_token_in_every_post_form(client, queue_file, tip):
    queue_file.write([tip()])
    html = client.get("/").get_data(as_text=True)
    forms = re.findall(r"<form\b[^>]*method=\"post\"", html)
    assert forms and html.count('name="csrf_token"') == len(forms)


def test_posts_without_a_token_are_refused(client, queue_file, tip):
    queue_file.write([tip()])
    for path in ("/run/live", "/queue/tip-1/delete", "/run/undo", "/queue/tip-1/post-now"):
        assert post(client, path, csrf=False).status_code == 403
    assert client.post("/run/live", data={"csrf_token": "guess"}).status_code == 403
    assert queue_file.read()[0]["status"] == "pending"


def test_cross_site_posts_are_refused_even_with_a_valid_token(client, queue_file, tip):
    queue_file.write([tip()])
    good = token(client)
    for origin in ("https://evil.example", "null"):
        r = client.post("/queue/tip-1/delete", data={"csrf_token": good}, headers={"Origin": origin})
        assert r.status_code == 403
    r = client.post("/queue/tip-1/delete", data={"csrf_token": good}, headers={"Referer": "https://evil.example/x"})
    assert r.status_code == 403
    assert len(queue_file.read()) == 1
    ok = client.post("/queue/tip-1/delete", data={"csrf_token": good}, headers={"Origin": "http://localhost"})
    assert ok.status_code == 302 and queue_file.read() == []


def test_a_token_with_non_ascii_characters_is_a_clean_403_not_a_crash(client):
    token(client)
    assert client.post("/run/live", data={"csrf_token": "ключ"}).status_code == 403


def test_unknown_host_headers_are_rejected_to_stop_dns_rebinding(client):
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"Host": "127.0.0.1:5055"}).status_code == 200
    assert client.get("/", headers={"Host": "[::1]:5055"}).status_code == 200


def test_extra_hosts_can_be_allowed_explicitly(client, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_ALLOWED_HOSTS", ["dash.example.com"])
    assert client.get("/", headers={"Host": "dash.example.com"}).status_code == 200


def test_login_when_configured(client, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", "admin")
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "s3cret")
    import base64
    def auth(user, pw):
        return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
    assert client.get("/").status_code == 401
    assert client.get("/", headers=auth("admin", "wrong")).status_code == 401
    assert client.get("/", headers=auth("admin", "s3cret")).status_code == 200
    assert client.get("/", headers=auth("adminé", "pässword")).status_code == 401   # non-ASCII must not 500


def test_repeated_failed_logins_are_throttled(client, monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_USERNAME", "admin")
    monkeypatch.setattr(config, "DASHBOARD_PASSWORD", "s3cret")
    import base64
    bad = {"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()}
    codes = [client.get("/", headers=bad).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5 and codes[5:] == [429, 429]
    good = {"Authorization": "Basic " + base64.b64encode(b"admin:s3cret").decode()}
    assert client.get("/", headers=good).status_code == 429                          # locked out even with the right password


def test_security_headers_and_no_store(client):
    r = client.get("/")
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["Cache-Control"] == "no-store"


def test_file_routes_cannot_escape_their_folders(client, isolated_project):
    (isolated_project / "secret.txt").write_text("top secret")
    config.OUTPUT_DIR.mkdir(parents=True)
    for url in ("/posters/../../secret.txt", "/posters/%2e%2e/%2e%2e/secret.txt", "/photos/../../secret.txt"):
        assert client.get(url).status_code == 404


def test_session_cookie_is_locked_down(client):
    cookie = client.get("/").headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and cookie.startswith("swiss_dashboard_session=")


def test_malformed_item_ids_are_404(client, queue_file):
    queue_file.write([])
    for path in ("/queue/..%2Fetc/edit", "/queue/a'b/delete", "/queue/%3Cscript%3E/design"):
        assert post(client, path).status_code == 404


def test_generated_secret_key_is_random_and_persisted(monkeypatch, isolated_project):
    monkeypatch.setattr(config, "DASHBOARD_SECRET_KEY", None)
    first = dashboard_app.core._load_secret_key()
    assert len(first) == 64 and dashboard_app.core._load_secret_key() == first
    assert oct(config.DASHBOARD_SECRET_KEY_PATH.stat().st_mode)[-3:] == "600"


def test_corrupt_queue_shows_a_clear_message_and_does_not_overwrite_it(client, queue_file):
    config.CONTENT_QUEUE_PATH.parent.mkdir(parents=True)
    config.CONTENT_QUEUE_PATH.write_text("{oops")
    r = client.get("/")
    assert r.status_code == 500 and "not valid JSON" in r.get_data(as_text=True)
    assert config.CONTENT_QUEUE_PATH.read_text() == "{oops"


# ---------------------------------------------------------------- adding

def test_add_tip(client, queue_file):
    queue_file.write([])
    r = post(client, "/queue/add", {"type": "tip", "topic": "  How to read a tenancy contract  "})
    assert 'Added "How to read a tenancy contract" as pending' in toasts(r)[0]
    item = queue_file.read()[0]
    assert item["status"] == "pending" and item["topic"] == "How to read a tenancy contract"


@pytest.mark.parametrize("form,message", [
    ({"type": "tip", "topic": "   "}, "Topic is required"),
    ({"type": "listing", "title": "T", "price": "AED 1"}, "Location is required"),
    ({"type": "promotion", "title": ""}, "Title is required"),
    ({"type": "bogus", "topic": "x"}, "Choose what kind of post"),
    ({"type": "", "topic": "x"}, "Choose what kind of post"),
    ({"type": "tip", "topic": "x" * 400}, "too long"),
    ({"type": "listing", "title": "T", "price": "P", "location": "L", "bedrooms": "two"}, "whole number"),
    ({"type": "listing", "title": "T", "price": "P", "location": "L", "highlights": ",".join(["h"] * 20)}, "at most 12"),
    ({"type": "video", "title": "Tour"}, "Choose a video file"),
])
def test_invalid_additions_are_rejected_and_nothing_is_saved(client, queue_file, form, message):
    queue_file.write([])
    r = post(client, "/queue/add", form)
    # The form comes straight back (400) with the dialog open, the errors listed and the typed values kept.
    assert r.status_code == 400 and message in page_text(r) and "data-open-on-load" in r.get_data(as_text=True)
    assert queue_file.read() == []


def test_add_promotion_picks_the_real_title_when_other_types_send_empty_ones(client, queue_file):
    # The form carries one 'title' input per content type; the empty listing one comes first.
    queue_file.write([])
    r = client.post("/queue/add", data={
        "csrf_token": token(client), "type": "promotion",
        "title": ["", "Zero commission this month", ""], "details": "Real offer", "price": "", "location": ""},
        follow_redirects=True)
    assert 'Added "Zero commission this month" as draft' in toasts(r)[0]
    item = queue_file.read()[0]
    assert item["title"] == "Zero commission this month" and item["status"] == "draft" and "price" not in item


def test_add_listing_with_photos(client, queue_file, png_bytes, isolated_project):
    queue_file.write([])
    r = client.post("/queue/add", data={
        "csrf_token": token(client), "type": "listing", "title": "2BHK", "price": "AED 45,000/year", "location": "Ajman",
        "bedrooms": "2", "bathrooms": "1", "highlights": "Parking, Sea view",
        "photos": [(io.BytesIO(png_bytes), "front door.PNG"), (io.BytesIO(png_bytes), "kitchen.png")]},
        content_type="multipart/form-data", follow_redirects=True)
    assert 'Added "2BHK" as draft' in toasts(r)[0]
    item = queue_file.read()[0]
    assert item["bedrooms"] == 2 and item["highlights"] == ["Parking", "Sea view"] and len(item["photos"]) == 2
    for rel in item["photos"]:
        assert rel.startswith("content/photos/") and rel.endswith(".jpg") and (isolated_project / rel).is_file()
        with Image.open(isolated_project / rel) as stored:
            assert stored.format == "JPEG"                     # every photo is stored as a clean JPEG, whatever came in


def test_fake_and_unsupported_images_are_rejected(client, queue_file, png_bytes):
    queue_file.write([])
    base = {"type": "listing", "title": "T", "price": "P", "location": "L"}
    for name, content in [("virus.jpg", b"MZ\x90\x00 not an image"), ("anim.gif", None)]:
        if content is None:
            import io as _io
            from PIL import Image
            buf = _io.BytesIO()
            Image.new("P", (4, 4)).save(buf, "GIF")
            content = buf.getvalue()
        r = client.post("/queue/add", data={"csrf_token": token(client), **base, "photos": (io.BytesIO(content), name)},
                        content_type="multipart/form-data", follow_redirects=True)
        assert re.search(r"isn't a readable image|only JPEG, PNG or WebP", page_text(r))
    assert queue_file.read() == []
    assert not config.PHOTOS_DIR.exists() or not list(config.PHOTOS_DIR.glob("*"))


def test_video_upload_is_sniffed_not_trusted_by_extension(client, queue_file, isolated_project):
    queue_file.write([])
    def add(content, name):
        return client.post("/queue/add", data={"csrf_token": token(client), "type": "video", "title": "Tour",
                                               "video": (io.BytesIO(content), name)},
                           content_type="multipart/form-data", follow_redirects=True)
    assert "isn't an MP4/MOV" in page_text(add(b"just text, not a video", "tour.mp4"))
    assert "isn't an MP4/MOV" in page_text(add(b"\x00\x00\x00\x18ftypmp42" + b"0" * 30, "tour.exe"))
    assert 'Added "Tour" as pending' in toasts(add(b"\x00\x00\x00\x18ftypmp42" + b"0" * 30, "Tour.MP4"))[0]
    assert queue_file.read()[0]["video_path"].endswith(".mp4")


def test_oversized_uploads_get_a_friendly_error(client, queue_file, monkeypatch):
    queue_file.write([])
    monkeypatch.setitem(dashboard_app.app.config, "MAX_CONTENT_LENGTH", 2000)
    r = client.post("/queue/add", data={"csrf_token": token(client), "type": "video", "title": "T",
                                        "video": (io.BytesIO(b"\x00\x00\x00\x18ftypmp42" + b"0" * 5000), "big.mp4")},
                    content_type="multipart/form-data", follow_redirects=True)
    assert "too large" in " ".join(toasts(r)) and queue_file.read() == []


# ---------------------------------------------------------------- editing

def test_edit_updates_fields_and_can_clear_optional_ones(client, queue_file):
    queue_file.write([{"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L",
                       "bedrooms": 2, "bathrooms": 1, "highlights": ["a"], "note": "keep"}])
    post(client, "/queue/l1/edit", {"title": "New title", "bedrooms": "", "bathrooms": "3", "highlights": "", "status": "draft"})
    item = queue_file.read()[0]
    assert item["title"] == "New title" and "bedrooms" not in item and item["bathrooms"] == 3
    assert "highlights" not in item and item["note"] == "keep"


def test_edit_cannot_blank_a_required_field(client, queue_file):
    queue_file.write([{"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L"}])
    r = post(client, "/queue/l1/edit", {"title": "", "price": "P2"})
    assert "Title can't be empty" in " ".join(toasts(r))
    assert queue_file.read()[0]["title"] == "T" and queue_file.read()[0]["price"] == "P"     # all-or-nothing


def test_only_user_statuses_can_be_set_by_hand(client, queue_file, tip):
    queue_file.write([tip()])
    for bad in ("posting", "failed", "hacked", "PENDING "):
        r = post(client, "/queue/tip-1/edit", {"topic": "x", "status": bad})
        assert "isn't a status you can set" in " ".join(toasts(r)) or bad == "PENDING "
    assert queue_file.read()[0]["status"] == "pending"


def test_saving_a_failed_item_unchanged_keeps_it_failed_and_retrying_resets_it(client, queue_file, tip):
    queue_file.write([tip(status="failed", attempts=3, last_error="boom")])
    post(client, "/queue/tip-1/edit", {"topic": "Topic", "status": "failed"})
    assert queue_file.read()[0]["status"] == "failed" and queue_file.read()[0]["attempts"] == 3
    post(client, "/queue/tip-1/edit", {"topic": "Topic", "status": "pending"})
    item = queue_file.read()[0]
    assert item["status"] == "pending" and not {"attempts", "last_error"} & set(item)


def test_edit_unknown_item(client, queue_file):
    queue_file.write([])
    assert "not found" in " ".join(toasts(post(client, "/queue/nope/edit", {"topic": "x"})))


def test_edit_replaces_photos_and_drops_the_legacy_single_photo(client, queue_file, png_bytes):
    queue_file.write([{"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L",
                       "photo": "content/photos/old.jpg"}])
    client.post("/queue/l1/edit", data={"csrf_token": token(client), "photos": (io.BytesIO(png_bytes), "new.png")},
                content_type="multipart/form-data")
    item = queue_file.read()[0]
    assert "photo" not in item and len(item["photos"]) == 1


def test_delete(client, queue_file, tip):
    queue_file.write([tip("a"), tip("b")])
    r = post(client, "/queue/a/delete")
    assert "Deleted a" in toasts(r)[0] and [i["id"] for i in queue_file.read()] == ["b"]


# ---------------------------------------------------------------- queue page

def test_queue_page_explains_failures_and_stuck_items_in_the_inspector(client, queue_file, tip):
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    queue_file.write([tip("bad", status="failed", attempts=3, last_error="Facebook API error (190): token expired"),
                      tip("stuck", status="posting", claimed_at=old), tip("ok"),
                      tip("done", status="posted", fb_post_id="PAGE_1", ig_error="IG said no")])
    assert "token expired" in page_text(client.get("/queue?item=bad"))
    assert "Stuck since" in page_text(client.get("/queue?item=stuck"))
    assert "Instagram was skipped: IG said no" in page_text(client.get("/queue?item=done"))
    html = client.get("/queue").get_data(as_text=True)
    order = [html.index(f'data-item-id="{i}"') for i in ("stuck", "bad", "ok", "done")]
    assert order == sorted(order)                                        # problems first, then pending, then posted


def test_home_counts_things_that_need_attention(client, queue_file, tip):
    queue_file.write([tip("bad", status="failed"), tip("ok")])
    assert "post failed to post" in client.get("/").get_data(as_text=True)
    queue_file.write([tip("ok")])
    assert "post failed to post" not in client.get("/").get_data(as_text=True)


def test_history_links_to_facebook_and_flags_removed_posts(client, queue_file):
    store.append_log({"id": "a", "type": "tip", "fb_post_id": "PAGE_1", "caption": "c"})
    store.append_log({"id": "b", "type": "tip", "fb_post_id": "PAGE_2", "caption": "c", "deleted_at": "2026-01-01"})
    html = client.get("/history").get_data(as_text=True)
    assert 'href="https://www.facebook.com/PAGE_1"' in html and "Removed" in html
    assert "facebook.com/PAGE_2" not in html                              # no link to a post that was taken down


def test_item_ids_cannot_break_out_of_the_confirm_prompt(client, queue_file, tip):
    queue_file.write([tip("tip-1")])
    html = client.get("/queue?item=tip-1").get_data(as_text=True)
    assert "onclick" not in html and 'data-confirm="Delete &#34;Topic for tip-1&#34;?' in html


# ---------------------------------------------------------------- design

def test_design_saves_copy_and_renders_a_poster(client, queue_file, tip):
    queue_file.write([tip(copy_override={"headline": "Old", "body": "", "caption": "c", "caption_ar": "", "hashtags": []})])
    r = post(client, "/queue/tip-1/design", {"template": "bold", "theme": "emerald", "font": "georgia", "headline": "New headline",
                                              "body": "Body", "caption": "Caption", "caption_ar": "", "hashtags": "#a, b", "action": "update"})
    item = queue_file.read()[0]
    assert (item["template"], item["theme"], item["font"]) == ("bold", "emerald", "georgia")
    assert item["copy_override"]["headline"] == "New headline" and item["copy_override"]["hashtags"] == ["a", "b"]
    assert len(list(config.OUTPUT_DIR.glob("*_tip-1.png"))) == 1 and "/posters/" in r.get_data(as_text=True)


def test_design_rejects_unknown_choices_and_blank_headlines(client, queue_file, tip):
    queue_file.write([tip()])
    r = post(client, "/queue/tip-1/design", {"template": "wat", "theme": "wat", "font": "wat", "headline": "", "action": "update"})
    item = queue_file.read()[0]
    assert (item["template"], item["theme"], item["font"]) == ("glass", "orange", "arial")
    assert "Add a headline" in " ".join(toasts(r)) and not list(config.OUTPUT_DIR.glob("*.png"))


def test_design_does_not_clobber_edits_made_while_it_was_rendering(client, queue_file, tip, monkeypatch):
    queue_file.write([tip(copy_override={"headline": "H", "caption": "c"})])
    real_generate = dashboard_app.queue_pages.poster_generator.generate_poster
    def slow_render(item, copy):
        store.update_item("tip-1", {"topic": "Edited elsewhere in the meantime"})
        return real_generate(item, copy)
    monkeypatch.setattr(dashboard_app.queue_pages.poster_generator, "generate_poster", slow_render)
    post(client, "/queue/tip-1/design", {"headline": "H2", "caption": "c", "action": "update"})
    assert queue_file.read()[0]["topic"] == "Edited elsewhere in the meantime"


def test_first_visit_seeds_ai_copy_but_not_when_triggered_cross_site(client, queue_file, tip, monkeypatch):
    calls = []
    monkeypatch.setattr(content_generator, "generate_copy",
                        lambda item: calls.append(1) or {"headline": "AI", "body": "b", "caption": "c", "caption_ar": "", "hashtags": []})
    queue_file.write([tip()])
    client.get("/queue/tip-1/design", headers={"Sec-Fetch-Site": "cross-site"})
    assert not calls
    client.get("/queue/tip-1/design")
    assert calls and queue_file.read()[0]["copy_override"]["headline"] == "AI"


# ---------------------------------------------------------------- runs

def test_post_now_reports_success_and_failure(client, queue_file, tip, monkeypatch):
    monkeypatch.setattr(run_cycle, "post_item_now",
                        lambda item_id, dry_run=False, log=print: {"fb_post_id": "PAGE_5", "ig_post_id": None, "ig_error": "no ig"})
    assert "PAGE_5" in toasts(post(client, "/queue/tip-1/post-now"))[0]
    def boom(*a, **k):
        raise store.QueueError("tip-1 is 'draft', not 'pending'")
    monkeypatch.setattr(run_cycle, "post_item_now", boom)
    assert "not 'pending'" in toasts(post(client, "/queue/tip-1/post-now"))[0]


def test_live_run_shows_the_run_log_and_dry_run_is_recorded_separately(client, queue_file, monkeypatch):
    monkeypatch.setattr(run_cycle, "run", lambda dry_run=False, log=print, scheduled_only=False: (log("Selected: tip-1 (tip)"), log("Posted to Facebook: P1"), 0)[2])
    assert "Posted to Facebook: P1" in toasts(post(client, "/run/live"))[0]
    assert config.LAST_RUN_PATH.exists()
    config.LAST_RUN_PATH.unlink()
    assert "Selected: tip-1" in toasts(post(client, "/run/dry-run"))[0] and not config.LAST_RUN_PATH.exists()


def test_failed_run_flashes_the_error_and_records_it(client, queue_file, monkeypatch):
    def boom(dry_run=False, log=print, scheduled_only=False):
        raise RuntimeError("Facebook API error (190): expired")
    monkeypatch.setattr(run_cycle, "run", boom)
    assert "expired" in toasts(post(client, "/run/live"))[0]
    assert "error" in config.LAST_RUN_PATH.read_text()


def test_last_run_chip_survives_a_garbled_status_file(client, queue_file):
    config.LAST_RUN_PATH.parent.mkdir(parents=True)
    config.LAST_RUN_PATH.write_text("not json")
    assert client.get("/").status_code == 200


def test_undo_takes_the_post_down_once_and_parks_the_item(client, queue_file, tip, monkeypatch):
    queue_file.write([tip()])
    item = store.claim()
    store.record_posted(item, {"caption": "c"}, None, "PAGE_1")
    store.record_instagram("tip-1", "PAGE_1", ig_post_id="IG_1")
    deleted = []
    monkeypatch.setattr(undo_last_post.facebook_poster, "delete_post", lambda pid: deleted.append(("fb", pid)))
    monkeypatch.setattr(undo_last_post.facebook_poster, "delete_instagram_post", lambda pid: deleted.append(("ig", pid)))
    assert "Also deleted from Instagram" in toasts(post(client, "/run/undo"))[0]
    assert deleted == [("fb", "PAGE_1"), ("ig", "IG_1")]
    assert queue_file.read()[0]["status"] == "draft"
    assert "Nothing to undo" in toasts(post(client, "/run/undo"))[0]          # second click doesn't re-delete
    assert len(deleted) == 2


def test_undo_survives_an_instagram_delete_failure(client, queue_file, tip, monkeypatch):
    queue_file.write([tip()])
    store.record_posted(store.claim(), {"caption": "c"}, None, "PAGE_1")
    store.record_instagram("tip-1", "PAGE_1", ig_post_id="IG_1")
    monkeypatch.setattr(undo_last_post.facebook_poster, "delete_post", lambda pid: None)
    def ig_fail(pid):
        raise RuntimeError("no permission")
    monkeypatch.setattr(undo_last_post.facebook_poster, "delete_instagram_post", ig_fail)
    assert "Instagram delete failed" in toasts(post(client, "/run/undo"))[0]
    assert queue_file.read()[0]["status"] == "draft"


def test_refresh_metrics_button(client, queue_file, monkeypatch):
    import facebook_poster
    store.append_log({"id": "a", "type": "tip", "fb_post_id": "P1"})
    monkeypatch.setattr(facebook_poster, "get_post_metrics", lambda pid: {"likes": 5, "comments": 2, "shares": 1})
    assert "Refreshed 1 post" in toasts(post(client, "/run/refresh-metrics"))[0]
    assert store.read_log()[0]["likes"] == "5"


def test_sync_button_requires_configuration_then_reports_counts(client, queue_file, monkeypatch):
    queue_file.write([])
    assert "isn't configured" in toasts(post(client, "/run/sync-listings"))[0]
    import sync_listings
    monkeypatch.setattr(config, "PMS_API_URL", "http://pms")
    monkeypatch.setattr(config, "PMS_API_KEY", "k")
    monkeypatch.setattr(sync_listings, "fetch_units", lambda: [
        {"id": "u1", "title": "T", "price": "AED 1", "location": "L", "bedrooms": 1}, {"id": "bad"}])
    message = toasts(post(client, "/run/sync-listings"))[0]
    assert "1 added" in message and "1 skipped" in message and queue_file.read()[0]["id"] == "listing-pms-u1"


def test_instagram_test_button(client, monkeypatch):
    import facebook_poster
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", lambda: "IG42")
    assert "IG42" in toasts(post(client, "/run/test-instagram"))[0]
    def nope():
        raise RuntimeError("No Instagram professional account is linked")
    monkeypatch.setattr(facebook_poster, "get_instagram_account_id", nope)
    assert "isn't posting yet" in toasts(post(client, "/run/test-instagram"))[0]


def test_design_page_reseeds_a_half_filled_override(client, queue_file, tip, monkeypatch):
    monkeypatch.setattr(content_generator, "generate_copy",
                        lambda item: {"headline": "AI", "body": "b", "caption": "real caption", "caption_ar": "", "hashtags": []})
    queue_file.write([tip(copy_override={"headline": "hi", "body": "", "caption": "", "caption_ar": "", "hashtags": []})])
    client.get("/queue/tip-1/design")
    assert queue_file.read()[0]["copy_override"]["caption"] == "real caption"
