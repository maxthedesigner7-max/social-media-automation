"""Home ("Your week") with real data: the numbers, what needs attention, links that lead somewhere."""
import html as htmllib
import re
from datetime import datetime, timedelta, timezone

import pytest

import config
import dashboard_app
import fb_inbox
import leads
import schedule
import setup_check
import store
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)
SAVED = {"headline": "Get your deposit back", "body": "Document it.", "caption": "A caption.", "hashtags": []}


@pytest.fixture(autouse=True)
def quiet_machine(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)
    monkeypatch.setattr(schedule, "local_tz", lambda: UAE)  # as if this Mac is set to the UAE, like the real one
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: False)


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path="/"):
    return client.get(path).get_data(as_text=True)


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def kpis(html):
    """The "Last 30 days" numbers, {label: value}."""
    return dict(re.findall(r"<div><dt>([^<]+)</dt><dd>([^<]+)</dd></div>", html))


def utc(**ago):
    return (NOW - timedelta(**ago)).astimezone(timezone.utc).isoformat()


def logged(item_id, ago, likes=6):
    store.append_log({"timestamp_utc": utc(**ago), "id": item_id, "type": "tip", "fb_post_id": f"FB_{item_id}",
                      "likes": likes, "comments": 0, "shares": 0})


def pending(item_id, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            "copy_override": dict(SAVED), **extra}


# ---------------------------------------------------------------- your real data

def test_with_nothing_posted_yet_every_part_explains_itself(client, queue_file):
    queue_file.write([pending("a"), pending("b")])
    html = page(client)
    body = text(html)
    assert kpis(html) == {"Posts published": "0", "Engagement": "0", "New leads": "0", "Leads won": "0"}
    assert "Nothing has been posted in this period yet." in body and "No live run recorded yet." in body
    assert "Posting is paused" in body                           # no Facebook keys here, and it says so


def test_real_posts_leads_and_facebook_items_show_up_in_the_numbers(client, queue_file):
    queue_file.write([pending("next")])
    for n in range(4):
        logged(f"p{n}", {"days": n + 1}, likes=10)
    for name in ("Ahmed", "Fatima"):
        leads.add_lead({"name": name, "source": "call"}, now=utc(days=2))
    fb_inbox.record([{"kind": "comment", "ext_id": "c1", "from_id": "9", "from_name": "Omar", "text": "Price?",
                      "fb_post_id": "", "at": utc(hours=1)}])
    html = page(client)
    found = kpis(html)
    assert found["Posts published"] == "4" and found["Engagement"] == "40" and found["New leads"] == "2"
    body = text(html)
    assert "2 new leads waiting for a first reply" in body and "1 new from Facebook to look at" in body


def test_damaged_leads_or_inbox_files_do_not_take_the_page_down(client, queue_file):
    queue_file.write([pending("a")])
    for path in (config.LEADS_PATH, config.FB_INBOX_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not json")
    assert client.get("/").status_code == 200


def test_titles_from_the_data_are_escaped(client, queue_file):
    queue_file.write([pending("a", copy_override={**SAVED, "headline": "<script>alert(1)</script>"})])
    html = page(client)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_the_page_reads_and_writes_nothing(client, queue_file):
    queue_file.write([pending("a")])
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    assert client.get("/").status_code == 200
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before
    assert not config.LEADS_PATH.exists() and not config.SETUP_CHECK_PATH.exists()


# ---------------------------------------------------------------- every link leads somewhere

def internal_links(html):
    """Every same-site link and form target on the page, without the query strings that only pick a view."""
    links = set(re.findall(r'href="(/[^"#]*)"', html))
    forms = set(re.findall(r'<form method="post" action="(/[^"]*)"', html))
    return links, forms


def test_no_link_on_the_page_is_dead(client, queue_file):
    queue_file.write([pending("a"), pending("b"), {**pending("c"), "scheduled_for": (NOW + timedelta(days=2)).isoformat(
        timespec="minutes")}])
    leads.add_lead({"name": "Ahmed", "source": "call", "follow_up": "2026-09-20"})
    links, forms = internal_links(page(client))
    assert len(links) >= 12 and forms
    for link in sorted(links):
        if link.startswith(("/static/", "/thumbs/")):
            continue
        status = client.get(htmllib.unescape(link)).status_code
        assert status < 400, f"{link} -> {status}"
    for action in forms:                     # a form target must at least be a route that takes a POST (not a 404)
        assert client.post(htmllib.unescape(action)).status_code in (400, 403), action
