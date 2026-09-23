"""The Overview (dashboard home): real data, sample data, links that lead somewhere, and nothing written."""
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
    found = re.findall(r'<span class="kpi-label">(?:<svg.*?</svg>)?(.*?)</span>\s*<span class="kpi-main"><span '
                       r'class="kpi-value">(.*?)</span><span class="delta delta-(\w+)"[^>]*>(.*?)<span', html, re.S)
    return {label: (value, tone, delta) for label, value, tone, delta in found}


def utc(**ago):
    return (NOW - timedelta(**ago)).astimezone(timezone.utc).isoformat()


def logged(item_id, ago, likes=6):
    store.append_log({"timestamp_utc": utc(**ago), "id": item_id, "type": "tip", "fb_post_id": f"FB_{item_id}",
                      "likes": likes, "comments": 0, "shares": 0})


def pending(item_id, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            "copy_override": dict(SAVED), **extra}


# ---------------------------------------------------------------- your real data

@pytest.mark.usefixtures("studio_design")
def test_with_nothing_posted_yet_every_part_explains_itself(client, queue_file):
    queue_file.write([pending("a"), pending("b")])
    html = page(client)
    body = text(html)
    assert "Fill it with sample data" in body and "Sample data." not in body
    assert {k: v[0] for k, v in kpis(html).items()} == {"Posts published": "0", "Engagement": "0", "New leads": "0",
                                                         "Leads won": "0"}
    assert "Engagement appears here once posts have their numbers." in body
    assert "No leads yet." in body and "No leads in the last 30 days." in body
    assert "Your best posts show up here once they have been out for a couple of days" in body
    assert "Posts, new leads and Facebook messages appear here as they happen." in body
    assert "2 pending. None are ready with saved text and a poster yet." in body
    assert "Not ready to post: The Facebook Page is connected" in body


@pytest.mark.usefixtures("studio_design")
def test_the_next_post_can_be_posted_previewed_or_designed_from_the_overview(client, queue_file):
    queue_file.write([pending("a")])
    html = page(client)
    assert 'action="/queue/a/post-now"' in html and 'action="/queue/a/preview"' in html
    assert 'href="/queue/a/design"' in html and "Goes out at the next run" in html
    assert html.count('name="csrf_token"') >= 3                    # every button on it is a protected form


@pytest.mark.usefixtures("studio_design")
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
    assert found["Posts published"][0] == "4" and found["Engagement"][0] == "40" and found["New leads"][0] == "2"
    body = text(html)
    assert "2 new leads waiting for a first reply" in body and "1 new from Facebook to look at" in body
    assert "Comment from Omar" in body and "New lead: Fatima via Phone call" in body


@pytest.mark.usefixtures("studio_design")
def test_the_period_choice_changes_the_window_and_junk_falls_back_to_thirty_days(client, queue_file):
    queue_file.write([])
    logged("recent", {"days": 3})
    logged("older", {"days": 20})
    for period, posts in (("7", "1"), ("30", "2"), ("90", "2")):
        assert kpis(page(client, f"/?period={period}"))["Posts published"][0] == posts, period
    for junk in ("bogus", "0", "-5", "<script>", "", "999"):
        html = page(client, f"/?period={junk}")
        assert re.search(r'aria-current="true">30 days<', html) and "compared with the 30 days before" in html, junk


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


# ---------------------------------------------------------------- sample data

@pytest.mark.usefixtures("studio_design")
def test_sample_data_fills_the_page_and_says_clearly_that_it_is_invented(client, queue_file):
    queue_file.write([pending(f"real{n}") for n in range(6)])
    html = page(client, "/?demo=1")
    body = text(html)
    assert "Sample data. The posts, numbers, people and Facebook items below are invented" in body
    assert "Show my real data" in body and "Fill it with sample data" not in body
    assert all(int(v[0]) > 0 for v in kpis(html).values())
    assert "Best posts, last 30 days" in body and "Recent activity" in body and "Follow-ups due" in body
    assert 'aria-current="true">30 days<' in html and "demo=1" in re.search(r'aria-label="Period">(.*?)</nav>', html,
                                                                                re.S).group(1)


def test_sample_data_never_changes_or_creates_any_of_your_files(client, queue_file):
    queue_file.write([pending("a"), pending("b"), pending("c"), pending("d")])
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    for period in ("7", "30", "90"):
        assert client.get(f"/?demo=1&period={period}").status_code == 200
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before
    for path in (config.LEADS_PATH, config.FB_INBOX_PATH, config.POSTED_LOG_PATH):
        assert not path.exists(), path.name


def test_sample_data_offers_no_whatsapp_button_and_no_link_to_a_page_that_does_not_exist(client, queue_file):
    queue_file.write([pending("a")])
    html = page(client, "/?demo=1")
    assert "wa.me" not in html and "demo-post" not in html and "lsample" not in html


@pytest.mark.usefixtures("studio_design")
def test_the_real_pending_posts_are_still_what_is_shown_up_next_in_the_sample(client, queue_file):
    queue_file.write([pending(f"real{n}", copy_override={**SAVED, "headline": f"Real headline {n}"}) for n in range(4)])
    body = text(page(client, "/?demo=1"))
    assert "Real headline 0" in body and "Goes out at the next run" in body


# ---------------------------------------------------------------- every link leads somewhere

def internal_links(html):
    """Every same-site link and form target on the page, without the query strings that only pick a view."""
    links = set(re.findall(r'href="(/[^"#]*)"', html))
    forms = set(re.findall(r'<form method="post" action="(/[^"]*)"', html))
    return links, forms


@pytest.mark.parametrize("path", ["/", "/?demo=1", "/?demo=1&period=7", "/?period=90"])
def test_no_link_on_the_page_is_dead(client, queue_file, path):
    queue_file.write([pending("a"), pending("b"), {**pending("c"), "scheduled_for": (NOW + timedelta(days=2)).isoformat(
        timespec="minutes")}])
    leads.add_lead({"name": "Ahmed", "source": "call", "follow_up": "2026-09-20"})
    links, forms = internal_links(page(client, path))
    assert len(links) >= 12 and forms
    for link in sorted(links):
        if link.startswith(("/static/", "/thumbs/")):
            continue
        status = client.get(htmllib.unescape(link)).status_code
        assert status < 400, f"{link} -> {status}"
    for action in forms:                     # a form target must at least be a route that takes a POST (not a 404)
        assert client.post(htmllib.unescape(action)).status_code in (400, 403), action


@pytest.mark.usefixtures("studio_design")
def test_the_sidebar_shows_overview_as_the_current_page(client, queue_file):
    queue_file.write([])
    current = re.findall(r'<a class="nav"[^>]*aria-current="page"[^>]*>.*?<span>(.*?)</span>', page(client), re.S)
    assert current == ["Overview"]


# ---------------------------------------------------------------- charts and their text alternatives

@pytest.mark.usefixtures("studio_design")
def test_each_chart_is_an_image_with_a_text_summary_and_the_numbers_behind_it_are_available(client, queue_file):
    queue_file.write([])
    html = page(client, "/?demo=1")
    assert re.search(r'<svg class="chart"[^>]*role="img" aria-labelledby="eng-title">\s*<title id="eng-title">Engagement '
                     r'per day, 24 Aug to 22 Sep: [\d,]+ in all, highest \d+ on \d+ \w+\.</title>', html)
    assert re.search(r'<title id="lead-title">New leads per day: \d+ in this period\.</title>', html)
    table = re.search(r'<div class="sr-only"><table><caption>The numbers behind the charts.*?</table></div>', html, re.S)
    assert table and 'scope="col">Engagement<' in table.group(0) and "not measured yet" in table.group(0)
    assert "recent day with posts is left out of the line" in text(html)


@pytest.mark.usefixtures("studio_design")
def test_the_delta_pills_say_what_they_are_compared_with_for_a_screen_reader(client, queue_file):
    queue_file.write([])
    html = page(client, "/?demo=1&period=7")
    assert html.count("compared with the previous 7 days</span>") == 4
    assert re.search(r'title="\d+ in the previous 7 days"', html)
