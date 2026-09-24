"""Look packs: sets of ready-made looks that share a mood, used for new posts and for restyling the queue."""
import html as htmllib
import json
import re

import pytest

import approvals
import config
import content_generator
import dashboard_app
import look_packs
import poster_generator as pg
import store

COPY = {"headline": "Get your security deposit back in full", "body": "Document the condition on move-in.",
        "caption": "A caption.", "caption_ar": "تعليق.", "hashtags": ["ajman"]}
STYLE = ("template", "theme", "font")


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


@pytest.fixture(autouse=True)
def no_claude(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("packs must not call Claude")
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


def item(item_id, kind="tip", copy=COPY, status="pending", **extra):
    return {"id": item_id, "type": kind, "status": status, "topic": f"Topic {item_id}",
            **({"copy_override": copy} if copy else {}), **extra}


def styled(queue_file, n=6, **extra):
    queue_file.write([item(f"t{i}", template="glass", theme="orange", font="arial", **extra) for i in range(1, n + 1)])


def style_of(queue_file, item_id):
    found = next(i for i in queue_file.read() if i["id"] == item_id)
    return tuple(found.get(k) for k in STYLE)


# ---------------------------------------------------------------- the packs themselves

def test_every_pack_is_well_formed_and_only_names_looks_that_exist():
    keys = [p["key"] for p in pg.LOOK_PACKS]
    assert len(keys) == len(set(keys)) and len({p["name"] for p in pg.LOOK_PACKS}) == len(keys)
    text = {look["key"] for look in pg.TEXT_LOOKS}
    listing = {look["key"] for look in pg.LISTING_LOOKS}
    for pack in pg.LOOK_PACKS:
        assert re.fullmatch(r"[a-z]+", pack["key"]) and pack["blurb"].strip()
        assert pack["text"] and pack["listing"] and set(pack["text"]) <= text and set(pack["listing"]) <= listing, pack["key"]
        assert len(pack["text"]) == len(set(pack["text"])) and len(pack["listing"]) == len(set(pack["listing"]))


def test_a_pack_never_puts_the_same_layout_next_to_itself_going_round_and_back_to_the_start():
    for pack in pg.LOOK_PACKS:
        for kind in ("tip", "listing"):
            layouts = [look["template"] for look in pg.pack_looks(pack, kind)]
            if len(layouts) < 2:
                continue
            for a, b in zip(layouts, layouts[1:] + layouts[:1], strict=True):
                assert a != b, (pack["key"], kind, layouts)


def test_the_brand_pack_is_the_brand_look_and_everything_is_every_ready_made_look():
    brand = pg.pack_by_key("brand")
    assert [(look["template"], look["theme"], look["font"]) for look in pg.pack_looks(brand, "tip")] == \
        [(pg.DEFAULT_TEMPLATE, pg.DEFAULT_THEME, pg.DEFAULT_FONT)]
    everything = pg.pack_by_key("everything")
    plain = [look["key"] for look in pg.TEXT_LOOKS if not look.get("photo")]      # no photo library in this test
    assert [look["key"] for look in pg.pack_looks(everything, "tip")] == plain
    assert [look["key"] for look in pg.pack_looks(everything, "listing")] == [look["key"] for look in pg.LISTING_LOOKS]


def test_an_arabic_poster_only_gets_a_packs_looks_that_support_arabic():
    for pack in pg.LOOK_PACKS:
        looks = pg.pack_looks(pack, "tip", "ar")
        assert all(look["template"] in pg.ARABIC_TEMPLATES for look in looks), pack["key"]
        assert looks or pack["key"] == "photos", pack["key"]      # the photo pack needs a photo library to have looks
    assert pg.pack_looks(None, "tip") == [] and pg.pack_by_key("nope") is None and pg.pack_by_key(None) is None


# ---------------------------------------------------------------- new posts follow the chosen pack

def test_a_pack_mode_gives_posts_without_a_look_one_of_the_packs_looks_the_same_one_each_time(queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "luxury")
    allowed = {(look["template"], look["theme"], look["font"]) for look in pg.pack_looks(pg.pack_by_key("luxury"), "tip")}
    seen = set()
    for n in range(30):
        first = pg.style_for({"id": f"p{n}", "type": "tip"})
        assert tuple(first.values()) in allowed and first == pg.style_for({"id": f"p{n}", "type": "tip"})
        seen.add(tuple(first.values()))
    assert len(seen) > 2                                                  # the posts do vary within the pack


def test_a_look_chosen_for_a_post_still_beats_the_pack(queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "luxury")
    chosen = {"id": "p1", "type": "tip", "template": "bold", "theme": "lime", "font": "impact"}
    assert pg.style_for(chosen) == {"template": "bold", "theme": "lime", "font": "impact"}


def test_listings_take_the_packs_listing_looks(queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "modern")
    allowed = {(look["template"], look["theme"], look["font"]) for look in pg.pack_looks(pg.pack_by_key("modern"), "listing")}
    assert all(tuple(pg.style_for({"id": f"l{n}", "type": "listing"}).values()) in allowed for n in range(20))


def test_pack_mode_is_only_on_while_the_pack_still_exists_otherwise_it_falls_back(queue_file):
    store.set_setting("poster_style", "pack")
    assert pg.style_mode() == "rotate"                                     # no pack chosen
    store.set_setting("poster_pack", "vanished")
    assert pg.style_mode() == "rotate"
    store.set_setting("poster_pack", "night")
    assert pg.style_mode() == "pack" and pg.active_pack()["key"] == "night"


def test_an_arabic_post_with_a_pack_that_has_no_arabic_looks_uses_the_curated_rotation(queue_file, monkeypatch):
    english_only = {"key": "eng", "name": "Eng", "blurb": "x", "text": ["desert-luxe", "night-city"], "listing": []}
    monkeypatch.setattr(pg, "LOOK_PACKS", [english_only])
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "eng")
    style = pg.style_for({"id": "a1", "type": "tip"}, "ar")
    assert style["template"] in pg.ARABIC_TEMPLATES


def test_the_settings_page_says_a_pack_is_in_use_and_links_to_the_packs(client, queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "warm")
    html = client.get("/settings").get_data(as_text=True)
    assert "Warm and local</strong> look pack" in html and 'href="/packs"' in html
    assert 'name="mode" value="rotate" checked' not in html and 'name="mode" value="brand" checked' not in html


# ---------------------------------------------------------------- the plan for the queue

def test_the_plan_goes_through_the_packs_looks_in_queue_order_and_round_again(queue_file):
    pack = pg.pack_by_key("luxury")
    queue = [item(f"t{i}") for i in range(1, 9)]
    rows = look_packs.plan(pack, queue)["rows"]
    keys = [r["look"]["key"] for r in rows]
    expected = [look["key"] for look in pg.pack_looks(pack, "tip")]
    assert [r["id"] for r in rows] == [f"t{i}" for i in range(1, 9)]
    assert keys == [expected[i % len(expected)] for i in range(8)]
    assert all(a != b for a, b in zip(keys, keys[1:], strict=False))     # neighbours never match


def test_text_posts_and_listings_are_counted_separately(queue_file):
    pack = pg.pack_by_key("modern")
    queue = [item("t1"), item("l1", "listing"), item("t2"), item("l2", "listing")]
    rows = {r["id"]: r["look"]["key"] for r in look_packs.plan(pack, queue)["rows"]}
    text, listing = pg.pack_looks(pack, "tip"), pg.pack_looks(pack, "listing")
    assert rows == {"t1": text[0]["key"], "t2": text[1]["key"], "l1": listing[0]["key"], "l2": listing[1]["key"]}


def test_only_pending_and_draft_posts_with_saved_text_are_planned(queue_file):
    queue = [item("ok"), item("draft", status="draft"), item("gone", status="posted"), item("stuck", status="failed"),
             item("busy", status="posting"), item("vid", "video"), item("blank", copy=None),
             item("empty", copy={"headline": "", "body": ""})]
    plan = look_packs.plan(pg.pack_by_key("luxury"), queue)
    assert [r["id"] for r in plan["rows"]] == ["ok", "draft"]
    assert [i["id"] for i in plan["no_text"]] == ["blank", "empty"]


def test_the_plan_says_which_posts_already_have_the_look_and_changes_nothing(queue_file):
    pack = pg.pack_by_key("luxury")
    first = pg.pack_looks(pack, "tip")[0]
    queue = [item("t1", **{k: first[k] for k in STYLE}), item("t2", template="glass", theme="orange", font="arial")]
    queue_file.write(queue)
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    rows = look_packs.plan(pack, store.load_queue())["rows"]
    assert [r["same"] for r in rows] == [True, False]
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before


# ---------------------------------------------------------------- applying, and putting it back

def test_applying_a_pack_changes_only_layout_colour_and_font(queue_file):
    styled(queue_file, 3, scheduled_for="2026-10-01T11:00+04:00", attempts=1)
    pack = pg.pack_by_key("bold")
    plan = look_packs.plan(pack, store.load_queue())
    before = {i["id"]: dict(i) for i in queue_file.read()}
    result = look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})
    assert result["applied"] == 3 and result["skipped"] == 0
    for saved in queue_file.read():
        old = before[saved["id"]]
        assert {k: v for k, v in saved.items() if k not in STYLE} == {k: v for k, v in old.items() if k not in STYLE}
        want = next(r["look"] for r in plan["rows"] if r["id"] == saved["id"])
        assert tuple(saved[k] for k in STYLE) == tuple(want[k] for k in STYLE)


def test_a_pick_that_no_longer_fits_is_skipped_never_guessed(queue_file):
    queue_file.write([item("t1", template="glass", theme="orange", font="arial"),
                      item("t2", status="posted", template="glass", theme="orange", font="arial"),
                      item("t3", copy=None)])
    pack = pg.pack_by_key("luxury")
    good = pg.pack_looks(pack, "tip")[0]["key"]
    result = look_packs.apply(pack, {"t1": good, "t2": good, "t3": good, "t9": good, "t1x": "not-a-look"})
    assert result["applied"] == 1 and result["skipped"] == 4
    assert style_of(queue_file, "t2") == ("glass", "orange", "arial") and style_of(queue_file, "t3") == (None,) * 3
    result = look_packs.apply(pack, {"t1": "swiss-grid"})                # a real look, but not in this pack
    assert result["applied"] == 0 and result["skipped"] == 1


def test_a_look_from_the_wrong_kind_of_post_is_refused(queue_file):
    queue_file.write([item("l1", "listing", template="glass", theme="orange", font="arial")])
    text_only = pg.pack_looks(pg.pack_by_key("luxury"), "tip")[0]["key"]      # "royal-gold" is a text look
    assert look_packs.apply(pg.pack_by_key("luxury"), {"l1": text_only})["applied"] == 0


def test_only_the_first_batch_is_restyled_at_a_time(queue_file, monkeypatch):
    styled(queue_file, 5)
    monkeypatch.setattr(look_packs, "MAX_RESTYLE", 2)
    pack = pg.pack_by_key("luxury")
    plan = look_packs.plan(pack, store.load_queue())
    assert look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})["applied"] == 2


def test_the_earlier_looks_are_remembered_and_can_be_put_back(queue_file):
    queue_file.write([item("t1", template="bold", theme="lime", font="impact"), item("t2")])   # t2 has no look at all
    pack = pg.pack_by_key("luxury")
    plan = look_packs.plan(pack, store.load_queue())
    look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})
    assert style_of(queue_file, "t1") != ("bold", "lime", "impact") and style_of(queue_file, "t2")[0] is not None
    saved = json.loads(config.PACK_UNDO_PATH.read_text())
    assert saved["pack"] == "luxury" and saved["items"]["t1"] == {"template": "bold", "theme": "lime", "font": "impact"}
    assert look_packs.last_restyle()["items"].keys() == {"t1", "t2"}
    result = look_packs.undo()
    assert result["restored"] == 2 and style_of(queue_file, "t1") == ("bold", "lime", "impact")
    assert style_of(queue_file, "t2") == (None, None, None)              # it had no look, so it has none again
    assert not config.PACK_UNDO_PATH.exists() and look_packs.last_restyle() is None


def test_putting_back_leaves_a_post_alone_that_has_gone_out_since(queue_file):
    styled(queue_file, 2)
    pack = pg.pack_by_key("luxury")
    plan = look_packs.plan(pack, store.load_queue())
    look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})
    store.update_item("t1", {"status": "posted"})
    posted_look = style_of(queue_file, "t1")
    result = look_packs.undo()
    assert result["restored"] == 1 and result["skipped"] == 1 and style_of(queue_file, "t1") == posted_look
    assert look_packs.undo() == {"restored": 0, "skipped": 0, "redrawn": 0, "failed": 0}      # nothing left to put back


def test_a_damaged_undo_file_means_nothing_to_put_back(queue_file):
    config.PACK_UNDO_PATH.parent.mkdir(parents=True, exist_ok=True)
    for text in ("not json", "[]", '{"items": {}}', '{"items": "x"}'):
        config.PACK_UNDO_PATH.write_text(text)
        assert look_packs.last_restyle() is None


def test_posters_that_already_exist_are_redrawn_and_others_are_not_made(queue_file):
    styled(queue_file, 2)
    pg.generate_poster(store.load_queue()[0], COPY)                      # t1 has a poster, t2 doesn't
    old = pg.latest_renders()["t1"].read_bytes()
    pack = pg.pack_by_key("night")
    plan = look_packs.plan(pack, store.load_queue())
    result = look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})
    assert result["redrawn"] == 1 and result["failed"] == 0
    assert pg.latest_renders()["t1"].read_bytes() != old and "t2" not in pg.latest_renders()


def test_a_poster_that_cannot_be_redrawn_is_counted_and_the_look_is_still_saved(queue_file, monkeypatch):
    styled(queue_file, 1)
    pg.generate_poster(store.load_queue()[0], COPY)
    monkeypatch.setattr(pg, "generate_poster", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no photo")))
    pack = pg.pack_by_key("night")
    result = look_packs.apply(pack, {"t1": pg.pack_looks(pack, "tip")[0]["key"]})
    assert result["applied"] == 1 and result["failed"] == 1 and style_of(queue_file, "t1")[0] == "skyline"


def test_a_post_that_was_approved_needs_approving_again_and_the_result_says_so(queue_file):
    store.set_setting("approval_mode", "all")
    styled(queue_file, 2)
    queue = store.load_queue()
    store.update_item("t1", {"approved_hash": approvals.fingerprint(queue[0])})
    pack = pg.pack_by_key("night")
    plan = look_packs.plan(pack, store.load_queue())
    result = look_packs.apply(pack, {r["id"]: r["look"]["key"] for r in plan["rows"]})
    assert result["approve_again"] == 1
    assert approvals.state(store.find_item(store.load_queue(), "t1")) == "changed"


# ---------------------------------------------------------------- the pages

def test_the_packs_page_lists_every_pack_and_marks_the_one_in_use(client, queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "fresh")
    html = client.get("/packs").get_data(as_text=True)
    for pack in pg.LOOK_PACKS:
        assert f'href="/packs/{pack["key"]}"' in html and htmllib.escape(pack["name"], quote=False) in html
    assert html.count("In use for new posts") == 1
    assert re.search(r'class="pack-card is-active" href="/packs/fresh"', html)


def test_the_brand_look_setting_shows_the_brand_pack_as_in_use(client, queue_file):
    store.set_setting("poster_style", "brand")
    assert re.search(r'class="pack-card is-active" href="/packs/brand"', client.get("/packs").get_data(as_text=True))


def test_the_packs_tab_sits_under_posts_and_a_pack_page_belongs_to_it(client, queue_file):
    for path in ("/packs", "/packs/luxury"):
        html = client.get(path).get_data(as_text=True)
        assert '<a href="/packs" aria-current="page">Packs</a>' in html          # the sub-tab is the current one
        assert 'aria-current="true">Posts' in html                                # and Posts is the current section
    assert '<a href="/queue">Queue</a>' in client.get("/packs").get_data(as_text=True)
    assert client.get("/packs/nope").status_code == 404


def test_a_pack_page_shows_each_queued_post_in_the_look_it_would_get_and_changes_nothing(client, queue_file):
    styled(queue_file, 3)
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    html = client.get("/packs/luxury").get_data(as_text=True)
    assert html.count('name="ids"') == 3 and html.count('name="look_t') == 3
    first = pg.pack_looks(pg.pack_by_key("luxury"), "tip")[0]
    assert f'/queue/t1/look/{first["template"]}/{first["theme"]}/{first["font"]}.jpg' in html
    assert "Would become" in html and first["name"] in html
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before and not config.PACK_UNDO_PATH.exists()


def test_a_pack_page_with_nothing_to_restyle_says_so(client, queue_file):
    queue_file.write([item("t1", status="posted"), item("t2", copy=None)])
    html = client.get("/packs/luxury").get_data(as_text=True)
    assert "No pending post has saved text" in html and "1 pending post has no saved text yet" in html


def test_the_page_warns_that_approved_posts_will_need_approving_again(client, queue_file):
    styled(queue_file, 1)
    assert "needs approving again" not in client.get("/packs/luxury").get_data(as_text=True)
    store.set_setting("approval_mode", "all")
    assert "needs approving again" in client.get("/packs/luxury").get_data(as_text=True)


def test_using_a_pack_for_new_posts_saves_it_and_needs_the_csrf_token(client, queue_file):
    assert client.post("/packs/luxury/use").status_code == 403
    assert store.get_setting("poster_style") is None
    response = post(client, "/packs/luxury/use")
    assert response.status_code == 302 and store.get_setting("poster_style") == "pack"
    assert store.get_setting("poster_pack") == "luxury" and pg.style_mode() == "pack"
    assert "Luxury look pack" in notices(client.get("/packs/luxury"))[0]
    html = client.get("/packs/luxury").get_data(as_text=True)
    assert "In use for new posts" in html and "Use Luxury for new posts" not in html


def test_using_the_brand_pack_turns_the_brand_look_mode_on(client, queue_file):
    post(client, "/packs/luxury/use")
    post(client, "/packs/brand/use")
    assert store.get_setting("poster_style") == "brand" and pg.style_mode() == "brand"


def test_an_unknown_pack_cannot_be_used_applied_or_restored(client, queue_file):
    assert post(client, "/packs/nope/use").status_code == 404
    assert post(client, "/packs/nope/apply", ids="t1").status_code == 404
    assert post(client, "/packs/nope/restore").status_code == 404


def test_restyling_from_the_page_applies_exactly_what_was_shown_and_offers_to_put_it_back(client, queue_file):
    styled(queue_file, 3)
    html = client.get("/packs/night").get_data(as_text=True)
    form = {"ids": re.findall(r'name="ids" value="([\w-]+)"', html)}
    for item_id in form["ids"]:
        form[f"look_{item_id}"] = re.search(rf'name="look_{item_id}" value="([\w-]+)"', html).group(1)
    response = post(client, "/packs/night/apply", **form)
    assert response.status_code == 302
    text = notices(client.get("/packs/night"))[0]
    assert "Restyled 3 posts with the Night mode look pack" in text and "put the earlier looks back" in text
    looks = pg.pack_looks(pg.pack_by_key("night"), "tip")
    assert [style_of(queue_file, f"t{i}")[0] for i in (1, 2, 3)] == [looks[i]["template"] for i in range(3)]
    assert "Put the earlier looks back" in client.get("/packs/night").get_data(as_text=True)


def test_unticked_posts_are_left_exactly_as_they_were(client, queue_file):
    styled(queue_file, 3)
    html = client.get("/packs/night").get_data(as_text=True)
    key = re.search(r'name="look_t1" value="([\w-]+)"', html).group(1)
    post(client, "/packs/night/apply", ids="t1", look_t1=key)
    assert style_of(queue_file, "t2") == ("glass", "orange", "arial") and style_of(queue_file, "t3") == ("glass", "orange", "arial")
    assert style_of(queue_file, "t1") != ("glass", "orange", "arial")


def test_applying_with_nothing_ticked_or_stale_picks_explains_and_changes_nothing(client, queue_file):
    styled(queue_file, 2)
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    assert "Tick at least one post" in notices(client.get(post(client, "/packs/night/apply").headers["Location"]))[0]
    response = post(client, "/packs/night/apply", ids="t1", look_t1="not-a-look")
    assert "changed since the page was drawn" in notices(client.get(response.headers["Location"]))[0]
    post(client, "/packs/night/apply", ids="../../etc/passwd", **{"look_../../etc/passwd": "night-city"})   # not an id
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before


def test_putting_the_earlier_looks_back_from_the_page(client, queue_file):
    styled(queue_file, 2)
    html = client.get("/packs/luxury").get_data(as_text=True)
    for item_id in ("t1", "t2"):
        post(client, "/packs/luxury/apply", ids=item_id,
             **{f"look_{item_id}": re.search(rf'name="look_{item_id}" value="([\w-]+)"', html).group(1)})
    assert style_of(queue_file, "t2") != ("glass", "orange", "arial")
    response = post(client, "/packs/luxury/restore")
    assert response.status_code == 302 and "Put back the earlier look on 1 post" in notices(client.get("/packs/luxury"))[0]
    assert style_of(queue_file, "t2") == ("glass", "orange", "arial")
    assert "There is nothing to put back" in notices(client.get(post(client, "/packs/luxury/restore").headers["Location"]))[0]


def test_the_style_gallery_says_which_looks_belong_to_the_pack_in_use(client, queue_file):
    store.set_setting("poster_style", "pack")
    store.set_setting("poster_pack", "luxury")
    royal = pg.pack_looks(pg.pack_by_key("luxury"), "tip")[0]                  # Glass, Burgundy, Palatino
    html = client.get(f"/styles?theme={royal['theme']}&font={royal['font']}").get_data(as_text=True)
    assert "In the Luxury pack" in html and "In the curated rotation" not in html
