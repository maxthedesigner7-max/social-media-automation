"""The Planner design (the default): switching back to Studio per browser, the tabs, and the "Your week" home page."""
import re

import pytest

import dashboard_app
import fb_inbox
import leads


@pytest.fixture
def client(queue_file, tip):
    queue_file.write([tip("tip-1"), tip("tip-2")])
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def switch(client, design, next_="/"):
    return client.post("/design", data={"csrf_token": csrf(client), "design": design, "next": next_})


def test_the_planner_is_the_default_and_offers_the_previous_design(client):
    html = client.get("/").get_data(as_text=True)
    assert "<h1>Your week</h1>" in html and "planner.css" in html and 'class="d-planner"' in html
    assert 'class="rail"' not in html and "design-preview" not in html            # no "you are trying" strip any more
    display = client.get("/settings/display").get_data(as_text=True)
    assert 'name="design" value="studio"' in display and "Use the previous design" in display


def test_switching_to_studio_changes_only_this_browser(client):
    response = switch(client, "studio", "/queue?view=list")
    assert response.status_code == 302 and response.headers["Location"].endswith("/queue?view=list")
    html = client.get("/").get_data(as_text=True)
    assert "<h1>Overview</h1>" in html and 'class="rail"' in html and "planner.css" not in html
    assert 'name="design" value="planner"' in html and "Use the new design" in html
    other = dashboard_app.app.test_client()                      # another browser: still the Planner
    assert "<h1>Your week</h1>" in other.get("/").get_data(as_text=True)
    switch(client, "planner")
    assert "<h1>Your week</h1>" in client.get("/").get_data(as_text=True)


def test_the_switch_needs_the_form_token_a_known_design_and_a_local_address(client):
    assert client.post("/design", data={"design": "planner"}).status_code == 403
    assert switch(client, "sparkly").status_code == 400
    assert switch(client, "planner", "https://evil.example/x").headers["Location"].endswith("/")
    assert switch(client, "planner", "//evil.example").headers["Location"].endswith("/")


def marked(html, nav_class):
    """The (label, aria-current) of the marked link in the Planner's top tabs or section tabs."""
    nav = re.search(rf'<nav class="{nav_class}"[^>]*>(.*?)</nav>', html, re.S)
    return re.findall(r'<a href="[^"]*" aria-current="([a-z]+)">([^<]+)', nav.group(1)) if nav else None


@pytest.mark.parametrize("path, section, tab", [
    ("/", "Home", None),
    ("/queue", "Posts", "Queue"), ("/schedule", "Posts", "Calendar"), ("/styles", "Posts", "Looks"),
    ("/queue/tip-1/design", "Posts", "Queue"), ("/whatsapp/send/tip-1", "Posts", "Queue"),
    ("/leads", "Leads", "Pipeline"), ("/leads/new", "Leads", "Pipeline"), ("/leads/inbox", "Leads", "Facebook inbox"),
    ("/leads/import", "Leads", "Import"),
    ("/analytics", "Performance", "Numbers"), ("/history", "Performance", "Posted posts"),
    ("/setup", "Settings", "Setup check"), ("/settings", "Settings", "Posting rules"),
    ("/channels", "Settings", "Channels"), ("/whatsapp", "Settings", "Channels"),
    ("/settings/display", "Settings", "Brand & display"),
])
def test_every_page_sits_in_one_section_and_one_of_its_tabs(client, path, section, tab):
    switch(client, "planner")
    response = client.get(path)
    html = response.get_data(as_text=True)
    assert response.status_code == 200, path
    labels = re.findall(r'<li><a href="[^"]*"[^>]*>([^<]+)', re.search(r'<nav class="ptabs".*?</nav>', html, re.S)[0])
    assert labels == ["Home", "Posts", "Leads", "Performance", "Settings"]
    if tab is None:                      # a section without tabs is the page itself
        assert marked(html, "ptabs") == [("page", section)] and marked(html, "psub") is None
    else:                                # otherwise the section is the current item, and its tab the current page
        assert marked(html, "ptabs") == [("true", section)], path
        assert marked(html, "psub") == [("page", tab.replace("&", "&amp;"))], path
        assert f'aria-label="{section}: pages"' in html
    assert html.count('aria-label="Main"') == 1


def test_the_week_shows_the_posters_and_the_queue_count(client):
    switch(client, "planner")
    html = client.get("/").get_data(as_text=True)
    assert "Next 7 days" in html and "Topic for tip-1" in html and "Topic for tip-2" in html
    assert "No poster yet" in html                                           # none drawn in this test project
    assert re.search(r'>Posts<span class="count">2<span class="sr-only"> waiting to post</span>', html)
    assert "Posting is paused" in html and "To do" in html                   # no Facebook keys in tests


def test_each_link_lives_in_one_place(client):
    """The section tabs replace the in-page links that led to the same pages; the Studio design keeps them."""
    duplicates = {"/queue": '>Schedule</a>', "/history": 'aria-label="History views"',
                  "/analytics": 'aria-label="History views"', "/leads": '</svg>Import</a>',
                  "/setup": '>Settings</a>', "/whatsapp": "Share a poster yourself",
                  "/leads/import": "All leads</a>", "/leads/inbox": "Back to leads</a>",
                  "/whatsapp/send/tip-1": 'href="/whatsapp#posters"'}
    switch(client, "studio")
    for path, marker in duplicates.items():
        assert marker in client.get(path).get_data(as_text=True), f"{path}: the Studio design lost {marker}"
    switch(client, "planner")
    for path, marker in duplicates.items():
        page = client.get(path).get_data(as_text=True)
        body = page.split('<main', 1)[1]                                     # the tabs themselves may link there
        assert marker not in body, f"{path}: {marker} is still on the page"
    assert "?view=calendar" not in client.get("/queue").get_data(as_text=True).split('<main', 1)[1]
    assert 'href="/queue?item=tip-1">' in client.get("/whatsapp/send/tip-1").get_data(as_text=True)  # back to its post


def test_settings_splits_into_posting_rules_and_brand_and_display(client):
    switch(client, "studio")
    everything = client.get("/settings").get_data(as_text=True)
    headings = ("Poster styles", "Approval before posting", "Poster language", "Property ad permits",
                "Appearance and accessibility", "Brand details on posters", "Your data", "Connections")
    assert all(h in everything for h in headings)                           # Studio: one long page
    assert client.get("/settings/display").status_code == 200
    switch(client, "planner")
    posting = client.get("/settings").get_data(as_text=True)
    display = client.get("/settings/display").get_data(as_text=True)
    assert "<h1>Posting rules</h1>" in posting and "<h1>Brand &amp; display</h1>" in display
    for h in headings[:4]:
        assert h in posting and h not in display, h
    for h in headings[4:7]:
        assert h in display and h not in posting, h
    assert "Connections" not in posting.split('<main', 1)[1] and "Connections" not in display.split('<main', 1)[1]


def test_channels_shows_each_connection_with_its_state_and_never_a_key(client, monkeypatch):
    monkeypatch.setattr(dashboard_app.config, "FB_PAGE_ACCESS_TOKEN", "EAAB-not-a-real-token")
    monkeypatch.setattr(dashboard_app.config, "ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
    switch(client, "planner")
    html = client.get("/channels").get_data(as_text=True)
    assert "<h1>Channels</h1>" in html
    titles = re.findall(r'<li class="panel channel" id="channel-([a-z_]+)">\s*<div class="channel-head">\s*<h2>([^<]+)',
                        html)
    assert [t for _, t in titles] == ["Facebook Page", "Instagram", "Claude", "WhatsApp", "Failure alerts",
                                      "Facebook lead capture", "Property management system", "Dashboard login"]
    assert html.count('<span class="state ') == len(titles)                  # every card says where it stands
    assert "EAAB-not-a-real-token" not in html and "sk-ant-not-a-real-key" not in html
    assert 'href="/whatsapp#alerts"' in html and 'href="/leads/inbox"' in html


def test_the_calendar_tab_shows_the_weeks_ahead(client):
    switch(client, "studio")
    assert "<h1>Schedule</h1>" in client.get("/schedule").get_data(as_text=True)
    switch(client, "planner")
    html = client.get("/schedule").get_data(as_text=True)
    assert "<h1>Calendar</h1>" in html and "Topic for tip-1" in html
    assert "Back to the queue" not in html


def test_home_lists_what_needs_attention_and_keeps_the_run_controls(client, queue_file, tip):
    queue_file.write([tip("bad", status="failed"), tip("ok")])
    html = client.get("/").get_data(as_text=True)
    assert "Needs your attention" in html and "1 post failed to post" in html
    assert re.search(r'<a class="attn-danger" href="/queue\?status=failed">', html)
    assert "Not ready to post:" not in html                       # the To do list already says what to set up
    for action in ("/run/dry-run", "/run/live", "/run/undo"):
        assert f'action="{action}"' in html, action
    assert "Run by hand" in html and "Run live now" in html and "Undo last post" in html
    queue_file.write([tip("ok")])
    assert "Needs your attention" not in client.get("/").get_data(as_text=True)   # nothing to say, no card


def test_the_leads_tab_counts_leads_needing_attention_and_the_inbox(client):
    def count(html, nav_class, label):
        nav = re.search(rf'<nav class="{nav_class}"[^>]*>(.*?)</nav>', html, re.S).group(1)
        found = re.search(rf'>{label}<span class="count">(\d+)<', nav)
        return int(found.group(1)) if found else 0
    assert count(client.get("/").get_data(as_text=True), "ptabs", "Leads") == 0
    leads.add_lead({"name": "New person"})                         # a new lead needs a first reply
    comment = {"field": "feed", "value": {"item": "comment", "verb": "add", "from": {"id": "9", "name": "Ahmed Ali"},
                                          "post_id": "111_222", "comment_id": "222_333", "message": "Still free?",
                                          "created_time": 1758500000}}
    fb_inbox.record(fb_inbox.parse({"object": "page", "entry": [{"id": "111", "changes": [comment]}]}, "111"))
    html = client.get("/leads").get_data(as_text=True)
    assert count(html, "ptabs", "Leads") == 2
    assert count(html, "psub", "Pipeline") == 1 and count(html, "psub", "Facebook inbox") == 1
