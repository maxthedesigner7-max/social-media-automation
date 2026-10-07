import html as htmllib
import re
from pathlib import Path

import pytest
from PIL import Image

import config
import dashboard_app
import poster_generator
import store


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def token(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, path, data=None, **kwargs):
    return client.post(path, data={**(data or {}), "csrf_token": token(client)}, follow_redirects=True, **kwargs)


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def ids_on_page(response):
    return re.findall(r'data-item-id="([^"]+)"', response.get_data(as_text=True))


def items(n, **extra):
    return [{"id": f"tip-{i:02d}", "type": "tip", "status": "pending", "topic": f"Topic number {i:02d}", **extra}
            for i in range(1, n + 1)]


# ---------------------------------------------------------------- filters, sorting, paging

@pytest.fixture
def mixed(queue_file):
    queue_file.write([
        {"id": "t1", "type": "tip", "status": "pending", "topic": "Zebra crossing rules"},
        {"id": "a1", "type": "awareness", "status": "pending", "topic": "Ajman commute times"},
        {"id": "l1", "type": "listing", "status": "draft", "title": "Sea view flat", "price": "AED 1", "location": "Corniche"},
        {"id": "p1", "type": "promotion", "status": "posted", "title": "Zero commission"},
        {"id": "f1", "type": "tip", "status": "failed", "topic": "Broken one", "attempts": 3, "last_error": "boom"},
    ])
    return queue_file


def test_default_view_puts_problems_first_and_keeps_queue_order_within_a_status(client, mixed):
    assert ids_on_page(client.get("/queue")) == ["f1", "t1", "a1", "l1", "p1"]


@pytest.mark.parametrize("query,expected", [
    ("status=pending", ["t1", "a1"]),
    ("status=draft", ["l1"]),
    ("status=failed", ["f1"]),
    ("type=tip", ["f1", "t1"]),
    ("type=listing&status=all", ["l1"]),
    ("q=ajman", ["a1"]),
    ("q=CORNICHE", ["l1"]),                    # search covers location, case-insensitive
    ("q=zero", ["p1"]),
])
def test_filters_and_search(client, mixed, query, expected):
    assert ids_on_page(client.get(f"/queue?{query}")) == expected


def test_sorting_by_title_and_by_type(client, mixed):
    # Ajman commute times, Broken one, Sea view flat, Zebra crossing rules, Zero commission
    assert ids_on_page(client.get("/queue?sort=title")) == ["a1", "f1", "l1", "t1", "p1"]
    by_type = ids_on_page(client.get("/queue?sort=type"))
    assert by_type == ["a1", "l1", "p1", "f1", "t1"]        # awareness, listing, promotion, then tips (failed first)


def test_nonsense_filter_values_fall_back_instead_of_breaking(client, mixed):
    r = client.get("/queue?status=hacked&type=<script>&sort=;drop&page=abc&item=../etc")
    assert r.status_code == 200 and len(ids_on_page(r)) == 5


def test_search_text_is_escaped_in_the_page(client, mixed):
    body = client.get('/queue?q="><script>alert(1)</script>').get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body


def test_filtered_view_with_no_matches_says_so_and_offers_a_way_out(client, mixed):
    text = htmllib.unescape(client.get("/queue?q=nothing-like-this").get_data(as_text=True))
    assert "No posts match" in text and "Clear filters" in text


def test_empty_queue_invites_the_first_post(client, queue_file):
    queue_file.write([])
    text = client.get("/queue").get_data(as_text=True)
    assert "Start your first post" in text


def test_pagination(client, queue_file):
    queue_file.write(items(30))
    first, second = client.get("/queue"), client.get("/queue?page=2")
    assert len(ids_on_page(first)) == dashboard_app.common.PAGE_SIZE and len(ids_on_page(second)) == 30 - dashboard_app.common.PAGE_SIZE
    assert set(ids_on_page(first)).isdisjoint(ids_on_page(second))
    assert "Page 1 of 2" in first.get_data(as_text=True)
    assert len(ids_on_page(client.get("/queue?page=99"))) == 30 - dashboard_app.common.PAGE_SIZE      # clamped to the last page


def test_filter_links_keep_the_other_filters(client, mixed):
    body = client.get("/queue?type=tip&q=zebra").get_data(as_text=True)
    assert 'href="/queue?type=tip&amp;q=zebra&amp;status=pending"' in body


def test_next_up_is_selected_by_default_and_explicit_choice_wins(client, mixed):
    default = client.get("/queue").get_data(as_text=True)
    assert 'id="inspector-heading" dir="auto">Zebra crossing rules' in default and "Next up" in default
    chosen = client.get("/queue?item=l1").get_data(as_text=True)
    assert 'id="inspector-heading" dir="auto">Sea view flat' in chosen
    assert chosen.count("is-selected") == 1 and '<article class="card is-selected" data-item-id="l1"' in chosen


# ---------------------------------------------------------------- bulk actions

def test_bulk_set_pending_skips_what_should_not_be_re_queued(client, queue_file):
    queue_file.write([
        {"id": "d1", "type": "tip", "status": "draft", "topic": "ok"},
        {"id": "d2", "type": "listing", "status": "draft", "title": "T"},                # missing price + location
        {"id": "s1", "type": "tip", "status": "posted", "topic": "old"},
        {"id": "g1", "type": "tip", "status": "posting", "topic": "in flight"},
        {"id": "x1", "type": "tip", "status": "failed", "topic": "retry me", "attempts": 3, "last_error": "e"},
    ])
    r = post(client, "/queue/bulk", {"action": "pending", "ids": ["d1", "d2", "s1", "g1", "x1"]})
    by = {i["id"]: i for i in queue_file.read()}
    assert by["d1"]["status"] == "pending" and by["x1"]["status"] == "pending" and "attempts" not in by["x1"]
    assert by["d2"]["status"] == "draft" and by["s1"]["status"] == "posted" and by["g1"]["status"] == "posting"
    text = notices(r)[0]
    assert "Set to pending: 2 post(s)" in text and "missing price, location" in text and "already posted" in text and "right now" in text


def test_bulk_draft_and_delete(client, queue_file):
    queue_file.write(items(3) + [{"id": "g1", "type": "tip", "status": "posting", "topic": "in flight"}])
    post(client, "/queue/bulk", {"action": "draft", "ids": ["tip-01"]})
    assert store.find_item(queue_file.read(), "tip-01")["status"] == "draft"
    r = post(client, "/queue/bulk", {"action": "delete", "ids": ["tip-02", "g1"]})
    assert {i["id"] for i in queue_file.read()} == {"tip-01", "tip-03", "g1"}      # the post being sent right now stays
    assert "Deleted 1 post(s)" in notices(r)[0] and "g1" in notices(r)[0]


def test_bulk_needs_a_selection_and_a_valid_action(client, queue_file):
    queue_file.write(items(2))
    assert "Select at least one post" in notices(post(client, "/queue/bulk", {"action": "delete"}))[0]
    assert "Choose an action" in notices(post(client, "/queue/bulk", {"action": "explode", "ids": ["tip-01"]}))[0]
    assert len(queue_file.read()) == 2


def test_bulk_ignores_malformed_ids_and_returns_to_the_same_filtered_view(client, queue_file):
    queue_file.write(items(2))
    r = client.post("/queue/bulk", data={"csrf_token": token(client), "action": "delete", "ids": ["../x", "tip-01"],
                                         "back": "status=pending&q=topic"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/queue?status=pending&q=topic")
    r = client.post("/queue/bulk", data={"csrf_token": token(client), "action": "delete", "ids": ["tip-02"],
                                         "back": "https://evil.example/"})
    assert r.headers["Location"].endswith("/queue")                 # an unsafe "back" value is ignored


# ---------------------------------------------------------------- duplicate / move to front

def test_duplicate_makes_a_clean_draft_beside_the_original(client, queue_file):
    queue_file.write([
        {"id": "first", "type": "tip", "status": "pending", "topic": "A"},
        {"id": "listing-pms-u1", "type": "listing", "status": "posted", "title": "T", "price": "P", "location": "L",
         "source": "pms", "pms_unit_id": "u1", "pms_facts": {"a": 1}, "fb_post_id": "PAGE_1", "posted_at": "x",
         "template": "magazine", "copy_override": {"headline": "H", "caption": "C"}, "photos": ["content/photos/a.jpg"]},
        {"id": "last", "type": "tip", "status": "pending", "topic": "Z"},
    ])
    r = post(client, "/queue/listing-pms-u1/duplicate")
    queue = queue_file.read()
    assert [i["id"] for i in queue][0] == "first" and queue[-1]["id"] == "last" and len(queue) == 4
    clone = queue[2]
    assert clone["id"].startswith("listing-") and clone["id"] != "listing-pms-u1" and clone["status"] == "draft"
    assert not {"fb_post_id", "posted_at", "source", "pms_unit_id", "pms_facts"} & set(clone)
    assert clone["template"] == "magazine" and clone["copy_override"]["caption"] == "C" and clone["photos"] == ["content/photos/a.jpg"]
    assert "Made a draft copy" in notices(r)[0] and clone["note"].startswith("Copy of listing-pms-u1")


def test_duplicate_of_a_missing_post(client, queue_file):
    queue_file.write([])
    assert "not found" in notices(post(client, "/queue/nope/duplicate"))[0]
    assert client.post("/queue/..%2Fx/duplicate", data={"csrf_token": token(client)}).status_code == 404


def test_move_to_front_makes_it_next_and_clears_a_failure_history(client, queue_file):
    queue_file.write([
        {"id": "a", "type": "tip", "status": "posted", "topic": "done"},
        {"id": "b", "type": "tip", "status": "pending", "topic": "B"},
        {"id": "c", "type": "tip", "status": "pending", "topic": "C", "attempts": 2, "last_error": "e"},
    ])
    r = post(client, "/queue/c/move-to-front")
    queue = queue_file.read()
    assert [i["id"] for i in queue] == ["a", "c", "b"] and "attempts" not in queue[1]
    assert store.peek_next()["id"] == "c" and "next post to go out" in notices(r)[0]


def test_move_to_front_only_for_pending_posts(client, queue_file):
    queue_file.write([{"id": "d", "type": "tip", "status": "draft", "topic": "D"}])
    assert "only pending posts" in notices(post(client, "/queue/d/move-to-front"))[0]


def test_actions_return_to_the_page_they_were_used_on(client, queue_file):
    queue_file.write(items(2))
    r = client.post("/queue/tip-02/move-to-front", data={"csrf_token": token(client), "next": "home"})
    assert r.headers["Location"].endswith("/")
    r = client.post("/queue/tip-02/move-to-front", data={"csrf_token": token(client), "next": "//evil.example"})
    assert "evil" not in r.headers["Location"] and "/queue" in r.headers["Location"]
    r = client.post("/run/refresh-metrics", data={"csrf_token": token(client), "next": "history"})
    assert r.headers["Location"].endswith("/history")


# ---------------------------------------------------------------- posters, thumbnails, exports

def make_poster(item_id="tip-01"):
    return poster_generator.generate_poster({"id": item_id, "type": "tip"}, {"headline": "A headline", "body": "Body"})


def test_rendering_a_poster_also_makes_a_small_thumbnail(isolated_project):
    poster = make_poster()
    thumb = poster_generator.thumb_path(poster)
    with Image.open(thumb) as small:
        assert small.format == "JPEG" and max(small.size) == poster_generator.THUMB_SIZE
    assert thumb.stat().st_size < poster.stat().st_size / 3


def test_thumbnail_route_builds_missing_thumbnails_and_refuses_everything_else(client, isolated_project):
    poster = make_poster()
    poster_generator.thumb_path(poster).unlink()                          # as if it was rendered before thumbnails existed
    r = client.get(f"/thumbs/{poster.name}")
    assert r.status_code == 200 and r.mimetype == "image/jpeg" and r.data[:2] == b"\xff\xd8"
    for bad in ("../../.env", "nothing.png", "thumbs/x.png", "notes.txt", "%2e%2e/%2e%2e/secret.png"):
        assert client.get(f"/thumbs/{bad}").status_code == 404


def test_pruning_old_renders_removes_their_thumbnails_too(isolated_project):
    config.OUTPUT_DIR.mkdir(parents=True)
    for i in range(config.POSTERS_KEPT_PER_ITEM + 2):
        old = config.OUTPUT_DIR / f"20260101-1200{i:02d}_tip-01.png"
        Image.new("RGB", (20, 20)).save(old)
        poster_generator.ensure_thumb(old)
    make_poster()
    assert len(poster_generator.renders_for("tip-01")) == config.POSTERS_KEPT_PER_ITEM
    assert len(list((config.OUTPUT_DIR / "thumbs").glob("*.jpg"))) == config.POSTERS_KEPT_PER_ITEM


def test_latest_renders_picks_the_newest_per_item(isolated_project):
    config.OUTPUT_DIR.mkdir(parents=True)
    older = config.OUTPUT_DIR / "20260101-000001_a.png"
    newer = config.OUTPUT_DIR / "20260101-000002_a.png"
    for p in (older, newer):
        Image.new("RGB", (4, 4)).save(p)
    import os
    os.utime(older, (1, 1))
    assert poster_generator.latest_renders() == {"a": newer}


def test_cards_use_thumbnails_and_the_inspector_offers_the_full_poster(client, queue_file):
    queue_file.write(items(1))
    poster = make_poster()
    body = client.get("/queue").get_data(as_text=True)
    assert f"/thumbs/{poster.name}" in body and f"/posters/{poster.name}" in body and "Download poster" in body


def test_csv_export_defuses_spreadsheet_formulas(client, queue_file):
    store.append_log({"id": "a", "type": "tip", "fb_post_id": "P1", "caption": '=HYPERLINK("http://evil","x")'})
    store.append_log({"id": "b", "type": "tip", "fb_post_id": "P2", "caption": "+1 555"})
    store.append_log({"id": "c", "type": "tip", "fb_post_id": "P3", "caption": "A normal caption"})
    r = client.get("/history.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv" and "attachment" in r.headers["Content-Disposition"]
    text = r.get_data(as_text=True)
    assert text.splitlines()[0].startswith("timestamp_utc,id,type") and "'=HYPERLINK" in text and "'+1 555" in text
    assert "A normal caption" in text and ",=HYPERLINK" not in text


def test_history_shows_totals_and_paginates(client, queue_file):
    for i in range(30):
        store.append_log({"id": f"p{i}", "type": "tip", "fb_post_id": f"P{i}", "caption": "c", "likes": "2", "comments": "1",
                          "shares": "", "timestamp_utc": f"2026-01-01T00:{i:02d}:00+00:00"})
    text = htmllib.unescape(client.get("/history").get_data(as_text=True))
    assert re.search(r'<span class="num">30</span><span class="lbl">Live posts', text) and re.search(r'<span class="num">60</span><span class="lbl">Likes', text)
    assert "Page 1 of 2" in text and "Older" in text
    assert '<strong class="mono">p29</strong>' in text and '<strong class="mono">p4</strong>' not in text
    assert '<strong class="mono">p4</strong>' in htmllib.unescape(client.get("/history?page=2").get_data(as_text=True))


def test_empty_history_invites_the_first_post(client, queue_file):
    assert "No posts yet" in client.get("/history").get_data(as_text=True)


def test_settings_list_every_preference_and_never_show_secrets(client, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-ant-SECRET-VALUE")
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "EAAB-SECRET-TOKEN")
    display = client.get("/settings/display").get_data(as_text=True)
    for pref in ("theme", "text", "contrast", "density", "motion", "shortcuts", "instant"):
        assert f'data-pref="{pref}"' in display
    for path in ("/settings", "/settings/display", "/channels"):
        html = client.get(path).get_data(as_text=True)
        assert "sk-ant-SECRET-VALUE" not in html and "EAAB-SECRET-TOKEN" not in html, path


# ---------------------------------------------------------------- the add dialog

def test_a_rejected_new_post_keeps_what_was_typed_and_reopens_the_form(client, queue_file):
    queue_file.write([])
    r = client.post("/queue/add", data={"csrf_token": token(client), "type": "listing", "title": "Sea view flat",
                                        "price": "AED 45,000", "location": ""}, follow_redirects=True)
    body = r.get_data(as_text=True)
    assert r.status_code == 400 and "data-open-on-load" in body and 'value="Sea view flat"' in body and 'value="AED 45,000"' in body
    assert 'name="type" value="listing" data-type-radio checked' in body


# ---------------------------------------------------------------- notices and headers

def test_notices_are_announced_appropriately_and_stay_until_dismissed(client, queue_file):
    queue_file.write([])
    ok = post(client, "/queue/add", {"type": "tip", "topic": "A topic"}).get_data(as_text=True)
    assert 'role="status" tabindex="-1" data-notice' in ok
    bad = post(client, "/queue/nope/edit", {"topic": "x"}).get_data(as_text=True)
    assert 'role="alert" tabindex="-1" data-notice' in bad
    assert "data-dismiss" in bad and "setTimeout" not in bad


def test_content_security_policy_forbids_inline_and_remote_script(client):
    csp = client.get("/queue").headers["Content-Security-Policy"]
    script_src = re.search(r"script-src ([^;]+)", csp).group(1)
    assert script_src == "'self'" and "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "http" not in csp                                              # nothing loads from other sites


def test_content_security_policy_forbids_inline_styles_too(client):
    """Styles come only from the dashboard's own stylesheets: no style="" attribute or <style> block is applied, so
    injected markup can't restyle a page (e.g. to hide a warning or dress up a fake button)."""
    csp = client.get("/queue").headers["Content-Security-Policy"]
    assert re.search(r"style-src ([^;]+)", csp).group(1) == "'self'"


def test_no_template_has_a_style_attribute_or_block():
    """The policy above would silently drop them; the utility classes in studio.css cover one-off spacing."""
    for path in Path(dashboard_app.__file__).parent.joinpath("templates").glob("*.html"):
        html = path.read_text(encoding="utf-8")
        assert not re.search(r"<[a-zA-Z][^>]*\sstyle\s*=", html), f"{path.name}: style attribute"
        assert "<style" not in html, f"{path.name}: <style> block"


def test_static_assets_are_served_with_a_cache_busting_version(client):
    body = client.get("/queue").get_data(as_text=True)
    assert re.search(r'/static/css/studio\.css\?v=\d+', body) and re.search(r'/static/js/app\.js\?v=\d+', body)
    assert client.get("/static/css/studio.css").status_code == 200


def test_a_404_is_a_friendly_page_inside_the_dashboard(client):
    r = client.get("/no-such-page")
    text = r.get_data(as_text=True)
    assert r.status_code == 404 and "Page not found" in text and 'aria-label="Main"' in text


def test_video_posts_get_a_player_in_the_inspector(client, queue_file, isolated_project):
    videos = isolated_project / "content" / "videos"
    videos.mkdir(parents=True)
    (videos / "tour.mp4").write_bytes(b"....ftypmp42")
    queue_file.write([{"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/tour.mp4"}])
    body = client.get("/queue").get_data(as_text=True)
    assert "<video" in body and "/videos/tour.mp4" in body and 'controls' in body


def test_upload_fields_say_what_they_accept(client, queue_file):
    queue_file.write([{"id": "l1", "type": "listing", "status": "draft", "title": "T", "price": "P", "location": "L"}])
    body = client.get("/queue?item=l1").get_data(as_text=True)
    assert 'accept="image/jpeg,image/png,image/webp"' in body and 'id="e-photos-hint"' in body
