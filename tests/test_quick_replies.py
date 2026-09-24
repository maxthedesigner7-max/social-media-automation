"""Quick replies: ready-made English and Arabic answers on a lead's page and in the Facebook inbox, filled in with the
person's name and the listing they asked about. A person sends them; nothing here does."""
import html as htmllib
import json
import re
from urllib.parse import unquote

import pytest

import config
import dashboard_app
import fb_inbox
import leads
import replies
import store

LISTING = {"id": "l-1", "type": "listing", "status": "pending", "title": "Studio apartment in Ajman",
           "price": "AED 22,000/year", "location": "Al Nuaimiya, Ajman", "bedrooms": 1, "bathrooms": 1,
           "highlights": ["Parking", "Pool"]}


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path):
    return client.get(path).get_data(as_text=True)


def keys(found):
    return [o["key"] for o in found]


# ---------------------------------------------------------------- the replies

def test_every_reply_comes_in_both_languages_with_the_persons_first_name():
    found = replies.options("Ahmed Ali")
    assert keys(found) == ["first", "viewing", "documents", "follow_up", "taken"]      # no listing: no listing reply
    assert found[0]["en"].startswith("Hello Ahmed, thank you for contacting Swiss Properties.")
    assert found[0]["ar"].startswith("مرحبًا Ahmed، شكرًا لتواصلك مع Swiss Properties.")
    assert "the property" in found[1]["en"] and "العقار" in found[1]["ar"]


def test_a_nameless_enquiry_is_greeted_without_a_made_up_name():
    for name in ("", None, "Someone", "Facebook user"):
        assert replies.options(name)[0]["en"].startswith("Hello, thank you"), name


def test_a_listing_enquiry_gets_its_facts_and_only_the_ones_it_has():
    found = {o["key"]: o for o in replies.options("Sara", LISTING)}
    assert found["listing"]["en"] == ("Hello Sara, thank you for your interest in “Studio apartment in Ajman”."
                                      "\n\nPrice: AED 22,000/year\nLocation: Al Nuaimiya, Ajman\n1 bedroom, 1 bathroom\n"
                                      "Highlights: Parking, Pool\n\nWould you like to see it? Tell me which day suits you.")
    assert "«Studio apartment in Ajman»" in found["listing"]["ar"] and "السعر: AED 22,000/year" in found["listing"]["ar"]
    bare = {o["key"]: o for o in replies.options("Sara", {"type": "listing", "title": "Villa", "price": "AED 1"})}
    assert "Price: AED 1" in bare["listing"]["en"] and "Location" not in bare["listing"]["en"]
    assert "bedroom" not in bare["listing"]["en"] and "Highlights" not in bare["listing"]["en"]
    assert "options in Al Nuaimiya, Ajman" in found["taken"]["en"] and "options in Ajman" in bare["taken"]["en"]


def test_the_whatsapp_link_opens_a_chat_with_the_text_ready():
    assert replies.whatsapp_link("+971 55 123 4567", "Hi & bye?") == "https://wa.me/971551234567?text=Hi%20%26%20bye%3F"
    assert replies.whatsapp_link("+971551234567") == "https://wa.me/971551234567"


# ---------------------------------------------------------------- a lead's page

def panel(html):
    return re.search(r'<section class="panel" aria-labelledby="replies-h">.*?</section>', html, re.S).group(0)


def test_the_lead_page_offers_replies_in_the_leads_language_ready_for_whatsapp(client, queue_file):
    queue_file.write([LISTING])
    lead = leads.add_lead({"name": "Fatima Noor", "phone": "0551234567", "language": "ar", "post_id": "l-1"})
    html = panel(page(client, f"/leads/{lead['id']}"))
    assert 'value="ar" data-reply-lang checked' in html and 'name="reply-pick-lead" value="listing"' in html
    textarea = htmllib.unescape(re.search(r'<textarea id="reply-text-lead"[^>]*lang="ar"[^>]*>(.*?)</textarea>', html,
                                          re.S).group(1))
    assert textarea.startswith("مرحبًا Fatima، شكرًا لتواصلك")                   # the first reply, in Arabic
    link = htmllib.unescape(re.search(r'<a class="btn btn-sm btn-ink" href="([^"]+)"[^>]*data-reply-open', html).group(1))
    assert link.startswith("https://wa.me/971551234567?text=") and unquote(link.split("text=")[1]) == textarea
    assert 'data-en="Hello Fatima, thank you for your interest in' in htmllib.unescape(html)
    assert f'action="/leads/{lead["id"]}/note"' in html and 'name="kind" value="whatsapp"' in html


def test_without_a_phone_the_reply_can_still_be_copied(client, queue_file):
    queue_file.write([])
    lead = leads.add_lead({"name": "Omar", "email": "omar@example.com"})
    html = panel(page(client, f"/leads/{lead['id']}"))
    assert "data-reply-open" not in html and 'data-copy="reply-text-lead"' in html
    assert 'value="en" data-reply-lang checked' in html and 'value="listing"' not in html


def test_logging_a_reply_as_sent_counts_as_being_in_touch(client, queue_file):
    queue_file.write([])
    lead = leads.add_lead({"name": "Omar", "phone": "0551234567"})
    client.get("/")
    with client.session_transaction() as s:
        token = s["csrf"]
    client.post(f"/leads/{lead['id']}/note", data={"csrf_token": token, "kind": "whatsapp",
                                                  "text": "Sent on WhatsApp:\nHello Omar"})
    saved = leads.get(lead["id"])
    assert saved["stage"] == "contacted"                       # a WhatsApp message counts as being in touch
    assert any(e["kind"] == "whatsapp" and e["text"].startswith("Sent on WhatsApp") for e in saved["history"])


# ---------------------------------------------------------------- the Facebook inbox

def seed_inbox(items):
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    store.atomic_write(config.FB_INBOX_PATH, json.dumps({"items": items, "last_delivery_at": store.now_iso()}))


def inbox_item(item_id, kind, **extra):
    return {"id": item_id, "kind": kind, "ext_id": f"{item_id}_1" if kind != "comment" else "111_222",
            "from_id": "9", "from_name": "Ahmed Ali", "text": "Is it available?", "fb_post_id": "", "post_item": "",
            "at": store.now_iso(), "received_at": store.now_iso(), "status": "new", **extra}


def card(html, name):
    return re.search(rf'<li class="inbox-item"[^>]*>(?:(?!</li>).)*?{re.escape(name)}.*?</li>', html, re.S).group(0)


def test_a_lead_form_with_a_phone_can_be_answered_on_whatsapp(client, queue_file):
    queue_file.write([LISTING])
    seed_inbox([inbox_item("f00000001", "leadform", from_name="Fatima", text="", needs_details=False, post_item="l-1",
                           fields={"full_name": "Fatima", "phone_number": "0551234567"})])
    html = card(page(client, "/leads/inbox"), "Fatima")
    assert '<details class="inbox-reply">' in html and "Quick reply<span class=\"sr-only\"> to Fatima" in html
    assert 'href="https://wa.me/971551234567?text=Hello%20Fatima' in html and 'value="listing"' in html
    assert "Log it as sent" not in html                                  # not a lead yet: nothing to log it on


def test_a_comment_is_answered_on_facebook_in_the_language_it_was_written_in(client, queue_file):
    queue_file.write([])
    seed_inbox([inbox_item("f00000002", "comment", from_name="Layla", text="كم السعر؟")])
    assert len(fb_inbox.load()) == 1
    html = card(page(client, "/leads/inbox"), "Layla")
    assert "data-reply-open" not in html and 'href="https://www.facebook.com/111_222"' in html
    assert "Reply on Facebook" in html and 'value="ar" data-reply-lang checked' in html
    assert "مرحبًا Layla" in htmllib.unescape(html)


def test_a_phone_that_cannot_be_read_just_leaves_out_whatsapp(client, queue_file):
    queue_file.write([])
    seed_inbox([inbox_item("f00000003", "leadform", from_name="Sam", text="", needs_details=False,
                           fields={"full_name": "Sam", "phone_number": "call me after 5"})])
    html = page(client, "/leads/inbox")
    assert "data-reply-open" not in card(html, "Sam") and 'data-copy="reply-text-f00000003"' in html


def test_the_script_fills_and_links_the_reply():
    js = open(f"{dashboard_app.app.static_folder}/js/app.js").read()
    for hook in ("[data-replies]", "data-reply-lang", "data-reply-pick", "https://wa.me/", "encodeURIComponent"):
        assert hook in js, hook
