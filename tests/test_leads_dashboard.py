"""The Leads pages: board and list, adding and importing, the lead page and its actions, export and attribution."""
import csv
import html as htmllib
import io
import re
from datetime import timedelta

import pytest

import config
import dashboard_app
import leads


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


def page(client, path="/leads"):
    return client.get(path).get_data(as_text=True)


def days(n):
    return (leads.today() + timedelta(days=n)).isoformat()


def add(name="Ahmed", **extra):
    return leads.add_lead({"name": name, **extra})


def posts(queue_file, *items):
    queue_file.write([{"id": i, "type": "tip", "status": "posted", "topic": f"Post {i}"} for i in items])


# ---------------------------------------------------------------- the shell

@pytest.mark.usefixtures("studio_design")
def test_the_sidebar_and_overview_count_what_needs_handling(client, queue_file):
    queue_file.write([])
    html = page(client, "/")
    assert re.search(r'<a class="nav" href="/leads" title="Leads"><svg[^>]*>.*?</svg><span>Leads</span></a>', html, re.S)
    assert "waiting for a first reply" not in html and "follow-up" not in html    # no leads yet: no attention rows
    add("Fresh")                                                       # new and unanswered
    add("Later", follow_up=days(5))
    contacted = add("Due")
    leads.set_stage(contacted["id"], "contacted")
    leads.set_follow_up(contacted["id"], days(0))
    html = page(client, "/")
    assert re.search(r'<span>Leads</span><span class="count">3<span class="sr-only"> to handle</span></span>', html)
    assert re.search(r'href="/leads\?filter=attention">.*?2 new leads waiting for a first reply', html, re.S)
    assert re.search(r'href="/leads\?filter=due">.*?1 follow-up due', html, re.S)


def test_a_damaged_leads_file_shows_a_clear_page_and_does_not_break_the_others(client, queue_file):
    queue_file.write([])
    config.LEADS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LEADS_PATH.write_text("{oops")
    response = client.get("/leads")
    assert response.status_code == 500 and "Leads problem" in response.get_data(as_text=True)
    assert "not valid JSON" in response.get_data(as_text=True)
    other = client.get("/queue")
    assert other.status_code == 200 and 'class="count"' not in page(client, "/history")  # sidebar count falls back to none


# ---------------------------------------------------------------- the board

def test_an_empty_page_explains_what_a_lead_is_and_offers_the_first_steps(client, queue_file):
    queue_file.write([])
    html = page(client)
    assert "No leads yet" in html and "Add your first lead" in html and "Import a CSV" in html
    assert "Pipeline board" not in html


def test_the_board_shows_each_lead_in_its_stage_with_what_matters(client, queue_file):
    posts(queue_file, "tip-1")
    add("Fresh Lead", phone="055 187 2442", source="portal", interest="buy", details="3BR with a sea view", post_id="tip-1")
    talked = add("Talked To", follow_up=days(-2))
    leads.set_stage(talked["id"], "contacted")
    leads.set_stage(add("Closed Won")["id"], "won")
    html = page(client)
    columns = {m.group(1): m.group(2) for m in re.finditer(r'<section class="board-col" aria-labelledby="col-(\w+)">(.*?)</section>', html, re.S)}
    assert list(columns) == ["new", "contacted", "viewing", "negotiating"]           # closed leads are not on the board
    assert "Fresh Lead" in columns["new"] and "Talked To" in columns["contacted"]
    assert "Closed Won" not in html.split('aria-label="Pipeline board"', 1)[1].split('id="src-h"', 1)[0]
    card = columns["new"]
    assert "Wants to buy" in card and "3BR with a sea view" in card and "Property portal" in card and "Post tip-1" in card
    assert "+971551872442" in card
    assert re.search(r'href="https://wa\.me/971551872442\?text=[^"]+" target="_blank" rel="noopener noreferrer"', card)
    assert 'name="next" value="leads"' in card and "move Fresh Lead to Contacted" in card
    late = columns["contacted"]
    assert 'lead-card is-due' in late and "Overdue by 2 days" in late
    assert 'aria-labelledby="col-new"' in html and '<span class="badge">1</span>' in columns["new"]


def test_the_board_limits_a_long_column_and_points_to_the_list(client, queue_file, monkeypatch):
    queue_file.write([])
    monkeypatch.setattr(dashboard_app.leads_pages, "BOARD_COLUMN_LIMIT", 3)
    for n in range(5):
        add(f"Lead {n}")
    html = page(client)
    assert html.count('class="lead-card') == 3 and "See all 5 in the list" in html and "stage=new" in html


def test_a_card_moves_to_the_next_stage_and_returns_to_the_board(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed")
    assert client.post(f"/leads/{saved['id']}/advance", data={"next": "leads"}).status_code == 403
    response = post(client, f"/leads/{saved['id']}/advance", next="leads")
    assert response.status_code == 302 and response.headers["Location"].endswith("/leads")
    assert leads.get(saved["id"])["stage"] == "contacted" and "moved to contacted" in notices(client.get("/leads"))[0]
    response = post(client, f"/leads/{saved['id']}/advance")                             # from the lead page: stays there
    assert response.headers["Location"].endswith(f"/leads/{saved['id']}") and leads.get(saved["id"])["stage"] == "viewing"


def test_a_closed_lead_cannot_be_advanced(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed")
    leads.set_stage(saved["id"], "won")
    post(client, f"/leads/{saved['id']}/advance")
    assert "already closed" in notices(client.get(f"/leads/{saved['id']}"))[0]


# ---------------------------------------------------------------- the list, filters and attribution

def test_the_list_filters_by_search_source_stage_and_the_tiles(client, queue_file):
    queue_file.write([])
    add("Ahmed Ali", phone="0551872442", source="portal", details="2BR Al Rashidiya")
    fatima = add("Fatima", source="facebook_post", follow_up=days(-1))
    leads.set_stage(fatima["id"], "contacted")
    won = add("Omar", source="portal")
    leads.set_stage(won["id"], "won")
    lost = add("Sara")
    leads.set_stage(lost["id"], "lost", "No response")

    def names(path):
        html = page(client, path)
        return re.findall(r'<td class="cap-cell"><a href="/leads/\w+"><strong>(.*?)</strong>', html)

    assert names("/leads?view=list") == ["Fatima", "Sara", "Omar", "Ahmed Ali"]            # due follow-up first, then newest
    assert names("/leads?q=rashidiya") == ["Ahmed Ali"] and names("/leads?q=055 187") == ["Ahmed Ali"]
    assert set(names("/leads?source=portal")) == {"Ahmed Ali", "Omar"}
    assert names("/leads?stage=contacted") == ["Fatima"]
    assert set(names("/leads?filter=attention")) == {"Ahmed Ali", "Fatima"}               # new + due; closed ones never
    assert names("/leads?filter=due") == ["Fatima"]
    assert names("/leads?filter=won") == ["Omar"] and names("/leads?filter=lost") == ["Sara"]
    assert names("/leads?q=nobody") == [] and "No leads match" in page(client, "/leads?q=nobody")
    junk = page(client, "/leads?source=nonsense&stage=nonsense&filter=nonsense&post=../x")
    assert 'aria-label="Pipeline board"' in junk and "matching your filters" not in junk      # bad filters are ignored
    assert "Showing 1 of 1 lead matching your filters" in page(client, "/leads?filter=won")


def test_the_list_pages(client, queue_file, monkeypatch):
    queue_file.write([])
    monkeypatch.setattr(dashboard_app.leads_pages, "LEADS_PAGE_SIZE", 2)
    for n in range(5):
        add(f"Lead {n}")
    html = page(client, "/leads?view=list")
    assert "Page 1 of 3" in html and "Showing 2 of 5 leads" in html and 'href="/leads?view=list&amp;page=2"' in html
    assert "Page 3 of 3" in page(client, "/leads?view=list&page=99")          # a page past the end lands on the last


def test_where_leads_come_from_and_which_posts_bring_them(client, queue_file):
    posts(queue_file, "tip-1", "tip-2")
    add("A", source="facebook_post", post_id="tip-1")
    add("B", source="facebook_post", post_id="tip-1")
    won = add("C", source="portal", post_id="tip-2")
    leads.set_stage(won["id"], "won")
    add("D", source="portal", post_id="gone-9")
    html = page(client)
    sources = html.split('id="src-h"', 1)[1].split("</section>", 1)[0]
    assert sources.index("Facebook post") < sources.index("Property portal")
    assert re.search(r"Facebook post</a>.*?<span class=\"bar-num\">2</span>", sources, re.S) and "(1 won)" in sources
    top = html.split('id="posts-h"', 1)[1].split("</section>", 1)[0]
    assert top.index("Post tip-1") < top.index("Post tip-2") and "2 leads" in top and "(1 won)" in top
    assert "gone-9 (removed)" in top and 'href="/leads?post=tip-1"' in top


def test_filtering_by_post_says_which_post_and_offers_to_show_all(client, queue_file):
    posts(queue_file, "tip-1")
    add("From post", post_id="tip-1")
    add("Other")
    html = page(client, "/leads?post=tip-1")
    assert "From post" in html and "Other</strong>" not in html
    assert "Showing leads from the post <strong>Post tip-1</strong>" in html and "Show all" in html


def test_the_queue_inspector_shows_leads_from_a_post(client, queue_file):
    posts(queue_file, "tip-1", "tip-2")
    add("A", post_id="tip-1")
    add("B", post_id="tip-1")
    html = page(client, "/queue?item=tip-1")
    assert 'href="/leads?post=tip-1"' in html and "2 leads" in html and 'href="/leads/new?post=tip-1"' in html
    assert "0 leads" not in page(client, "/queue?item=tip-2") and 'href="/leads/new?post=tip-2"' in page(client, "/queue?item=tip-2")


# ---------------------------------------------------------------- the stat cards

def text(html):
    return re.sub(r"\s+", " ", html)


def test_the_stat_cards_show_the_pipeline_and_win_rate_and_a_way_back(client, queue_file):
    ahmed = add("Ahmed", phone="0551872442")
    leads.set_stage(ahmed["id"], "contacted")
    leads.add_note(ahmed["id"], "call", "Called; interested")           # gives Ahmed a first-contact time
    add("Fatima")                                                       # open, new, never contacted: waiting
    won = add("Omar")
    leads.set_stage(won["id"], "won")
    lost = add("Sara")
    leads.set_stage(lost["id"], "lost", "No response")
    html = page(client)
    assert 'class="kpis"' in html and 'class="tiles"' not in html
    body = text(html)
    assert "50%" in body and "1 won, 1 lost" in body                    # win rate: 1 of the 2 closed leads
    assert "1 contacted, 1 still waiting" in body
    assert "No contacts logged yet" not in body and "No leads closed yet" not in body


def test_stat_cards_are_honest_when_there_is_nothing_to_measure_yet(client, queue_file):
    add("Ahmed")                                                        # open, new, never contacted, nothing closed
    body = text(page(client))
    assert "–" in body                                                  # win rate and time-to-close: no baseline
    assert "No leads closed yet" in body and "No contacts logged yet" in body


def test_the_two_time_stats_are_not_links_the_other_four_are(client, queue_file):
    add("Ahmed")
    html = page(client)
    kpis = html.split('class="kpis"', 1)[1].split("</section>", 1)[0]
    assert len(re.findall(r'<a class="kpi" href="[^"]+">', kpis)) == 4
    assert len(re.findall(r'<span class="kpi">', kpis)) == 2
    assert "Speed to first contact" in kpis and "Time to close" in kpis


def test_the_stat_cards_still_link_into_a_filtered_view(client, queue_file):
    add("Ahmed")
    html = page(client)
    kpis = html.split('class="kpis"', 1)[1].split("</section>", 1)[0]
    hrefs = [htmllib.unescape(h) for h in re.findall(r'<a class="kpi" href="([^"]+)"', kpis)]
    assert len(hrefs) == 4
    assert 'class="kpis"' in page(client, hrefs[0])


def test_there_is_no_kpis_section_with_no_leads_at_all(client, queue_file):
    html = page(client)
    assert 'class="kpis"' not in html and "No leads yet" in html        # the ordinary empty state, unchanged


# ---------------------------------------------------------------- adding

def test_the_new_lead_form_can_start_from_a_post(client, queue_file):
    posts(queue_file, "tip-1")
    html = page(client, "/leads/new?post=tip-1")
    assert re.search(r'<option value="tip-1" selected>Post tip-1', html) and re.search(r'<option value="facebook_post" selected>', html)
    plain = page(client, "/leads/new?post=ghost-post")
    assert "selected>Post" not in plain and re.search(r'<option value="other" selected>', plain)   # unknown post: ignored


def test_adding_a_lead(client, queue_file):
    posts(queue_file, "tip-1")
    assert client.post("/leads/new", data={"name": "Ahmed"}).status_code == 403
    response = post(client, "/leads/new", name="أحمد علي", phone="055 187 2442", email="A@x.com", source="portal", interest="owner",
                    language="ar", post_id="tip-1", details="Owns two flats", follow_up=days(3), consent="on")
    saved = leads.load()[0]
    assert response.status_code == 302 and response.headers["Location"].endswith(f"/leads/{saved['id']}")
    assert (saved["name"], saved["phone"], saved["email"], saved["source"], saved["interest"]) == (
        "أحمد علي", "+971551872442", "a@x.com", "portal", "owner")
    assert saved["consent"] is True and saved["follow_up"] == days(3) and saved["post_id"] == "tip-1"
    assert "Added أحمد علي" in notices(client.get(response.headers["Location"]))[0]


def test_a_bad_lead_shows_the_reason_and_keeps_what_was_typed(client, queue_file):
    queue_file.write([])
    response = post(client, "/leads/new", name="Ahmed", phone="12", email="nope", details="Keep this", source="portal")
    html = response.get_data(as_text=True)
    assert response.status_code == 400 and "phone number" in html and 'role="alert"' in html
    assert 'value="Ahmed"' in html and "Keep this" in html and re.search(r'<option value="portal" selected>', html)
    assert leads.load() == []


def test_a_duplicate_phone_links_to_the_existing_lead(client, queue_file):
    queue_file.write([])
    first = add("First", phone="0551872442")
    response = post(client, "/leads/new", name="Second", phone="+971 55 187 2442")
    html = response.get_data(as_text=True)
    assert response.status_code == 400 and "First is already in your leads" in html
    assert f'href="/leads/{first["id"]}">Open that lead' in html and len(leads.load()) == 1


# ---------------------------------------------------------------- the lead page

def test_the_lead_page_shows_everything_and_the_history_newest_first(client, queue_file):
    posts(queue_file, "tip-1")
    saved = add("Ahmed Ali", phone="0551872442", email="a@x.com", source="portal", post_id="tip-1", language="ar", consent="on",
                details="2BR sea view")
    leads.add_note(saved["id"], "call", "Called, wants a viewing")
    html = page(client, f"/leads/{saved['id']}")
    assert "<h1>Ahmed Ali</h1>" in html and "Property portal" in html and "OK to message" in html and "Arabic" in html
    assert 'href="/leads?post=tip-1"' in html and "Post tip-1" in html
    assert "+971551872442" in html and 'href="tel:+971551872442"' in html and 'href="mailto:a@x.com"' in html
    assert re.search(r'href="https://wa\.me/971551872442\?text=%D9%85[^"]*" target="_blank" rel="noopener noreferrer"', html)  # Arabic greeting
    history = html.split('id="history-h"', 1)[1]
    assert history.index("Called, wants a viewing") < history.index("Added from Property portal")
    assert "New to Contacted" in history and "Not contacted yet" not in html and "Last in touch" in html


def test_the_current_stage_is_marked_for_assistive_technology(client, queue_file):
    queue_file.write([])
    saved = add("A")
    leads.set_stage(saved["id"], "viewing")
    html = page(client, f"/leads/{saved['id']}")
    stage_group = html.split('aria-label="Move to a stage"', 1)[1].split("</div>", 1)[0]
    assert stage_group.count('aria-current="true"') == 1 and re.search(r'btn-ink" aria-current="true">Viewing<', stage_group)


def test_a_lead_with_no_contact_details_says_so(client, queue_file):
    queue_file.write([])
    saved = add("Messenger only")
    html = page(client, f"/leads/{saved['id']}")
    assert "No phone or email saved" in html and "tel:" not in html and "wa.me" not in html


def test_an_unknown_lead_goes_back_to_the_list(client, queue_file):
    queue_file.write([])
    for path in ("/leads/nope", "/leads/l0000000"):
        response = client.get(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/leads")
    assert "no longer in the list" in notices(client.get("/leads"))[0]
    post(client, "/leads/nope/stage", stage="won")
    assert "no longer in the list" in notices(client.get("/leads"))[0]


def test_editing_a_lead(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed", phone="0551872442")
    response = post(client, f"/leads/{saved['id']}/edit", name="Ahmed Ali", phone="0551872442", source="portal", interest="buy")
    assert response.status_code == 302 and "Saved." in notices(client.get(f"/leads/{saved['id']}"))[0]
    assert leads.get(saved["id"])["name"] == "Ahmed Ali" and leads.get(saved["id"])["interest"] == "buy"
    bad = post(client, f"/leads/{saved['id']}/edit", name="", phone="0551872442")
    assert bad.status_code == 400 and "Give the lead a name" in bad.get_data(as_text=True)
    assert leads.get(saved["id"])["name"] == "Ahmed Ali"
    other = add("Other", phone="0501112222")
    clash = post(client, f"/leads/{other['id']}/edit", name="Other", phone="0551872442")
    assert clash.status_code == 400 and f'href="/leads/{saved["id"]}">Open that lead' in clash.get_data(as_text=True)


def test_moving_a_lead_between_stages(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed", follow_up=days(2))
    post(client, f"/leads/{saved['id']}/stage", stage="negotiating")
    assert leads.get(saved["id"])["stage"] == "negotiating" and "is now negotiating" in notices(client.get("/leads"))[0]
    post(client, f"/leads/{saved['id']}/stage", stage="lost")                                  # no reason
    assert "Say why it was lost" in notices(client.get("/leads"))[0] and leads.get(saved["id"])["stage"] == "negotiating"
    post(client, f"/leads/{saved['id']}/stage", stage="lost", reason="Chose another agency")
    got = leads.get(saved["id"])
    assert got["stage"] == "lost" and got["lost_reason"] == "Chose another agency" and got["follow_up"] == ""
    assert "A closed lead has nothing to follow up" in page(client, f"/leads/{saved['id']}")
    post(client, f"/leads/{saved['id']}/stage", stage="sold")
    assert "one of the stage options" in notices(client.get("/leads"))[0]


def test_logging_a_note_or_a_contact(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed")
    post(client, f"/leads/{saved['id']}/note", kind="whatsapp", text="Sent the brochure", follow_up=days(2))
    got = leads.get(saved["id"])
    assert got["stage"] == "contacted" and got["follow_up"] == days(2)
    assert [(e["kind"], e["text"]) for e in got["history"][1:]] == [
        ("whatsapp", "Sent the brochure"), ("stage", "New to Contacted"), ("follow_up", f"Follow-up set for {days(2)}")]
    post(client, f"/leads/{saved['id']}/note", kind="note", text="   ")
    assert "Write what happened" in notices(client.get("/leads"))[0]
    post(client, f"/leads/{saved['id']}/note", kind="carrier-pigeon", text="x")
    assert "kind of note" in notices(client.get(f"/leads/{saved['id']}"))[0]
    post(client, f"/leads/{saved['id']}/note", kind="note", text="No date given")
    assert leads.get(saved["id"])["follow_up"] == days(2)                                     # blank date leaves it alone


def test_follow_up_shortcuts_dates_and_clear(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed")
    path = f"/leads/{saved['id']}/follow-up"
    for shortcut in (1, 3, 7):
        post(client, path, days=str(shortcut))
        assert leads.get(saved["id"])["follow_up"] == days(shortcut)
    post(client, path, date=days(10))
    assert leads.get(saved["id"])["follow_up"] == days(10) and "set for" in notices(client.get("/leads"))[0]
    post(client, path, clear="1")
    assert leads.get(saved["id"])["follow_up"] == "" and "cleared" in notices(client.get("/leads"))[0]


def test_a_forged_or_empty_follow_up_never_clears_the_real_one(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed", follow_up=days(4))
    path = f"/leads/{saved['id']}/follow-up"
    for form in ({"days": "5"}, {"days": "abc"}, {"days": "-1"}, {"date": ""}, {}, {"date": "tomorrow"}):
        post(client, path, **form)
        assert leads.get(saved["id"])["follow_up"] == days(4), form
        assert notices(client.get(f"/leads/{saved['id']}"))                                    # each says what was wrong


def test_deleting_a_lead(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed", phone="0551872442")
    assert client.post(f"/leads/{saved['id']}/delete").status_code == 403
    response = post(client, f"/leads/{saved['id']}/delete")
    assert response.headers["Location"].endswith("/leads") and leads.load() == []
    assert "Deleted Ahmed" in notices(client.get("/leads"))[0] and "0551872442" not in config.LEADS_PATH.read_text()
    html = page(client, "/leads/new")
    assert 'data-confirm' not in html
    kept = add("Kept")
    assert re.search(r'data-confirm="Delete Kept\? Everything recorded about them is removed[^"]*" data-confirm-label="Delete lead"',
                     page(client, f"/leads/{kept['id']}"))


@pytest.mark.parametrize("route", ["/leads/new", "/leads/{id}/edit", "/leads/{id}/stage", "/leads/{id}/advance", "/leads/{id}/note",
                                   "/leads/{id}/follow-up", "/leads/{id}/delete", "/leads/import"])
def test_every_change_needs_the_security_token_and_a_same_site_request(client, queue_file, route):
    queue_file.write([])
    saved = add("Ahmed")
    url = route.format(id=saved["id"])
    before = leads.load()
    assert client.post(url, data={"name": "x", "stage": "won", "text": "x"}).status_code == 403
    cross = client.post(url, data={"csrf_token": csrf(client), "name": "x", "stage": "won", "text": "x"},
                        headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403 and leads.load() == before


def test_names_and_notes_cannot_inject_markup_anywhere(client, queue_file):
    queue_file.write([])
    hostile = '<script>alert(1)</script> "quoted" <img src=x onerror=alert(2)>'
    saved = add(hostile, details=hostile, phone="0551872442")
    leads.add_note(saved["id"], "note", hostile)
    for path in ("/leads", "/leads?view=list", f"/leads/{saved['id']}", "/leads?q=script"):
        html = page(client, path)
        assert "<script>alert" not in html and "<img src=x" not in html, path
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html, path
    detail = page(client, f"/leads/{saved['id']}")
    assert 'data-confirm="Delete &lt;script&gt;alert(1)&lt;/script&gt; &#34;quoted&#34;' in detail   # inside an attribute too


# ---------------------------------------------------------------- import and export

def upload(client, content, name="leads.csv"):
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    return client.post("/leads/import", data={"csrf_token": csrf(client), "file": (io.BytesIO(data), name)},
                       content_type="multipart/form-data")


def test_the_import_page_explains_the_columns_and_offers_the_template(client, queue_file):
    queue_file.write([])
    html = page(client, "/leads/import")
    assert "<h1>Import leads</h1>" in html and 'type="file" name="file" accept=".csv,text/csv"' in html
    for column in ("name", "phone", "source", "follow_up", "consent"):
        assert f"<dt>{column}</dt>" in html
    template = client.get("/leads/template.csv")
    assert template.headers["Content-Type"].startswith("text/csv") and "attachment" in template.headers["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(template.get_data(as_text=True))))
    assert rows[0] == list(dashboard_app.leads_pages.IMPORT_COLUMNS) and rows[1][0] == "Ahmed Al Rashid"


def test_importing_a_csv_adds_the_leads_and_lists_what_it_skipped(client, queue_file):
    queue_file.write([])
    add("Existing", phone="0501112222")
    content = ("Name,Phone,Email,Source,Interest,Details\n"
               "Ahmed,055 187 2442,a@x.com,Property portal,buy,3BR\n"
               ",0509998888,,,,\n"                                  # no name: skipped, line 3
               "Copy,050 111 2222,,,,\n"                            # already a lead: skipped, line 4
               "Fatima,,f@x.com,facebook_message,,\n"
               "Bad,12,,,,\n")                                      # bad phone: skipped, line 6
    response = upload(client, content)
    assert response.status_code == 302 and response.headers["Location"].endswith("/leads")
    text = notices(client.get("/leads"))[0]
    assert "Imported 2 leads, skipped 3." in text and "Line 3: Give the lead a name." in text
    assert "Line 4: already a lead: Existing" in text and "Line 6:" in text and "phone number" in text
    assert [lead["name"] for lead in leads.load()] == ["Existing", "Ahmed", "Fatima"]
    assert leads.load()[1]["source"] == "portal" and leads.load()[1]["interest"] == "buy"
    again = upload(client, content)                                   # the same file twice adds nothing new
    assert again.headers["Location"].endswith("/leads/import") and len(leads.load()) == 3


def test_import_reads_excel_style_files(client, queue_file):
    queue_file.write([])
    upload(client, "﻿name;phone;source\nOmar;0551872442;call\nأحمد;0501112222;website\n".encode())
    assert [(lead["name"], lead["source"]) for lead in leads.load()] == [("Omar", "call"), ("أحمد", "website")]


def test_import_reads_metas_lead_form_download_as_it_comes(client, queue_file):
    """Meta's download: tab-separated UTF-16, its own column names, "p:" phone numbers, ids and ad names, and
    the answers to your own questions as extra columns."""
    queue_file.write([])
    rows = [["id", "created_time", "ad_name", "form_name", "platform", "which_area_are_you_interested_in?",
             "full_name", "phone_number", "email"],
            ["l:1203", "2026-09-20T10:00:00+0400", "Ajman studios", "Rent enquiry", "fb", "Al Nuaimiya",
             "Sara Khan", "p:+971551872442", "sara@example.com"],
            ["l:1204", "2026-09-21T11:00:00+0400", "", "Rent enquiry", "ig", "", "Ali Hassan", "p:+971501112222", ""]]
    content = "\n".join("\t".join(r) for r in rows).encode("utf-16")
    response = upload(client, content, name="leads.csv")
    assert response.headers["Location"].endswith("/leads")
    sara, ali = leads.load()
    assert (sara["name"], sara["phone"], sara["email"], sara["source"]) == ("Sara Khan", "+971551872442",
                                                                             "sara@example.com", "facebook_lead_form")
    assert sara["details"] == "Lead form: Rent enquiry\nAd: Ajman studios\nWhich area are you interested in? Al Nuaimiya"
    assert ali["source"] == "instagram" and ali["phone"] == "+971501112222"


def test_import_says_what_is_wrong_with_the_file(client, queue_file):
    queue_file.write([])
    cases = [
        (b"phone,email\n0551872442,a@x.com\n", "'name' column"),
        (b"name,phone\n\xc3\x28,0551872442\n", "CSV (UTF-8)"),   # not UTF-8 (and no UTF-16 mark)
        (b"\xff\xfe\x00", "CSV (UTF-8)"),                          # a broken UTF-16 file
        (b"x" * (dashboard_app.leads_pages.MAX_IMPORT_BYTES + 10), "too large"),
        ("name\n" + "\n".join(f"L{n}" for n in range(501)), "500 leads at a time"),
    ]
    for content, message in cases:
        response = upload(client, content)
        assert response.headers["Location"].endswith("/leads/import"), message
        assert message in notices(client.get("/leads/import"))[0], message
    assert leads.load() == []
    no_file = post(client, "/leads/import")
    assert no_file.status_code == 302 and "Choose a CSV file" in notices(client.get("/leads/import"))[0]


def test_export_defuses_spreadsheet_formulas_and_keeps_phones_readable(client, queue_file):
    queue_file.write([])
    add("=HYPERLINK(\"http://evil\")", phone="0551872442", email="a@x.com", details="=1+1", source="portal")
    add("Normal", details="+SUM(A1)", follow_up=days(2))
    response = client.get("/leads.csv")
    assert response.headers["Content-Type"].startswith("text/csv") and "attachment" in response.headers["Content-Disposition"]
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert rows[0][:4] == ["name", "phone", "email", "language"]
    by_name = {row[0].lstrip("'"): row for row in rows[1:]}
    formula = by_name['=HYPERLINK("http://evil")']
    assert formula[0].startswith("'=") and formula[11] == "'=1+1"          # names and free text are defused
    assert formula[1] == "+971551872442"                                    # a validated phone stays usable
    assert by_name["Normal"][11] == "'+SUM(A1)" and by_name["Normal"][8] == days(2)
    assert rows[1][0] == "Normal"                                            # newest first when nothing is due


# ---------------------------------------------------------------- the pages, in a real browser's eyes

@pytest.mark.usefixtures("studio_design")
def test_lead_pages_have_one_h1_and_named_regions(client, queue_file):
    queue_file.write([])
    saved = add("Ahmed", phone="0551872442")
    for path in ("/leads", "/leads?view=list", "/leads/new", f"/leads/{saved['id']}", "/leads/import"):
        html = page(client, path)
        assert html.count("<h1") == 1 and html.count("<main") == 1, path
        assert re.search(r'aria-current="page"><svg[^>]*>.*?</svg><span>Leads</span>', html, re.S), path
