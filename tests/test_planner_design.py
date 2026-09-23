"""The Planner design preview: switching per browser, the tabbed frame, and the "Your week" home page."""
import re

import pytest

import dashboard_app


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


def test_the_current_design_stays_the_default_and_offers_the_new_one(client):
    html = client.get("/").get_data(as_text=True)
    assert "<h1>Overview</h1>" in html and 'class="rail"' in html and "planner.css" not in html
    assert 'name="design" value="planner"' in html and "Try the new design" in html


def test_trying_the_planner_changes_only_this_browser(client):
    response = switch(client, "planner", "/queue?view=list")
    assert response.status_code == 302 and response.headers["Location"].endswith("/queue?view=list")
    html = client.get("/").get_data(as_text=True)
    assert "<h1>Your week</h1>" in html and "planner.css" in html and 'class="rail"' not in html
    assert 'class="d-planner"' in html and "Back to the current design" in html
    other = dashboard_app.app.test_client()                      # another browser: still the current design
    assert "<h1>Overview</h1>" in other.get("/").get_data(as_text=True)
    switch(client, "studio")
    assert "<h1>Overview</h1>" in client.get("/").get_data(as_text=True)


def test_the_switch_needs_the_form_token_a_known_design_and_a_local_address(client):
    assert client.post("/design", data={"design": "planner"}).status_code == 403
    assert switch(client, "sparkly").status_code == 400
    assert switch(client, "planner", "https://evil.example/x").headers["Location"].endswith("/")
    assert switch(client, "planner", "//evil.example").headers["Location"].endswith("/")


@pytest.mark.parametrize("path, tab", [("/", "Plan"), ("/queue", "Queue"), ("/leads", "Leads"), ("/leads/inbox", "Inbox"),
                                       ("/analytics", "Performance"), ("/history", "Performance"), ("/styles", "Styles"),
                                       ("/whatsapp", "WhatsApp"), ("/settings", "Settings"), ("/setup", "Settings")])
def test_every_page_gets_the_tabs_with_the_right_one_current(client, path, tab):
    switch(client, "planner")
    html = client.get(path).get_data(as_text=True)
    current = re.findall(r'<a href="[^"]*" aria-current="page">([^<]+)', html)
    assert current == [tab], path
    assert html.count('aria-label="Main"') == 1


def test_the_week_shows_the_posters_and_the_queue_count(client):
    switch(client, "planner")
    html = client.get("/").get_data(as_text=True)
    assert "Next 7 days" in html and "Topic for tip-1" in html and "Topic for tip-2" in html
    assert "No poster yet" in html                                           # none drawn in this test project
    assert re.search(r'>Queue<span class="count">2<span class="sr-only"> waiting to post</span>', html)
    assert "Posting is paused" in html and "To do" in html                   # no Facebook keys in tests
