"""Ad permits in the dashboard: entering them, seeing what is held back, and the Settings rule."""
import html as htmllib
import re

import pytest

import dashboard_app
import permits
import store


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


def listing(item_id="l1", **extra):
    return {"id": item_id, "type": "listing", "status": "pending", "title": f"Flat {item_id}", "price": "AED 40,000/year",
            "location": "Ajman", **extra}


def tip(item_id="t1", **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}


GOOD = {"permit_number": "AJ-1234", "permit_expires": "2999-01-01"}


def add_form(**extra):
    return {"type": "listing", "title": "Flat", "price": "AED 1", "location": "Ajman", **extra}


# ---------------------------------------------------------------- entering a permit

def test_the_add_dialog_and_the_edit_form_ask_for_a_permit_on_ads_only(client, queue_file):
    queue_file.write([listing("l1"), {**listing("p1"), "type": "promotion", "title": "Offer"}, tip("t1")])
    dialog = page(client).split('<dialog id="add-dialog"', 1)[1].split("</dialog>", 1)[0]
    assert re.search(r'data-type-group="listing promotion">\s*<div class="field"><label for="add-permit">Ad permit number', dialog)
    assert 'name="permit_expires"' in dialog and 'type="date"' in dialog
    for kind, expected in (("l1", True), ("p1", True), ("t1", False)):
        html = page(client, f"/queue?item={kind}")
        assert ('name="permit_number"' in html.split("Edit details", 1)[1].split("</details>", 1)[0]) is expected, kind


def test_adding_a_listing_saves_its_permit_and_a_tip_ignores_the_fields(client, queue_file):
    queue_file.write([])
    post(client, "/queue/add", **add_form(permit_number="  AJ-2026/77  ", permit_expires="2026-12-31"))
    saved = queue_file.read()[0]
    assert saved["permit_number"] == "AJ-2026/77" and saved["permit_expires"] == "2026-12-31" and saved["status"] == "draft"
    post(client, "/queue/add", type="tip", topic="A tip", permit_number="AJ-9", permit_expires="2026-12-31")
    tip_item = queue_file.read()[1]
    assert tip_item["type"] == "tip" and "permit_number" not in tip_item and "permit_expires" not in tip_item


def test_a_promotion_can_carry_a_permit_too(client, queue_file):
    queue_file.write([])
    post(client, "/queue/add", type="promotion", title="Zero commission", details="This month", permit_number="AJ-5")
    assert queue_file.read()[0]["permit_number"] == "AJ-5"


def test_a_listing_can_be_added_without_a_permit_and_says_it_is_needed_later(client, queue_file):
    queue_file.write([])
    response = post(client, "/queue/add", **add_form())
    assert response.status_code == 302 and "permit_number" not in queue_file.read()[0]
    html = page(client, response.headers["Location"])
    assert "No ad permit number." in html and "It can't be posted until it has a valid ad permit." in html   # a draft: not yet blocking


@pytest.mark.parametrize("field, value, message", [
    ("permit_number", "<script>", "permit number can use letters"),
    ("permit_number", "x" * 41, "permit number can use letters"),
    ("permit_expires", "31/12/2026", "real date"),
])
def test_a_bad_permit_shows_the_reason_and_keeps_what_was_typed(client, queue_file, field, value, message):
    queue_file.write([])
    response = post(client, "/queue/add", **add_form(**{field: value}))
    html = response.get_data(as_text=True)
    assert response.status_code == 400 and message in html and 'data-open-on-load' in html
    assert queue_file.read() == []
    assert f'value="{htmllib.escape(value)}"' in html.split('data-type-group="listing promotion"', 1)[1][:700]   # kept, escaped
    assert "<script>" not in html


def test_editing_sets_changes_and_clears_a_permit(client, queue_file):
    queue_file.write([listing("l1")])
    post(client, "/queue/l1/edit", title="Flat l1", price="AED 40,000/year", location="Ajman", permit_number="AJ-1",
         permit_expires="2999-01-01")
    assert (queue_file.read()[0]["permit_number"], queue_file.read()[0]["permit_expires"]) == ("AJ-1", "2999-01-01")
    post(client, "/queue/l1/edit", title="Flat l1", price="AED 40,000/year", location="Ajman", permit_number="AJ-2", permit_expires="")
    item = queue_file.read()[0]
    assert item["permit_number"] == "AJ-2" and "permit_expires" not in item                    # a blank clears just that field
    bad = post(client, "/queue/l1/edit", title="Flat l1", price="AED 40,000/year", location="Ajman", permit_number="<b>")
    assert bad.status_code == 302 and "permit number can use letters" in notices(client.get("/queue"))[0]
    assert queue_file.read()[0]["permit_number"] == "AJ-2"                                      # nothing half-saved


def test_saving_a_pending_ad_that_still_lacks_a_valid_permit_says_it_will_not_post(client, queue_file):
    queue_file.write([listing("l1")])
    post(client, "/queue/l1/edit", title="Flat l1", price="AED 40,000/year", location="Ajman")
    saved, warning = notices(client.get("/queue"))
    assert saved == "Saved l1." and "No ad permit number. This ad won't be posted until it has a valid ad permit." == warning
    post(client, "/queue/l1/edit", title="Flat l1", price="AED 40,000/year", location="Ajman", **GOOD)
    assert notices(client.get("/queue")) == ["Saved l1."]


# ---------------------------------------------------------------- what is held back

def test_cards_and_the_inspector_say_what_is_wrong_with_a_permit(client, queue_file):
    queue_file.write([listing("none"), listing("old", permit_number="AJ-1", permit_expires="2020-01-01"),
                      listing("soon", permit_number="AJ-1", permit_expires=permits.today().isoformat()),
                      listing("nodate", permit_number="AJ-1"), listing("fine", **GOOD), tip("t1")])
    html = page(client)
    cards = {m.group(1): m.group(2) for m in re.finditer(r'<article class="card[^"]*" data-item-id="([^"]+)">(.*?)</article>', html, re.S)}
    assert "No permit<" in cards["none"] and "badge-failed" in cards["none"]
    assert "Permit expired<" in cards["old"] and "Permit ends soon<" in cards["soon"] and "badge-posting" in cards["soon"]
    assert "No permit end date<" in cards["nodate"]
    assert "ermit" not in re.sub(r"Flat \w+|Next up", "", cards["fine"]) and "ermit" not in cards["t1"]
    inspector = page(client, "/queue?item=old").split('class="inspector"', 1)[1]
    assert "The permit expired on 2020-01-01. It won't be posted until it has a valid ad permit." in inspector


def test_a_posted_ad_shows_nothing_about_its_permit(client, queue_file):
    queue_file.write([{**listing("done"), "status": "posted"}])
    html = page(client, "/queue?item=done")
    assert "No permit<" not in html and "No ad permit number." not in html


def test_the_queue_says_how_many_ads_are_waiting_and_can_show_only_them(client, queue_file):
    queue_file.write([listing("a"), {**listing("b"), "type": "promotion", "title": "Offer"}, listing("ok", **GOOD), tip("t1"),
                      {**listing("draft-ad"), "status": "draft"}])
    html = page(client)
    assert "2 pending property ads are waiting for a valid ad permit" in html and 'href="/queue?permit=blocked"' in html
    only = page(client, "/queue?permit=blocked")
    shown = re.findall(r'data-item-id="([^"]+)"', only)
    assert shown == ["a", "b"] and "Show all posts" in only and "Showing 2 of 2 posts matching your filters" in only
    queue_file.write([listing("solo")])
    assert "1 pending property ad is waiting for a valid ad permit" in page(client)
    queue_file.write([listing("ok", **GOOD), tip("t1")])
    assert "waiting for a valid ad permit" not in page(client)


@pytest.mark.usefixtures("studio_design")
def test_next_up_and_the_overview_skip_a_held_back_ad(client, queue_file):
    queue_file.write([listing("blocked"), tip("t1")])
    queue = page(client)
    assert re.search(r'data-item-id="t1">.*?Next up', queue, re.S) and not re.search(r'data-item-id="blocked">(?:(?!</article>).)*Next up', queue, re.S)
    home = page(client, "/")
    assert 'href="/queue?item=t1"' in home.split('id="next-h">', 1)[1][:800]
    assert re.search(r'href="/queue\?permit=blocked">.*?1 property ad waiting for a valid permit', home, re.S)
    queue_file.write([listing("ok", **GOOD)])
    assert "waiting for a valid permit" not in page(client, "/")


@pytest.mark.usefixtures("studio_design")
def test_with_only_held_back_ads_the_overview_offers_the_way_forward(client, queue_file):
    queue_file.write([listing("blocked")])
    home = page(client, "/")
    assert "Nothing can go out right now." in home and "waiting for a valid permit" in home


def test_post_now_is_not_offered_for_a_held_back_ad_but_is_for_the_rest(client, queue_file):
    queue_file.write([listing("blocked"), listing("ok", **GOOD), tip("t1")])
    assert "/queue/blocked/post-now" not in page(client, "/queue?item=blocked")
    assert 'action="/queue/ok/post-now"' in page(client, "/queue?item=ok") and 'action="/queue/t1/post-now"' in page(client, "/queue?item=t1")
    assert 'action="/queue/blocked/preview"' in page(client, "/queue?item=blocked")           # previewing is still fine
    store.set_setting("permit_rule", "warn")
    assert 'action="/queue/blocked/post-now"' in page(client, "/queue?item=blocked")           # warn: allowed, so offered


def test_post_now_on_a_held_back_ad_explains_and_posts_nothing(client, queue_file):
    queue_file.write([listing("blocked")])
    post(client, "/queue/blocked/post-now")
    message = notices(client.get("/queue"))[0]
    assert "can't be posted" in message and "No ad permit number." in message and "permit rule in Settings" in message
    assert queue_file.read()[0]["status"] == "pending" and "attempts" not in queue_file.read()[0]


def test_the_whatsapp_share_page_mentions_the_permit_problem(client, queue_file, isolated_project):
    from PIL import Image

    import config
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for item_id in ("blocked", "ok"):
        Image.new("RGB", (8, 8)).save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")
    copy = {"headline": "H", "body": "b", "caption": "C", "caption_ar": "", "hashtags": ["x"]}
    queue_file.write([listing("blocked", copy_override=copy)])
    html = page(client, "/whatsapp/send/blocked")
    assert "No ad permit number." in html and "Automatic sending skips ads without a valid permit" in html
    queue_file.write([listing("ok", copy_override=copy, **GOOD)])
    ok = page(client, "/whatsapp/send/ok")
    assert "Automatic sending skips" not in ok and "Ad permit no. AJ-1234" in htmllib.unescape(ok)


# ---------------------------------------------------------------- the rule in Settings

def test_settings_offers_the_three_rules_with_the_safe_one_chosen(client, queue_file):
    queue_file.write([])
    html = page(client, "/settings")
    section = html.split('id="permits-heading"', 1)[1].split("</section>", 1)[0]
    assert "Don&#39;t post property ads without a valid permit" in section and "Warn me, but post anyway" in section
    assert re.search(r'name="rule" value="require" checked', section) and 'name="rule" value="warn" checked' not in section
    assert re.search(r'name="print" value="yes" checked', section)
    assert 'href="https://www.ajman.ae/en/servicecatalog/services/3221" target="_blank" rel="noopener noreferrer"' in section
    assert "for you to confirm with Ajman" in section                            # we don't claim what the rule requires


def test_changing_the_rule_and_printing(client, queue_file):
    queue_file.write([])
    assert client.post("/settings/permits", data={"rule": "off"}).status_code == 403
    post(client, "/settings/permits", rule="warn", print="no")
    assert permits.rule() == "warn" and permits.print_on_ads() is False
    assert "Saved: warn me, but post anyway." in notices(client.get("/settings"))[0]
    section = page(client, "/settings").split('id="permits-heading"', 1)[1]
    assert re.search(r'name="rule" value="warn" checked', section) and re.search(r'name="print" value="no" checked', section)
    post(client, "/settings/permits", rule="require")
    assert permits.rule() == "require" and permits.print_on_ads() is True                # print defaults back to yes when not "no"


def test_a_made_up_rule_is_refused_and_changes_nothing(client, queue_file):
    queue_file.write([])
    store.set_setting("permit_rule", "warn")
    post(client, "/settings/permits", rule="allow-everything")
    assert permits.rule() == "warn" and "Choose one of the options" in notices(client.get("/settings"))[0]


def test_switching_to_warn_or_off_releases_the_banner_and_the_badges(client, queue_file):
    queue_file.write([listing("a")])
    assert "waiting for a valid ad permit" in page(client)
    post(client, "/settings/permits", rule="warn", print="yes")
    html = page(client)
    assert "waiting for a valid ad permit" not in html and "No permit<" in html          # still flagged, no longer held
    assert "It won&#39;t be posted" not in page(client, "/queue?item=a")
    post(client, "/settings/permits", rule="off", print="yes")
    assert "No permit<" not in page(client)


def test_a_hand_edited_settings_file_cannot_crash_the_queue(client, queue_file):
    queue_file.write([listing("a"), tip("t1")])
    store.set_setting("permit_rule", ["off"])
    store.set_setting("poster_style", {"x": 1})
    assert client.get("/queue").status_code == 200 and client.get("/settings").status_code == 200
    assert client.get("/").status_code == 200
