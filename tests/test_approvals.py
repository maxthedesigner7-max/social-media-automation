"""Approval before posting: the rules, what invalidates an approval, the shared gate and the dashboard."""
import html as htmllib
import re

import pytest
from PIL import Image

import approvals
import config
import dashboard_app
import gates
import store

COPY = {"headline": "Get your deposit back", "body": "Document it.", "caption": "A caption.", "caption_ar": "",
        "hashtags": ["ajman"]}
GOOD = {"permit_number": "AJ-1", "permit_expires": "2999-01-01"}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def post(client, url, **data):
    return client.post(url, data={"csrf_token": csrf(client), **data})


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def page(client, path="/queue"):
    return client.get(path).get_data(as_text=True)


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "white").save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def tip(item_id="t1", copy=COPY, poster=True, **extra):
    if poster:
        poster_for(item_id)
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            **({"copy_override": dict(copy)} if copy else {}), **extra}


def listing(item_id="l1", poster=True, **extra):
    if poster:
        poster_for(item_id)
    return {"id": item_id, "type": "listing", "status": "pending", "title": f"Flat {item_id}", "price": "AED 40,000/year",
            "location": "Ajman", "copy_override": dict(COPY), **GOOD, **extra}


def mode(value):
    store.set_setting("approval_mode", value)


# ---------------------------------------------------------------- the setting

def test_approval_is_off_by_default_so_nothing_changes():
    assert approvals.DEFAULT_MODE == "off" and approvals.mode() == "off"
    for item in (tip(), listing(), {"id": "v", "type": "video", "status": "pending", "title": "T"}):
        assert not approvals.needs_approval(item) and approvals.state(item) == "not_needed"
        assert approvals.problem(item) is None and approvals.flag(item) is None and gates.eligible(item)


def test_junk_settings_fall_back_to_off_instead_of_crashing():
    for junk in (["all"], {"a": 1}, 5, True, None, "sometimes"):
        store.set_setting("approval_mode", junk)
        assert approvals.mode() == "off"


@pytest.mark.parametrize("chosen, kind, needed", [
    ("all", "tip", True), ("all", "awareness", True), ("all", "listing", True), ("all", "promotion", True), ("all", "video", True),
    ("ads", "tip", False), ("ads", "awareness", False), ("ads", "video", False), ("ads", "listing", True),
    ("ads", "promotion", True), ("off", "listing", False), ("all", "mystery", False),
])
def test_which_posts_each_mode_asks_about(chosen, kind, needed):
    mode(chosen)
    assert approvals.needs_approval({"id": "x", "type": kind}) is needed


def test_switching_a_mode_on_never_approves_anything():
    queue = [tip("a"), listing("l")]
    mode("all")
    assert [approvals.state(i) for i in queue] == ["waiting", "waiting"]
    assert all(not i.get("approved_hash") for i in queue)


# ---------------------------------------------------------------- what an approval covers

def approved_copy_of(item):
    return {**item, "approved_hash": approvals.fingerprint(item)}


def test_the_fingerprint_ignores_bookkeeping_and_key_order():
    item = tip()
    base = approvals.fingerprint(item)
    for change in ({"status": "failed"}, {"attempts": 2}, {"last_error": "boom"}, {"claimed_at": "x"},
                   {"approved_at": "2026-01-01"}, {"approved_hash": "abc"}, {"note": "hi"}, {"source": "auto"}):
        assert approvals.fingerprint({**item, **change}) == base, change
    shuffled = dict(reversed(list(item.items())))
    assert approvals.fingerprint(shuffled) == base
    assert len(base) == 20 and approvals.fingerprint(tip("other")) != base


@pytest.mark.parametrize("field, value", [
    ("topic", "A different topic"), ("template", "bold"), ("theme", "emerald"), ("font", "georgia"),
    ("poster_language", "ar"), ("permit_number", "AJ-9"), ("details", "new"), ("photos", ["content/photos/a.jpg"]),
    ("video_path", "content/videos/x.mp4"),
])
def test_changing_what_would_post_changes_the_fingerprint(field, value):
    item = tip(copy={**COPY, "headline_ar": "عنوان"})
    if field == "poster_language":
        item["type"] = "tip"                                   # a text post can be drawn in Arabic
    assert approvals.fingerprint({**item, field: value}) != approvals.fingerprint(item)


@pytest.mark.parametrize("key, value", [("headline", "Changed"), ("body", "Changed"), ("caption", "Changed"),
                                        ("caption_ar", "تغيير"), ("hashtags", ["other"]), ("headline_ar", "عنوان"),
                                        ("body_ar", "نص")])
def test_every_part_of_the_saved_copy_counts(key, value):
    item = tip()
    assert approvals.fingerprint(tip(copy={**COPY, key: value})) != approvals.fingerprint(item)


def test_a_change_in_settings_that_changes_the_poster_asks_for_a_fresh_look():
    store.set_setting("poster_style", "brand")
    ids = [f"tip-{n}" for n in range(30)]
    before = {i: approvals.fingerprint(tip(i, poster=False)) for i in ids}
    store.set_setting("poster_style", "rotate")                # unpinned posts now get a varied look
    after = {i: approvals.fingerprint(tip(i, poster=False)) for i in ids}
    assert sum(before[i] != after[i] for i in ids) >= 20        # most posts would now be drawn differently
    store.set_setting("permit_print", True)
    listing_item = listing("l1", poster=False)
    with_print = approvals.fingerprint(listing_item)
    store.set_setting("permit_print", False)                   # the permit line would no longer be printed
    assert approvals.fingerprint(listing_item) != with_print


def test_a_pinned_posts_approval_survives_a_change_in_the_default_look():
    item = tip(template="glass", theme="orange", font="arial", poster_language="en")
    store.set_setting("poster_style", "brand")
    before = approvals.fingerprint(item)
    store.set_setting("poster_style", "rotate")
    assert approvals.fingerprint(item) == before


# ---------------------------------------------------------------- states

def test_a_post_moves_from_waiting_to_approved_to_changed_and_back():
    mode("all")
    item = tip()
    assert approvals.state(item) == "waiting"
    item = approved_copy_of(item)
    assert approvals.state(item) == "approved" and approvals.problem(item) is None
    edited = {**item, "copy_override": {**COPY, "headline": "Edited after approval"}}
    assert approvals.state(edited) == "changed" and "changed after you approved" in approvals.problem(edited)
    assert approvals.state(approved_copy_of(edited)) == "approved"


def test_only_pending_posts_are_ever_held():
    mode("all")
    for status in ("draft", "posted", "posting", "failed"):
        assert approvals.problem({**tip(), "status": status}) is None, status
    assert approvals.problem(tip()) == "Waiting for your approval."


def test_what_the_dashboard_flag_says():
    mode("all")
    waiting = approvals.flag(tip())
    assert waiting == {"state": "waiting", "message": "Waiting for your approval.", "level": "warning", "at": None}
    ok = approvals.flag({**approved_copy_of(tip()), "approved_at": "2026-09-21T10:00:00+00:00"})
    assert ok["state"] == "approved" and ok["level"] == "ok" and ok["at"] == "2026-09-21T10:00:00+00:00"
    changed = approvals.flag({**approved_copy_of(tip()), "topic": "edited"})
    assert changed["state"] == "changed" and "approve it again" in changed["message"]
    assert approvals.flag({**tip(), "status": "posted"}) is None


def test_waiting_lists_pending_posts_that_need_a_look():
    mode("all")
    queue = [tip("a"), approved_copy_of(tip("b")), {**approved_copy_of(tip("c")), "topic": "edited"},
             {**tip("d"), "status": "posted"}, {**tip("e"), "status": "draft"}]
    assert [i["id"] for i in approvals.waiting(queue)] == ["a", "c"]
    mode("off")
    assert approvals.waiting(queue) == []


# ---------------------------------------------------------------- approving

def test_what_must_exist_before_a_post_can_be_approved():
    assert approvals.review_problem(tip()) is None
    assert "Only pending posts" in approvals.review_problem({**tip(), "status": "draft"})
    assert "Only pending posts" in approvals.review_problem({**tip("p2"), "status": "posted"})
    assert "no saved headline and caption" in approvals.review_problem(tip("nocopy", copy=None))
    assert "no saved headline and caption" in approvals.review_problem(tip("blank", copy={**COPY, "caption": ""}))
    assert "no poster yet" in approvals.review_problem(tip("noposter", poster=False))
    video = {"id": "v1", "type": "video", "status": "pending", "title": "Tour", "video_path": "content/videos/v.mp4"}
    assert approvals.review_problem(video) is None                              # written at posting time; nothing to review


def test_approving_records_what_was_approved_and_when(queue_file):
    queue_file.write([tip("a")])
    mode("all")
    item = approvals.approve("a")
    assert item["approved_hash"] == approvals.fingerprint(item) and item["approved_at"]
    assert approvals.state(queue_file.read()[0]) == "approved"
    first = item["approved_at"]
    again = approvals.approve("a")                                              # approving again just refreshes it
    assert again["approved_hash"] == item["approved_hash"] and again["approved_at"] >= first


def test_approving_something_that_cannot_be_approved_says_why_and_changes_nothing(queue_file):
    queue_file.write([tip("nocopy", copy=None), {**tip("d"), "status": "draft"}])
    mode("all")
    with pytest.raises(approvals.ApprovalError, match="no saved headline"):
        approvals.approve("nocopy")
    with pytest.raises(approvals.ApprovalError, match="Only pending"):
        approvals.approve("d")
    with pytest.raises(store.QueueError, match="not found"):
        approvals.approve("ghost")
    assert all("approved_hash" not in i for i in queue_file.read())


def test_approving_many_reports_each_one(queue_file):
    queue_file.write([tip("ok1"), tip("ok2"), tip("nocopy", copy=None), {**tip("draft"), "status": "draft"}])
    approved, skipped = approvals.approve_many(["ok1", "ok2", "nocopy", "draft", "ghost", "ok1"])
    assert approved == ["ok1", "ok2"]
    assert dict(skipped)["ghost"] == "not in the queue" and "no saved headline" in dict(skipped)["nocopy"]
    assert "Only pending" in dict(skipped)["draft"] and len(skipped) == 3          # the repeated id is handled once


def test_approving_leaves_every_other_field_alone(queue_file):
    queue_file.write([tip("a", attempts=1, last_error="old", source="auto")])
    approvals.approve("a")
    item = queue_file.read()[0]
    assert item["attempts"] == 1 and item["last_error"] == "old" and item["source"] == "auto" and item["copy_override"] == COPY


def test_taking_approval_back(queue_file):
    queue_file.write([tip("a"), tip("b")])
    approvals.approve_many(["a"])
    assert approvals.revoke_many(["a", "b", "ghost"]) == ["a"]                  # only a had one
    assert all("approved_hash" not in i and "approved_at" not in i for i in queue_file.read())
    assert approvals.revoke_many(["a"]) == []


# ---------------------------------------------------------------- the shared gate

def test_the_gate_reports_the_first_rule_that_holds_a_post_back():
    mode("all")
    no_permit_unapproved = {**listing("l1"), "permit_number": None, "permit_expires": None}
    assert gates.problem(no_permit_unapproved)[0] == "permit"                   # the permit is checked first
    assert gates.problem(listing("l2")) == ("approval", "Waiting for your approval.")
    assert gates.problem(approved_copy_of(listing("l3"))) is None and gates.eligible(approved_copy_of(listing("l3")))
    mode("off")
    assert gates.problem(listing("l2")) is None


def test_held_groups_pending_posts_by_reason_once_each():
    mode("all")
    queue = [{**listing("a"), "permit_number": None}, listing("b"), approved_copy_of(listing("c")), tip("d"),
             {**tip("e"), "status": "posted"}, {**listing("f"), "status": "draft", "permit_number": None}]
    held = gates.held(queue)
    assert [i["id"] for i in held["permit"]] == ["a"] and [i["id"] for i in held["approval"]] == ["b", "d"]


def test_the_queue_pick_skips_unapproved_posts(queue_file):
    mode("all")
    queue_file.write([tip("first"), approved_copy_of(tip("second")), tip("third")])
    assert store.peek_next(eligible=gates.eligible)["id"] == "second"
    assert store.claim(eligible=gates.eligible)["id"] == "second"
    assert store.claim(eligible=gates.eligible) is None
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"first": "pending", "second": "posting", "third": "pending"}


# ---------------------------------------------------------------- the dashboard

def test_settings_offers_the_three_modes_with_off_chosen(client, queue_file):
    queue_file.write([])
    section = page(client, "/settings").split('id="approval-heading"', 1)[1].split("</section>", 1)[0]
    assert "Approve property ads first" in section and "Approve every post first" in section
    assert re.search(r'name="mode" value="off" checked', section) and 'name="mode" value="all" checked' not in section
    assert "doesn't approve anything for you" in section and "Post now" in section


def test_changing_the_mode_says_how_many_posts_now_wait(client, queue_file):
    queue_file.write([tip("a"), tip("b"), listing("l1")])
    assert client.post("/settings/approval", data={"mode": "all"}).status_code == 403
    post(client, "/settings/approval", mode="all")
    assert approvals.mode() == "all"
    assert "3 pending posts are waiting for approval now" in notices(client.get("/settings"))[0]
    post(client, "/settings/approval", mode="ads")
    assert "1 pending post is waiting for approval now" in notices(client.get("/settings"))[0]
    post(client, "/settings/approval", mode="off")
    assert "Saved: posts go out on their own again." in notices(client.get("/settings"))[0]
    post(client, "/settings/approval", mode="whenever")
    assert approvals.mode() == "off" and "Choose one of the options" in notices(client.get("/settings"))[0]


def test_nothing_shows_when_approval_is_off(client, queue_file):
    queue_file.write([tip("a"), listing("l1")])
    html = page(client) + page(client, "/queue?item=a") + page(client, "/")
    for text in ("Needs approval", "Approve again", "waiting for your approval", "Waiting for approval", 'value="approve"'):
        assert text not in html, text


def test_badges_banner_and_bar_when_approval_is_on(client, queue_file):
    mode("all")
    queue_file.write([tip("waiting"), approved_copy_of(tip("ok")), {**approved_copy_of(tip("edited")), "topic": "Edited"},
                      {**tip("done"), "status": "posted"}, {**tip("parked"), "status": "draft"}])
    html = page(client)
    cards = {m.group(1): m.group(2) for m in re.finditer(r'<article class="card[^"]*" data-item-id="([^"]+)">(.*?)</article>', html, re.S)}
    assert "Needs approval<" in cards["waiting"] and "badge-posting" in cards["waiting"]
    assert "Approved<" in cards["ok"] and "badge-posted" in cards["ok"]
    assert "Approve again<" in cards["edited"]
    assert "approval" not in cards["done"].lower() and "Needs approval" not in cards["parked"]
    assert "2 pending posts are waiting for your approval" in html and 'href="/queue?approval=waiting"' in html
    assert 'name="action" value="approve"' in html and "Take back approval" in html
    only = page(client, "/queue?approval=waiting")
    assert re.findall(r'data-item-id="([^"]+)"', only) == ["waiting", "edited"] and "Show all posts" in only
    assert "Showing 2 of 2 posts matching your filters" in only


def test_the_banner_is_singular_for_one_and_gone_when_all_are_approved(client, queue_file):
    mode("all")
    queue_file.write([tip("only")])
    assert "1 pending post is waiting for your approval" in page(client)
    approvals.approve("only")
    assert "waiting for your approval" not in page(client)


def test_the_inspector_shows_what_approval_says_and_the_right_button(client, queue_file):
    mode("all")
    queue_file.write([tip("waiting"), approved_copy_of({**tip("ok"), "approved_at": "2026-01-01T00:00:00+00:00"})])
    waiting = page(client, "/queue?item=waiting").split('class="inspector"', 1)[1]
    assert "Waiting for your approval. It won't be posted until you approve it." in waiting
    assert 'action="/queue/waiting/approve"' in waiting and "revoke" not in waiting
    ok = page(client, "/queue?item=ok").split('class="inspector"', 1)[1]
    assert re.search(r"Approved (?:\d+ days ago|just now|.*ago)\. It will go out in its turn with exactly this text and poster", ok)
    assert 'action="/queue/ok/revoke"' in ok and 'action="/queue/ok/approve"' not in ok


def test_approving_from_the_dashboard(client, queue_file):
    mode("all")
    queue_file.write([tip("a")])
    assert client.post("/queue/a/approve").status_code == 403
    response = post(client, "/queue/a/approve")
    assert response.status_code == 302 and response.headers["Location"].endswith("/queue?item=a")
    assert approvals.state(queue_file.read()[0]) == "approved"
    assert "Approved a. It will go out in its turn with exactly this text and poster" in notices(client.get("/queue"))[0]
    post(client, "/queue/a/revoke")
    assert approvals.state(queue_file.read()[0]) == "waiting" and "taken back" in notices(client.get("/queue"))[0]
    post(client, "/queue/a/revoke")
    assert "had no approval to take back" in notices(client.get("/queue"))[0]


def test_approving_what_cannot_be_approved_explains_why(client, queue_file):
    mode("all")
    queue_file.write([tip("nocopy", copy=None), tip("noposter", poster=False), {**tip("draft"), "status": "draft"}])
    post(client, "/queue/nocopy/approve")
    assert "Not approved: It has no saved headline and caption yet" in notices(client.get("/queue"))[0]
    post(client, "/queue/noposter/approve")
    assert "Not approved: It has no poster yet" in notices(client.get("/queue"))[0]
    post(client, "/queue/draft/approve")
    assert "Only pending posts can be approved" in notices(client.get("/queue"))[0]
    post(client, "/queue/ghost/approve")
    assert "not found" in notices(client.get("/queue"))[0]
    assert all("approved_hash" not in i for i in queue_file.read())


def test_approving_or_revoking_needs_a_same_site_request(client, queue_file):
    mode("all")
    queue_file.write([tip("a")])
    cross = client.post("/queue/a/approve", data={"csrf_token": csrf(client)}, headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403 and "approved_hash" not in queue_file.read()[0]
    assert client.post("/queue/a/revoke", data={}).status_code == 403


def test_bulk_approve_and_take_back(client, queue_file):
    mode("all")
    queue_file.write([tip("a"), tip("b"), tip("nocopy", copy=None)])
    post(client, "/queue/bulk", ids=["a", "b", "nocopy"], action="approve")
    message = notices(client.get("/queue"))[0]
    assert message.startswith("Approved 2 post(s).") and "nocopy (It has no saved headline and caption yet" in message
    assert [approvals.state(i) for i in queue_file.read()] == ["approved", "approved", "waiting"]
    post(client, "/queue/bulk", ids=["a"], action="revoke")
    assert "Took back approval for 1 post(s)." in notices(client.get("/queue"))[0]
    assert [approvals.state(i) for i in queue_file.read()] == ["waiting", "approved", "waiting"]


def test_editing_a_post_after_approval_asks_for_approval_again(client, queue_file):
    mode("all")
    queue_file.write([tip("a")])
    approvals.approve("a")
    post(client, "/queue/a/design", action="update", template="classic", theme="orange", font="arial",
         headline="A changed headline", body="Document it.", caption="A caption.", caption_ar="", hashtags="ajman")
    assert approvals.state(queue_file.read()[0]) == "changed"
    html = page(client, "/queue")
    assert "Approve again<" in html and "1 pending post is waiting for your approval" in html


def test_next_up_and_home_skip_unapproved_posts(client, queue_file):
    mode("all")
    queue_file.write([tip("first"), approved_copy_of(tip("second"))])
    queue = page(client)
    assert re.search(r'data-item-id="second">.*?Next up', queue, re.S)
    assert not re.search(r'data-item-id="first">(?:(?!</article>).)*Next up', queue, re.S)
    home = page(client, "/")
    assert re.search(r'class="plan-post is-next[^"]*" href="/queue\?item=second"', home)
    assert 'href="/queue?item=first"' in home.split("<h3>Held back</h3>", 1)[1][:600]
    assert "1 post waiting for your approval" in home and 'href="/queue?approval=waiting"' in home
    approvals.approve("first")
    assert "waiting for your approval" not in page(client, "/")


def test_a_hand_edited_junk_setting_cannot_crash_the_pages(client, queue_file):
    queue_file.write([tip("a")])
    store.set_setting("approval_mode", ["all"])
    for path in ("/queue", "/queue?item=a", "/", "/settings"):
        assert client.get(path).status_code == 200, path


def test_approval_and_permits_can_both_hold_a_post_and_both_are_shown(client, queue_file):
    mode("all")
    queue_file.write([{**listing("l1"), "permit_number": None, "permit_expires": None}])
    html = page(client, "/queue?item=l1")
    assert "Needs approval<" in html and "No permit<" in html
    inspector = html.split('class="inspector"', 1)[1]
    assert "Waiting for your approval." in inspector and "No ad permit number." in inspector
    assert "waiting for your approval" in html and "waiting for a valid ad permit" in html
