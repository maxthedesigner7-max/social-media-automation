"""The Facebook inbox in the dashboard: what is shown, what each button does, and that hostile text stays text."""
import html as htmllib
import re

import pytest

import config
import dashboard_app
import facebook_poster
import fb_inbox
import leads
import store

PAGE = "111"
STAMP = 1758500000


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


def page(client, path="/leads/inbox"):
    return client.get(path).get_data(as_text=True)


def notices(response):
    found = re.findall(r'data-notice>.*?<div class="notice-body">(.*?)</div>', response.get_data(as_text=True), re.S)
    return [htmllib.unescape(t) for t in found]


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def comment(comment_id="222_333", sender="9", name="Ahmed Ali", post_id="111_222", body="Is this still available?"):
    return {"field": "feed", "value": {"item": "comment", "verb": "add", "from": {"id": sender, "name": name},
                                       "post_id": post_id, "comment_id": comment_id, "message": body,
                                       "created_time": STAMP}}


def leadgen(lead_id="444455556666"):
    return {"field": "leadgen", "value": {"leadgen_id": lead_id, "created_time": STAMP}}


def message(mid="m1", sender="55", body="Do you have a studio to rent?"):
    return {"sender": {"id": sender}, "timestamp": STAMP * 1000, "message": {"mid": mid, "text": body}}


def arrive(*changes, messaging=()):
    entry = {"id": PAGE, "changes": list(changes), "messaging": list(messaging)}
    return fb_inbox.record(fb_inbox.parse({"object": "page", "entry": [entry]}, PAGE))


def cards(html):
    return re.findall(r'<li class="inbox-item">(.*?)</li>', html, re.S)


# ---------------------------------------------------------------- the connection line

def test_it_says_what_is_missing_when_the_connection_is_not_set_up(client):
    html = page(client)
    assert "Not connected yet." in html and "FB_APP_SECRET and FB_WEBHOOK_VERIFY_TOKEN" in html
    assert "python fb_webhook.py" in html and "Nothing new from Facebook" in html


def test_it_says_when_facebook_last_sent_something_and_what_else_is_needed(client, monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", "topsecretvalue")
    monkeypatch.setattr(config, "FB_WEBHOOK_VERIFY_TOKEN", "anothersecretvalue")
    body = text(page(client))
    assert "configured, but Facebook hasn't sent anything yet." in body
    assert "also need FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN in .env" in body
    arrive(comment())
    monkeypatch.setattr(config, "FB_PAGE_ID", PAGE)
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "tokenvalue")
    body = text(page(client))
    assert "Facebook last sent something just now." in body and "also need" not in body


def test_no_secret_value_ever_appears_on_the_page(client, monkeypatch):
    values = {"FB_APP_SECRET": "topsecretvalue", "FB_WEBHOOK_VERIFY_TOKEN": "anothersecretvalue",
              "FB_PAGE_ACCESS_TOKEN": "tokenvalue123"}
    for name, value in values.items():
        monkeypatch.setattr(config, name, value)
    arrive(comment())
    for path in ("/leads/inbox", "/leads", "/"):
        html = page(client, path)
        assert not any(value in html for value in values.values()), path


# ---------------------------------------------------------------- what is listed

def test_a_comment_shows_who_what_which_post_and_a_link_to_it_on_facebook(client, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "posted", "topic": "Deposit tips"}])
    store.append_log({"timestamp_utc": store.now_iso(), "id": "tip-1", "type": "tip", "fb_post_id": "111_222"})
    arrive(comment())
    (card,) = cards(page(client))
    body = text(card)
    assert "Ahmed Ali" in body and "Comment" in body and "Is this still available?" in body and "Deposit tips" in body
    assert 'href="/queue?item=tip-1"' in card
    assert 'href="https://www.facebook.com/222_333"' in card and 'target="_blank" rel="noopener noreferrer"' in card
    assert "comment by Ahmed Ali, opens in a new tab" in card
    assert re.search(r"\d+ days ago", body)                   # when Facebook says it was written


def test_a_message_without_a_known_name_is_a_facebook_user(client):
    arrive(messaging=[message()])
    (card,) = cards(page(client))
    assert "Facebook user" in card and "Do you have a studio to rent?" in card and "View on Facebook" not in card


def test_a_comment_on_a_post_that_is_no_longer_in_the_queue_says_so(client, queue_file):
    queue_file.write([])
    store.append_log({"timestamp_utc": store.now_iso(), "id": "tip-9", "type": "tip", "fb_post_id": "111_222"})
    arrive(comment())
    assert "tip-9 (removed)" in page(client)


def test_a_lead_form_shows_its_answers_or_offers_to_fetch_them(client, monkeypatch):
    (form,) = arrive(leadgen())
    (card,) = cards(page(client))
    assert "Lead form" in card and "hasn't given this form's answers yet" in card
    assert "Fetch answers" in card and "Add as lead" not in card
    monkeypatch.setattr(facebook_poster, "get_lead", lambda i: {"fields": {
        "full_name": "Fatima Noor", "phone_number": "0551234567", "preferred_area": "Ajman"}})
    fb_inbox.fetch_details(form["id"])
    (card,) = cards(page(client))
    body = text(card)
    assert "Fatima Noor" in body and "Phone number 0551234567" in body and "Preferred area Ajman" in body
    assert "Add as lead" in card and "Fetch answers" not in card


def test_hostile_text_is_shown_as_text_and_never_becomes_a_link(client):
    arrive(comment("222_1", name="<img src=x onerror=alert(1)>", body="<script>alert(1)</script> javascript:alert(2)"),
           comment("abc/../x", sender="10", name="Someone"))
    html = page(client)
    assert "<script>alert(1)</script>" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    links = re.findall(r'href="(https://www\.facebook\.com/[^"]*)"', html)
    assert links == ["https://www.facebook.com/222_1"]        # an id that isn't digits gets no link at all


def test_arabic_text_is_directed_by_its_own_script(client):
    arrive(comment(body="هل الشقة متاحة؟"))
    assert re.search(r'<blockquote class="inbox-text" dir="auto">هل الشقة متاحة؟</blockquote>', page(client))


# ---------------------------------------------------------------- tabs and filters

def test_the_tabs_show_counts_and_switch_between_new_added_and_dismissed(client):
    a, b, c = arrive(comment("1_1"), comment("1_2", sender="10", name="Omar"), comment("1_3", sender="11", name="Sara"))
    fb_inbox.add_as_lead(a["id"])
    fb_inbox.dismiss([b["id"]])
    html = page(client)
    assert re.search(r'aria-current="true">New <span>1</span>', html)
    assert "Added as leads <span>1</span>" in html and "Dismissed <span>1</span>" in html
    assert [text(x).split(" Comment")[0].strip() for x in cards(html)] == ["Sara"]
    assert "Ahmed Ali" in page(client, "/leads/inbox?status=added") and "Omar" in page(client, "/leads/inbox?status=dismissed")
    assert c["from_name"] == "Sara"


def test_the_kind_filter_narrows_the_list_and_junk_falls_back(client):
    arrive(comment("1_1"), leadgen(), messaging=[message()])
    assert len(cards(page(client))) == 3
    assert len(cards(page(client, "/leads/inbox?kind=message"))) == 1
    assert len(cards(page(client, "/leads/inbox?kind=leadform"))) == 1
    assert len(cards(page(client, "/leads/inbox?kind=<script>&status=nonsense"))) == 3


def test_an_added_item_links_to_its_lead_and_says_so_if_the_lead_was_deleted(client):
    (item,) = arrive(comment())
    lead, _ = fb_inbox.add_as_lead(item["id"])
    html = page(client, "/leads/inbox?status=added")
    assert f'href="/leads/{lead["id"]}"' in html and "Open lead" in html and "Add as lead" not in html
    leads.delete_lead(lead["id"])
    assert "The lead was deleted." in page(client, "/leads/inbox?status=added")


def test_a_dismissed_item_can_be_put_back(client):
    (item,) = arrive(comment())
    fb_inbox.dismiss([item["id"]])
    html = page(client, "/leads/inbox?status=dismissed")
    assert "Put back" in html and "Add as lead" not in html


def test_only_the_newest_hundred_are_listed(client):
    arrive(*[comment(f"1_{n}", sender=str(1000 + n)) for n in range(130)])
    html = page(client)
    assert len(cards(html)) == dashboard_app.inbox_pages.INBOX_LIMIT and "Showing the newest 100 of 130." in html


@pytest.mark.usefixtures("studio_design")
def test_the_page_belongs_to_leads_in_the_sidebar(client):
    current = re.findall(r'<a class="nav"[^>]*aria-current="page"[^>]*>.*?<span>(.*?)</span>', page(client), re.S)
    assert current == ["Leads"]


# ---------------------------------------------------------------- the buttons

def test_add_as_lead_makes_the_lead_and_returns_to_the_same_tab(client):
    (item,) = arrive(comment())
    response = post(client, f"/leads/inbox/{item['id']}/add", status="new", kind="comment")
    assert response.status_code == 302 and response.headers["Location"].endswith("/leads/inbox?kind=comment")
    assert notices(client.get("/leads/inbox")) == ["Added Ahmed Ali as a lead."]
    (lead,) = leads.load()
    assert lead["name"] == "Ahmed Ali" and lead["source"] == "facebook_post"


def test_adding_someone_who_is_already_a_lead_says_the_note_went_on_their_history(client):
    first, second = arrive(comment("1_1", body="Price?"), comment("1_2", body="Furnished?"))
    post(client, f"/leads/inbox/{first['id']}/add")
    post(client, f"/leads/inbox/{second['id']}/add")
    assert "already one of your leads, so this was added to their history instead" in notices(client.get("/leads/inbox"))[-1]
    assert len(leads.load()) == 1


def test_a_lead_form_that_cannot_be_added_yet_says_why(client):
    (form,) = arrive(leadgen())
    post(client, f"/leads/inbox/{form['id']}/add")
    assert "answers haven't been fetched yet" in notices(client.get("/leads/inbox"))[0] and leads.load() == []


def test_dismiss_and_put_back(client):
    (item,) = arrive(comment())
    response = post(client, f"/leads/inbox/{item['id']}/dismiss", status="new", kind="")
    assert response.headers["Location"].endswith("/leads/inbox") and fb_inbox.load()[0]["status"] == "dismissed"
    assert "Dismissed. It stays under Dismissed" in notices(client.get("/leads/inbox"))[0]
    post(client, f"/leads/inbox/{item['id']}/dismiss")
    assert "already handled" in notices(client.get("/leads/inbox"))[0]
    response = post(client, f"/leads/inbox/{item['id']}/reopen", status="dismissed")
    assert response.headers["Location"].endswith("/leads/inbox?status=dismissed") and fb_inbox.load()[0]["status"] == "new"
    post(client, f"/leads/inbox/{item['id']}/reopen")
    assert "Only dismissed items" in notices(client.get("/leads/inbox"))[-1]


def test_fetch_answers_works_and_says_why_when_it_cannot(client, monkeypatch):
    (form,) = arrive(leadgen())
    real = facebook_poster.get_lead
    monkeypatch.setattr(facebook_poster, "get_lead", real)          # no token here: a clear message, not a crash
    post(client, f"/leads/inbox/{form['id']}/fetch")
    assert "Missing required environment variable" in notices(client.get("/leads/inbox"))[0]
    monkeypatch.setattr(facebook_poster, "get_lead", lambda i: {"fields": {"full_name": "Fatima Noor"}})
    post(client, f"/leads/inbox/{form['id']}/fetch")
    assert notices(client.get("/leads/inbox"))[0] == "Got the answers from Fatima Noor."
    assert fb_inbox.load()[0]["needs_details"] is False


def test_dismiss_all_new_comments_leaves_the_rest(client):
    arrive(comment("1_1"), comment("1_2", sender="10"), leadgen(), messaging=[message()])
    html = page(client)
    assert "Dismiss all 2 new comments" in text(html) and 'data-confirm="Dismiss all 2 new comments?' in html
    post(client, "/leads/inbox/dismiss-comments")
    assert notices(client.get("/leads/inbox"))[0].startswith("Dismissed 2 new comments.")
    assert {i["kind"] for i in fb_inbox.load() if i["status"] == "new"} == {"leadform", "message"}
    assert "Dismiss all" not in page(client)
    post(client, "/leads/inbox/dismiss-comments")
    assert notices(client.get("/leads/inbox"))[0] == "There were no new comments."


def test_the_buttons_name_the_person_for_a_screen_reader(client):
    arrive(comment())
    html = page(client)
    assert 'aria-label="Add Ahmed Ali as a lead"' in html and 'aria-label="Dismiss Ahmed Ali"' in html


def test_an_item_that_has_gone_is_reported_not_a_crash(client):
    for action in ("add", "fetch"):
        assert post(client, f"/leads/inbox/f0000000a/{action}").status_code == 302
        assert "no longer in the inbox" in notices(client.get("/leads/inbox"))[0]
    post(client, "/leads/inbox/f0000000a/reopen")
    assert "no longer in the inbox" in notices(client.get("/leads/inbox"))[0]


@pytest.mark.parametrize("bad", ["x", "f123", "fzzzzzzzz", "f0000000a1", "..%2F..", "F0000000A"])
def test_an_id_that_is_not_shaped_like_one_is_a_404(client, bad):
    for action in ("add", "dismiss", "reopen", "fetch"):
        assert post(client, f"/leads/inbox/{bad}/{action}").status_code == 404


def test_every_button_needs_the_csrf_token_and_a_same_origin_request(client):
    (item,) = arrive(comment())
    urls = [f"/leads/inbox/{item['id']}/{a}" for a in ("add", "dismiss", "reopen", "fetch")] + [
        "/leads/inbox/dismiss-comments"]
    for url in urls:
        assert client.post(url).status_code == 403, url
        assert client.post(url, headers={"Origin": "http://evil.example"},
                           data={"csrf_token": csrf(client)}).status_code == 403, url
    assert fb_inbox.load()[0]["status"] == "new" and leads.load() == []


# ---------------------------------------------------------------- around the app

@pytest.mark.usefixtures("studio_design")
def test_the_leads_page_and_overview_point_at_what_is_waiting(client):
    assert "Facebook inbox</a>" in page(client, "/leads") and "new from Facebook" not in page(client, "/leads")
    arrive(comment(), leadgen())
    html = page(client, "/leads")
    assert "Facebook inbox (2)" in text(html) and "2 new from Facebook</strong>" in html and "are waiting" in html
    overview = page(client, "/")
    assert re.search(r'href="/leads/inbox"><span class="attn-icon">.*?2 new from Facebook to look at', overview, re.S)


def test_a_single_waiting_item_reads_in_the_singular(client):
    arrive(comment())
    assert "1 new from Facebook</strong> (comments, messages or lead forms) is waiting" in page(client, "/leads")


@pytest.mark.usefixtures("studio_design")
def test_the_leads_count_in_the_sidebar_includes_what_is_waiting_in_the_inbox(client):
    def leads_count(html):
        found = re.search(r'<span>Leads</span><span class="count">(\d+)', html)
        return int(found.group(1)) if found else 0
    assert leads_count(page(client, "/")) == 0
    arrive(comment("1_1"), comment("1_2", sender="10"))
    assert leads_count(page(client, "/")) == 2
    leads.add_lead({"name": "New person"})                       # a new lead also needs attention
    assert leads_count(page(client, "/")) == 3
    fb_inbox.dismiss_new_comments()
    assert leads_count(page(client, "/")) == 1


def test_a_damaged_inbox_file_does_not_take_the_other_pages_down(client):
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.FB_INBOX_PATH.write_text("not json", encoding="utf-8")
    for path in ("/", "/leads", "/queue", "/history"):
        assert client.get(path).status_code == 200, path
    response = client.get("/leads/inbox")
    assert response.status_code == 500 and "not valid JSON" in response.get_data(as_text=True)
