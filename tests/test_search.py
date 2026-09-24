"""One search over posts, leads, the Facebook inbox, WhatsApp groups and the dashboard's pages."""
import html as htmllib
import json
import re

import pytest

import config
import dashboard_app
import leads
import search
import store
import whatsapp


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, q):
    return client.get("/search", query_string={"q": q}).get_data(as_text=True)


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html))).strip()


def group(html, key):
    found = re.search(rf'<section class="panel search-group" aria-labelledby="sg-{key}">.*?</section>', html, re.S)
    return found.group(0) if found else ""


LABELS = {"types": {"tip": "Tip", "listing": "Listing"}, "sources": leads.SOURCES, "stages": leads.STAGES,
          "kinds": {"comment": "Comment", "message": "Message", "leadform": "Lead form"}}


def run(q, **data):
    return search.run(q, **{"queue": [], "leads": [], "inbox": [], "groups": [], **data}, labels=LABELS)


# ---------------------------------------------------------------- matching

def test_case_arabic_diacritics_and_letter_variants_do_not_matter():
    assert search.normalize("  أحمَد   ALI ") == "احمد ali"
    assert search.normalize("فاطمة") == search.normalize("فاطمه") and search.normalize("مصطفى") == "مصطفي"


def test_every_word_has_to_match_somewhere():
    queue = [{"id": "l-1", "type": "listing", "status": "pending", "title": "Studio", "location": "Al Nuaimiya, Ajman"},
             {"id": "l-2", "type": "listing", "status": "pending", "title": "Studio", "location": "Sharjah"}]
    found = run("studio ajman", queue=queue)
    assert [r["args"]["item"] for r in found["groups"][0]["results"]] == ["l-1"]


@pytest.mark.parametrize("typed", ["0551234567", "+971551234567", "971 55", "551234567", "055-123-4567",
                                   "055 123 4567", "+971 55 123 4567", "(055) 123-4567"])
def test_a_phone_number_is_found_however_it_was_typed(typed):
    lead = {"id": "l1", "name": "Omar", "phone": "+971551234567", "stage": "new", "source": "call"}
    assert run(typed, leads=[lead])["total"] == 1, typed


def test_english_words_match_from_their_start_and_arabic_ones_anywhere():
    queue = [{"id": "a", "type": "tip", "status": "pending", "topic": "Renting in Ajman"},
             {"id": "b", "type": "tip", "status": "pending", "topic": "The difference between agents"},
             {"id": "c", "type": "tip", "status": "pending", "topic": "نصائح العقار"}]
    assert [r["args"]["item"] for r in run("rent", queue=queue)["groups"][0]["results"]] == ["a"]
    assert [r["args"]["item"] for r in run("عقار", queue=queue)["groups"][0]["results"]] == ["c"]
    assert [t for t, hit in search.snippet("Different rent, renting", ["rent"]) if hit] == ["rent", "rent"]


def test_a_few_digits_are_not_a_phone_number():
    lead = {"id": "l1", "name": "Omar", "phone": "+971551234567", "stage": "new", "source": "call"}
    assert run("71", leads=[lead])["total"] == 0


def test_a_query_that_is_too_short_is_not_run():
    assert run("a") == {"words": ["a"], "groups": [], "total": 0, "too_short": True}


def test_results_come_in_groups_in_a_fixed_order_and_a_long_list_is_cut():
    queue = [{"id": f"t{n}", "type": "tip", "status": "pending", "topic": f"Rent tip {n}"} for n in range(25)]
    found = run("rent", queue=queue, groups=[{"id": "g1", "name": "Rent seekers"}],
                leads=[{"id": "x1", "name": "Sara", "details": "wants to rent", "stage": "new", "source": "call"}])
    assert [g["key"] for g in found["groups"]] == ["posts", "leads", "groups"]
    posts = found["groups"][0]
    assert posts["count"] == 25 and len(posts["results"]) == search.PER_GROUP and posts["more"] == 5
    assert found["total"] == 27


def test_the_dashboards_pages_are_found_by_what_is_on_them():
    titles = [r["title"] for g in run("permit")["groups"] for r in g["results"]]
    assert titles == ["Posting rules"]
    assert [r["title"] for r in run("dark theme")["groups"][0]["results"]] == ["Brand & display"]


def test_the_quoted_text_marks_what_matched():
    pieces = search.snippet("Many landlords use the two terms, but the roles differ", ["roles", "many"])
    assert [t for t, hit in pieces if hit] == ["Many", "roles"]
    long = "x " * 200 + "the word we want" + " y" * 200
    shown = "".join(t for t, _ in search.snippet(long, ["want"]))
    assert shown.startswith("…") and shown.endswith("…") and "want" in shown and len(shown) < 160


# ---------------------------------------------------------------- the page

def test_the_header_box_searches_everything(client, queue_file):
    queue_file.write([])
    html = client.get("/").get_data(as_text=True)
    header = html.split("<header", 1)[1].split("</header>", 1)[0]
    assert 'action="/search"' in header and 'aria-label="Search the dashboard"' in header
    assert 'placeholder="Search everything"' in header


def test_the_page_lists_what_it_found_with_links_to_each(client, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "Ajman rent guide",
                       "copy_override": {"headline": "Renting in Ajman", "caption": "All about renting in Ajman."}}])
    lead = leads.add_lead({"name": "Fatima Noor", "phone": "0551234567", "details": "Studio in Ajman please"})
    config.FB_INBOX_PATH.parent.mkdir(parents=True, exist_ok=True)
    store.atomic_write(config.FB_INBOX_PATH, json.dumps({"items": [
        {"id": "f00000001", "kind": "comment", "ext_id": "1_2", "from_id": "9", "from_name": "Layla",
         "text": "Anything in Ajman?", "fb_post_id": "", "post_item": "", "at": store.now_iso(),
         "received_at": store.now_iso(), "status": "new"}], "last_delivery_at": store.now_iso()}))
    whatsapp.add_group("Ajman tenants", notes="Weekly posts")
    html = page(client, "ajman")
    assert '4 results for &ldquo;<span dir="auto">ajman</span>&rdquo;.' in html      # a post, a lead, a comment, a group
    assert 'href="/queue?item=tip-1"' in group(html, "posts") and "<mark>Ajman</mark>" in group(html, "posts")
    assert f'href="/leads/{lead["id"]}"' in group(html, "leads")
    assert 'href="/leads/inbox?status=new#inbox-f00000001"' in group(html, "inbox")
    assert 'href="/whatsapp#groups"' in group(html, "groups")
    assert '<input id="search-q" type="search" name="q" value="ajman"' in html and "data-search" in html


def test_an_arabic_name_is_found_without_its_diacritics(client, queue_file):
    queue_file.write([])
    lead = leads.add_lead({"name": "أحمَد علي"})
    assert f'href="/leads/{lead["id"]}"' in group(page(client, "احمد"), "leads")


def test_many_results_link_to_the_full_list(client, queue_file):
    queue_file.write([{"id": f"t{n}", "type": "tip", "status": "pending", "topic": f"Deposit tip {n}"} for n in range(22)])
    assert 'href="/queue?q=deposit">All 22 in the Queue</a>' in group(page(client, "deposit"), "posts")


def test_nothing_found_and_too_short_say_so(client, queue_file):
    queue_file.write([])
    assert "Nothing matches" in text(page(client, "zzzz-nothing"))
    assert "Type at least 2 letters." in text(page(client, "a"))
    empty = client.get("/search").get_data(as_text=True)
    assert 'class="result-line"' not in empty and "search-group" not in empty         # nothing asked, nothing said
    assert "autofocus" in empty


def test_hostile_text_stays_text(client, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "<script>alert(1)</script> rent"}])
    html = page(client, "<script> rent")
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_a_damaged_file_does_not_take_the_search_down(client, queue_file):
    queue_file.write([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "Rent guide"}])
    config.LEADS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LEADS_PATH.write_text("not json")
    response = client.get("/search?q=rent")
    assert response.status_code == 200 and 'href="/queue?item=tip-1"' in response.get_data(as_text=True)
