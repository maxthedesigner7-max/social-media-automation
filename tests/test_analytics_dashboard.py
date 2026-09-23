"""The Performance page: what it shows, what it leaves out, and that it survives odd data."""
import html as htmllib
import re
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import analytics
import config
import dashboard_app
import leads
import refresh_metrics
import schedule
import store

UAE = schedule.UAE
NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)   # a Tuesday, noon in the UAE


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def csrf(client):
    client.get("/")
    with client.session_transaction() as s:
        return s["csrf"]


def page(client, path="/analytics"):
    return client.get(path).get_data(as_text=True)


def text(html):
    """The visible text of a page, roughly: tags dropped, entities decoded, whitespace squeezed."""
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def logged(item_id, kind="tip", ago=None, likes=4, comments=1, shares=0, **extra):
    when = (NOW - timedelta(**(ago or {"days": 10}))).astimezone(timezone.utc).isoformat()
    store.append_log({"timestamp_utc": when, "id": item_id, "type": kind, "fb_post_id": f"FB_{item_id}",
                      "poster_path": f"20260101-000000_{item_id}.png", "caption": f"Caption of {item_id}",
                      "likes": "" if likes is None else likes, "comments": "" if comments is None else comments,
                      "shares": "" if shares is None else shares, **extra})


def kpi_value(html, label):
    """The number shown on the stat card labelled `label` ("Posts", "Engagement", ...), or None if it isn't there."""
    match = re.search(rf'<span class="kpi-label">(?:<svg.*?</svg>)?{re.escape(label)}</span>\s*'
                      r'<span class="kpi-main"><span class="kpi-value">(.*?)</span>', html, re.S)
    return match.group(1) if match else None


# ---------------------------------------------------------------- nothing to show

def test_with_nothing_posted_it_explains_what_will_appear(client, queue_file):
    queue_file.write([])
    html = page(client)
    assert "Nothing has been posted yet" in html and 'class="kpis"' not in html
    assert "what works: which kinds of post" in html


def test_nothing_posted_reads_the_same_whatever_period_is_chosen(client, queue_file):
    queue_file.write([])
    for period in ("7", "30", "90", "all"):
        html = page(client, f"/analytics?period={period}")
        assert "Nothing has been posted yet" in html and "Show all time" not in html and "Go to the queue" in html


def test_a_period_without_posts_offers_the_longer_view(client, queue_file):
    queue_file.write([])
    logged("old", ago={"days": 100})
    html = page(client, "/analytics?period=7")
    assert "No posts in this period" in html and 'href="/analytics?period=all"' in html
    assert "Nothing has been posted yet" not in html
    assert kpi_value(page(client, "/analytics?period=all"), "Posts") == "1"


# ---------------------------------------------------------------- the numbers

def seed(queue_file):
    queue_file.write([{"id": "t1", "type": "tip", "status": "posted", "topic": "T1",
                       "copy_override": {"headline": "Deposit tips", "body": "b", "caption": "c", "hashtags": []}}])
    logged("t1", likes=10, comments=1, shares=0, ago={"days": 10})
    logged("t2", likes=6, comments=0, shares=0, ago={"days": 8})
    logged("a1", "awareness", likes=2, comments=0, shares=0, ago={"days": 9})
    logged("fresh", likes=50, comments=0, shares=0, ago={"hours": 3})
    logged("blank", likes=None, comments=None, shares=None, ago={"days": 5})


def test_the_stat_cards_add_up_and_leave_out_what_is_not_measured_or_not_old_enough(client, queue_file):
    seed(queue_file)
    html = page(client)
    assert kpi_value(html, "Posts") == "5" and kpi_value(html, "Engagement") == "69"   # 11+6+2+50; blank is not zero
    assert kpi_value(html, "Average per post") == "6.3"     # (11 + 6 + 2) / 3: not the fresh one, not the blank
    assert kpi_value(html, "Leads") == "0"
    body = text(html)
    assert "68 likes, 1 comments, 0 shares" in body      # 10 + 6 + 2 + 50; the blank one adds none


def test_it_says_which_posts_have_no_numbers_and_which_are_too_new_to_compare(client, queue_file):
    seed(queue_file)
    body = text(page(client))
    assert "1 post has no engagement numbers yet." in body and "not counted as zero" in body
    assert "1 recent post is still collecting likes, so it is counted in the totals but not compared" in body


def test_when_everything_is_measured_and_settled_there_is_nothing_to_warn_about(client, queue_file):
    queue_file.write([])
    logged("a")
    body = text(page(client))
    assert "no engagement numbers yet" not in body and "still collecting likes" not in body


def test_the_period_tabs_filter_and_a_junk_period_falls_back_to_thirty_days(client, queue_file):
    queue_file.write([])
    logged("recent", ago={"days": 3})
    logged("month", ago={"days": 20})
    logged("old", ago={"days": 200})
    for period, posts in (("7", "1"), ("30", "2"), ("90", "2"), ("all", "3")):
        assert kpi_value(page(client, f"/analytics?period={period}"), "Posts") == posts, period
    for junk in ("bogus", "<script>", "-5", "0", ""):
        html = page(client, f"/analytics?period={junk}")
        assert kpi_value(html, "Posts") == "2" and re.search(r'aria-current="true">Last 30 days<', html), junk


def test_the_page_is_read_only_and_does_not_change_anything(client, queue_file):
    seed(queue_file)
    before = (config.POSTED_LOG_PATH.read_text(), config.CONTENT_QUEUE_PATH.read_text())
    page(client)
    page(client, "/analytics?period=all")
    assert (config.POSTED_LOG_PATH.read_text(), config.CONTENT_QUEUE_PATH.read_text()) == before


# ---------------------------------------------------------------- comparisons

def test_it_compares_groups_only_when_each_has_enough_posts(client, queue_file):
    queue_file.write([])
    for n in range(3):
        logged(f"t{n}", "tip", likes=12, comments=0, shares=0)
        logged(f"a{n}", "awareness", likes=4, comments=0, shares=0)
    html = page(client)
    body = text(html)
    assert "Tips average 12 (3 posts), against 4 for awareness posts (3 posts)." in body
    assert "only groups with at least 3 posts are compared" in body
    assert len(re.findall(r'<span class="badge badge-posted">Best so far</span>', html)) >= 1
    assert re.search(r"By kind of post.*?Tips\s*<span[^>]*>Best so far", html, re.S)


def test_with_too_few_posts_it_says_nothing_is_comparable_yet(client, queue_file):
    queue_file.write([])
    logged("a")
    logged("b")
    body = text(page(client))
    assert "Nothing to compare yet." in body and "2 posts qualify so far." in body
    assert "Best so far" not in body


def test_every_weekday_is_listed_and_empty_ones_are_dimmed(client, queue_file):
    queue_file.write([])
    logged("a", ago={"days": 8})
    html = page(client)
    section = html.split('id="day-h"', 1)[1].split("</section>", 1)[0]
    assert len(re.findall(r'<li class="bar-row', section)) == 7
    assert len(re.findall(r'<li class="bar-row is-empty', section)) == 6 and "none" in section


def test_the_hours_shown_are_uae_hours(client, queue_file):
    queue_file.write([])
    store.append_log({"timestamp_utc": "2026-09-10T07:00:00+00:00", "id": "a", "type": "tip", "likes": 1,
                      "comments": 0, "shares": 0})
    section = page(client).split('id="hour-h"', 1)[1].split("</section>", 1)[0]
    assert "11:00" in section and "07:00" not in section


def test_the_weekly_view_needs_more_than_one_week(client, queue_file):
    queue_file.write([])
    logged("a", ago={"hours": 30})
    assert "Week by week" not in page(client)
    logged("b", ago={"days": 12})
    html = page(client)
    assert "Week by week" in html and "Mon 7 Sep" in html and "Mon 14 Sep" in html
    week = html.split('id="week-h"', 1)[1].split("</section>", 1)[0]
    assert '<svg class="chart"' in week
    assert re.search(r"<th scope=\"row\">Mon 21 Sep \(so far\)</th>", week) and week.count("(so far)") == 1


def test_poster_language_is_compared_only_once_an_arabic_poster_has_gone_out(client, queue_file):
    queue_file.write([{"id": "a", "type": "tip", "status": "posted", "topic": "A", "poster_language": "en"}])
    logged("a")
    assert "By poster language" not in page(client)
    queue_file.write([{"id": "a", "type": "tip", "status": "posted", "topic": "A", "poster_language": "ar"}])
    assert "By poster language" in page(client) and "Arabic posters" in page(client)


# ---------------------------------------------------------------- the post tables

def test_best_posts_show_title_kind_numbers_leads_and_a_link(client, queue_file):
    seed(queue_file)
    leads.add_lead({"name": "Ahmed", "source": "facebook_post", "post_id": "t1"})
    html = page(client)
    table = html.split("Posts with the most engagement</caption>", 1)[1].split("</table>", 1)[0]
    rows = re.findall(r"<tr>(.*?)</tr>", table, re.S)
    first = text(rows[1])
    assert "Deposit tips" in first and '<span class="badge">Tip</span>' in rows[1]
    assert "10 likes · 1 comment · 0 shares" in first
    assert "11" in first and "1 lead from this post" in first and "Facebook post Deposit tips (opens in a new tab)" in first
    assert 'href="/leads?post=t1"' in rows[1] and 'href="https://www.facebook.com/FB_t1"' in rows[1]
    assert "Sat 12 Sep 12:00" in first
    assert "Caption of fresh" not in table and "Caption of blank" not in table   # too new / not measured: never ranked


def test_a_poster_thumbnail_appears_when_the_poster_file_exists(client, queue_file):
    queue_file.write([])
    logged("a")
    assert "/thumbs/" not in page(client)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(config.OUTPUT_DIR / "20260101-000000_a.png")
    assert 'src="/thumbs/20260101-000000_a.png"' in page(client)


def test_least_engaging_posts_appear_only_with_enough_posts(client, queue_file):
    queue_file.write([])
    for n in range(7):
        logged(f"p{n}", likes=n)
    assert "Least engaging posts" not in page(client)
    logged("p7", likes=7)
    html = page(client)
    assert "Least engaging posts" in html and "Best posts" in html
    weakest = html.split("Posts with the least engagement</caption>", 1)[1].split("</table>", 1)[0]
    assert weakest.count("<tr>") == 1 + 3 and "Caption of p0" in weakest and "Caption of p7" not in weakest


def test_titles_from_the_data_are_escaped(client, queue_file):
    queue_file.write([{"id": "x", "type": "tip", "status": "posted", "topic": "T",
                       "copy_override": {"headline": "<script>alert(1)</script>", "body": "b", "caption": "c",
                                         "hashtags": []}}])
    logged("x")
    html = page(client)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


# ---------------------------------------------------------------- leads

def test_the_leads_section_says_where_leads_came_from_and_how_many_were_tied_to_a_post(client, queue_file):
    queue_file.write([])
    logged("a")
    leads.add_lead({"name": "One", "source": "facebook_post", "post_id": "a"})
    leads.add_lead({"name": "Two", "source": "facebook_post"})
    leads.add_lead({"name": "Three", "source": "call"})
    html = page(client)
    section = html.split('id="src-h"', 1)[1].split("</section>", 1)[0]
    assert "Facebook post" in section and "Phone call" in section
    assert "1 of 3 leads in this period were tied to a post." in text(section)
    assert 'href="/leads?source=facebook_post"' in section
    assert kpi_value(html, "Leads") == "3"


def test_with_no_leads_it_explains_how_to_get_them_attributed(client, queue_file):
    queue_file.write([])
    logged("a")
    assert "No leads logged in this period." in page(client)


def test_a_damaged_leads_file_does_not_take_the_page_down(client, queue_file):
    queue_file.write([])
    logged("a")
    config.LEADS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.LEADS_PATH.write_text("this is not json", encoding="utf-8")
    response = client.get("/analytics")
    assert response.status_code == 200 and "No leads logged in this period." in response.get_data(as_text=True)


# ---------------------------------------------------------------- odd data

def test_a_log_with_junk_numbers_and_dates_still_renders(client, queue_file):
    queue_file.write([])
    logged("ok")
    logged("junk", likes="lots", comments="-1", shares="1e3")
    store.append_log({"timestamp_utc": "yesterday", "id": "x", "type": "tip", "likes": 1, "comments": 1, "shares": 1})
    store.append_log({"timestamp_utc": (NOW - timedelta(days=9)).isoformat(), "id": "weird", "type": "hologram",
                      "likes": 5, "comments": 0, "shares": 0})
    response = client.get("/analytics?period=all")
    body = text(response.get_data(as_text=True))
    assert response.status_code == 200 and kpi_value(response.get_data(as_text=True), "Posts") == "3"
    assert "1 post has no engagement numbers yet." in body and "Hologram" in body


def test_a_post_taken_down_with_undo_is_not_counted(client, queue_file):
    queue_file.write([])
    logged("kept")
    logged("undone", deleted_at="2026-09-20T00:00:00+00:00")
    assert kpi_value(page(client), "Posts") == "1"


# ---------------------------------------------------------------- around the page

def test_it_says_when_the_numbers_were_last_fetched(client, queue_file):
    queue_file.write([])
    logged("a")
    assert "The engagement numbers haven't been fetched yet." in text(page(client))
    analytics.record_refresh(1)
    assert "The engagement numbers were fetched just now." in text(page(client))


@pytest.mark.usefixtures("studio_design")
def test_history_and_performance_are_two_tabs_of_the_same_place(client, queue_file):
    queue_file.write([])
    posts_tab = page(client, "/history")
    assert re.search(r'aria-label="History views">\s*<a href="/history" aria-current="true">Posts</a>\s*'
                     r'<a href="/analytics">Performance</a>', posts_tab)
    perf = page(client)
    assert re.search(r'<a href="/history">Posts</a>\s*<a href="/analytics" aria-current="true">Performance</a>', perf)
    current = re.findall(r'<a class="nav"[^>]*aria-current="page"[^>]*>.*?<span>(.*?)</span>', perf, re.S)
    assert current == ["History"]


def test_refresh_engagement_from_this_page_comes_back_to_it(client, queue_file, monkeypatch):
    queue_file.write([])
    monkeypatch.setattr(refresh_metrics, "refresh", lambda log=print: (log("Refreshed 2 post(s)."), 2)[1])
    assert 'name="next" value="analytics"' in page(client)
    response = client.post("/run/refresh-metrics", data={"csrf_token": csrf(client), "next": "analytics"})
    assert response.status_code == 302 and response.headers["Location"].endswith("/analytics")
    assert client.post("/run/refresh-metrics", data={"next": "analytics"}).status_code == 403


def test_the_page_names_the_limits_of_the_numbers(client, queue_file):
    queue_file.write([])
    logged("a")
    body = text(page(client))
    assert "4 likes, 1 comments, 0 shares" in body        # the Engagement card's own breakdown
    assert "at least 2 days old" in body


# ---------------------------------------------------------------- the stat cards and the weekly chart

def kpis(html):
    return html.split('class="kpis"', 1)[1].split("</section>", 1)[0]


def test_the_stat_cards_show_all_four_numbers(client, queue_file):
    seed(queue_file)
    section = kpis(page(client))
    assert "Posts" in section and "Engagement" in section and "Average per post" in section and "Leads" in section


def test_the_stat_cards_show_the_full_totals_and_hints(client, queue_file):
    seed(queue_file)
    section = text(kpis(page(client)))
    assert "5" in section and "69" in section and "6.3" in section and "0" in section   # posts/engagement/avg/leads
    assert "68 likes, 1 comments, 0 shares" in section
    assert "3 post" in section                                                          # comparable posts hint


def test_deltas_appear_against_the_previous_period_but_never_for_all_time(client, queue_file):
    queue_file.write([])
    logged("this_week", ago={"days": 2}, likes=10, comments=0, shares=0)     # in the last 7 days
    logged("last_week", ago={"days": 10}, likes=4, comments=0, shares=0)     # in the 7 days before that
    html = page(client, "/analytics?period=7")
    section = kpis(html)
    assert re.search(r'class="delta delta-up"[^>]*title="4 in the previous 7 days"', section)
    assert section.count("compared with the previous 7 days") >= 2          # posts and engagement both have one
    all_time = kpis(page(client, "/analytics?period=all"))
    assert "delta" not in all_time and "compared with the previous" not in all_time


def test_the_weekly_chart_is_an_image_with_a_text_summary_and_the_numbers_behind_it_are_available(client, queue_file):
    queue_file.write([])
    logged("a", ago={"hours": 30})
    logged("b", ago={"days": 12})
    html = page(client)
    week = html.split('id="week-h"', 1)[1].split("</section>", 1)[0]
    assert '<svg class="chart"' in week and 'role="img" aria-labelledby="week-title"' in week
    assert "<ul class=\"bars\">" not in week
    table = re.search(r'<div class="sr-only"><table><caption>Posts and engagement.*?</table></div>', week, re.S)
    assert table and 'scope="col">Not measured yet<' in table.group(0)


def test_the_page_still_reads_and_writes_nothing(client, queue_file):
    seed(queue_file)
    before = (config.POSTED_LOG_PATH.read_text(), config.CONTENT_QUEUE_PATH.read_text())
    page(client)
    page(client, "/analytics?period=all")
    assert (config.POSTED_LOG_PATH.read_text(), config.CONTENT_QUEUE_PATH.read_text()) == before


# ---------------------------------------------------------------- which looks work best

def test_the_looks_section_shows_once_something_has_been_posted(client):
    assert "Which looks work best" not in page(client)  # nothing posted: the page's empty state instead
    logged("a", poster_template="glass", poster_theme="orange", poster_font="arial")
    assert "Which looks work best" in page(client)


def test_the_looks_section_explains_why_there_is_nothing_to_compare_yet(client):
    logged("old")  # from before looks were recorded
    body = text(page(client))
    assert "Every post now records its layout, colour theme and font" in body
    assert "always use the brand look" in body  # tests run in "brand" mode: every post would look the same
    logged("a", poster_template="glass", poster_theme="orange", poster_font="arial")
    store.set_setting("poster_style", "rotate")
    body = text(page(client))
    assert "1 post has recorded its look so far, all with the same layout" in body
    assert "always use the brand look" not in body


def test_the_looks_section_compares_layouts_themes_and_fonts(client):
    for n in range(3):
        logged(f"e{n}", likes=10, poster_template="editorial", poster_theme="ocean", poster_font="georgia")
        logged(f"g{n}", likes=2, poster_template="glass", poster_theme="orange", poster_font="arial")
    logged("old")
    html = page(client)
    body = text(html)
    for heading in ("By layout", "By colour theme", "By font"):
        assert heading in body
    assert "Listings earn differently" in body and "Listings by layout" not in body  # no listings posted
    assert "Editorial" in body and "Ocean Blue" in body and "Georgia" in body
    assert "Posters with the Editorial layout average 11 (3 posts)" in body
    assert "6 of the 7 posts in this period" in body
