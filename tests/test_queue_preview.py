"""The Queue's health strip and list view, and the four-week calendar on the Calendar tab: ways to see what goes out
when, honest about being a forecast."""
import html as htmllib
import re
from datetime import datetime, timedelta

import pytest
from PIL import Image

import config
import dashboard_app
import schedule
import setup_check
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)               # Tuesday noon: today's 11:00 run has passed
SAVED = {"headline": "Get your deposit back", "body": "Document it.", "caption": "A caption.", "hashtags": []}
CRON = ['0 11,16 * * * cd "/x" && .venv/bin/python run_cycle.py >> logs/cron.log 2>&1']


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)
    monkeypatch.setattr(schedule, "local_tz", lambda: UAE)  # as if this Mac is set to the UAE, like the real one
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])
    monkeypatch.setattr(setup_check, "_port_open", lambda host, port: False)


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path):
    return client.get(path).get_data(as_text=True)


def text(html):
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def poster_for(item_id):
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(config.OUTPUT_DIR / f"20260101-120000_{item_id}.png")


def pending(item_id, poster=True, **extra):
    if poster:
        poster_for(item_id)
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            "copy_override": dict(SAVED), **extra}


def strip(html):
    found = re.findall(r'<span class="qs-num[^"]*">(.*?)</span>\s*<span class="qs-lbl">(?:<svg.*?</svg>)?(.*?)</span>',
                       html, re.S)
    return {label: value for value, label in found} | {
        label: value for label, value in re.findall(r'<span class="qs-lbl">(?:<svg.*?</svg>)?(Next run)</span>\s*'
                                                    r'<span class="qs-num qs-when">(.*?)</span>', html, re.S)}


# ---------------------------------------------------------------- the health strip and the view switcher are always there

def test_the_queue_always_shows_the_health_strip_and_the_view_switcher_with_grid_as_the_default(client, queue_file):
    queue_file.write([pending("a"), pending("b")])
    html = page(client, "/queue")
    assert 'class="qstrip"' in html and 'aria-label="How to show the queue"' in html and 'class="grid"' in html
    assert re.search(r'<a href="[^"]*"[^>]*aria-current="true"[^>]*>.*?Grid', html, re.S)
    assert "qlist" not in html and 'class="cal"' not in html


def test_the_chosen_view_stays_on_while_you_filter_search_and_page_around(client, queue_file):
    queue_file.write([pending(f"p{n}") for n in range(30)])
    html = page(client, "/queue?view=list&status=pending")
    links = re.findall(r'href="(/queue\?[^"]*)"', html)
    assert links and all("view=list" in htmllib.unescape(link) for link in links if "item=" in link or "page=" in link)
    assert re.search(r'name="back" value="[^"]*view=list', html)                   # so do the bulk actions


def test_an_unknown_view_falls_back_to_the_grid(client, queue_file):
    queue_file.write([pending("a")])
    assert 'class="grid"' in page(client, "/queue?view=nonsense")
    assert 'class="grid"' in page(client, "/queue?view=%3Cscript%3E")


# ---------------------------------------------------------------- the health strip

def test_the_strip_says_what_is_ready_scheduled_held_and_missing(client, queue_file, monkeypatch):
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A",
          "copy_override": dict(SAVED)}
    later = (NOW + timedelta(days=2)).isoformat(timespec="minutes")
    queue_file.write([pending("a"), pending("b"), pending("no-poster", poster=False), ad,
                      {**pending("timed"), "scheduled_for": later}])
    html = page(client, "/queue")
    found = strip(html)
    assert (found["Ready to go out"], found["Scheduled"], found["Held back"], found["Need a poster"]) == (
        "3", "1", "1", "2")
    assert found["Next run"] == "today at 16:00"
    body = text(html)
    assert "about 2 days at 2 a day" in body and "next Thu 24 Sep, 12:00" in body and "1 need a permit" in body
    assert "in 4 h · 11:00 and 16:00 daily (assumed: no schedule found on this Mac)" in body


def test_when_a_posting_job_is_found_the_run_times_are_its_own_and_not_assumed(client, queue_file, monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab", lambda: ['30 9 * * * python run_cycle.py'])
    queue_file.write([pending("a")])
    body = text(page(client, "/queue"))
    assert "09:30 daily" in body and "assumed" not in body
    assert strip(page(client, "/queue"))["Next run"] == "tomorrow at 09:30"


def test_a_failed_post_gets_its_own_card_and_links_to_the_failures(client, queue_file):
    queue_file.write([pending("a"), {**pending("f"), "status": "failed", "attempts": 3}])
    html = page(client, "/queue")
    assert strip(html)["Failed"] == "1"
    assert re.search(r'<a class="qs is-bad" href="[^"]*status=failed', html)
    queue_file.write([pending("a")])
    assert "Failed" not in strip(page(client, "/queue"))                # no card at all when nothing failed


def test_an_empty_queue_has_a_strip_of_zeros_and_says_nothing_is_ready(client, queue_file):
    queue_file.write([])
    found = strip(page(client, "/queue"))
    assert (found["Ready to go out"], found["Scheduled"], found["Held back"], found["Need a poster"]) == ("0",) * 4
    assert "nothing with saved text and a poster" in text(page(client, "/queue"))


# ---------------------------------------------------------------- the list view

def test_the_list_has_a_row_per_post_with_its_expected_time_and_flags(client, queue_file):
    later = (NOW + timedelta(days=3)).isoformat(timespec="minutes")
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A",
          "copy_override": dict(SAVED)}
    queue_file.write([pending("a"), pending("b"), {**pending("timed"), "scheduled_for": later}, ad,
                      {"id": "gone", "type": "tip", "status": "posted", "topic": "Old",
                       "posted_at": "2026-09-01T08:00:00+00:00"}])
    html = page(client, "/queue?view=list")
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html.split("<tbody>", 1)[1].split("</tbody>", 1)[0], re.S)
    assert len(rows) == 5
    by_title = {re.search(r"<strong[^>]*>(.*?)</strong>", r).group(1): text(r) for r in rows}
    assert any("Today, 16:00 next up" in t for t in by_title.values())
    assert any("Tomorrow, 11:00 expected, in queue order" in t for t in by_title.values())
    assert any("Fri 25 Sep, 12:00 its own time" in t for t in by_title.values())
    assert any("2026-09-01 posted" in t for t in by_title.values())
    assert "No permit" in by_title["Flat"] and "not expected yet" in by_title["Flat"]


def test_list_rows_keep_the_bulk_selection_and_the_click_to_inspect_behaviour(client, queue_file):
    queue_file.write([pending("a"), pending("b")])
    html = page(client, "/queue?view=list&item=b")
    assert html.count('class="card-select row-select"') == 2 and 'name="ids" value="b"' in html
    assert re.search(r'<a class="card-link row-link" href="[^"]*item=b[^"]*" aria-current="true"', html)
    assert '<tr class="is-selected">' in html and "data-bulk-bar" in html and 'action="/queue/bulk"' in html


def test_the_list_still_offers_the_inspector_for_the_selected_post(client, queue_file):
    queue_file.write([pending("a")])
    html = page(client, "/queue?view=list")
    assert '<aside class="inspector"' in html and 'action="/queue/a/post-now"' in html


# ---------------------------------------------------------------- the calendar (Posts > Calendar)

def cells(html):
    return re.findall(r'<td class="cal-cell[^"]*"[^>]*>(.*?)</td>', html, re.S)


def test_the_calendar_shows_four_weeks_and_places_pending_posts_in_queue_order(client, queue_file):
    queue_file.write([pending(c) for c in "abcde"])
    html = page(client, "/schedule")
    assert len(cells(html)) == 28 and html.count("<tr>") == 5                # the header row and four weeks
    assert 'class="cal-cell is-past"' in html and html.count("is-today") == 1
    today = cells(html)[1]
    assert "16:00" in today and "11:00" not in today and "Topic a" not in today       # placed by headline, not topic
    body = text(html)
    assert "A forecast, not a promise." in body and "11:00 and 16:00, assumed because no schedule was found" in body
    assert len(re.findall(r'<li class="pchip pchip-queue"[ >]', html)) == 5                      # (the legend has one more, as an example)


def test_the_calendar_uses_the_run_times_found_on_this_computer(client, queue_file, monkeypatch):
    monkeypatch.setattr(setup_check, "_crontab", lambda: CRON[:0] + ['0 9 * * * cd /x && python run_cycle.py'])
    queue_file.write([pending("a"), pending("b")])
    body = text(page(client, "/schedule"))
    assert "(09:00" in body and "assumed" not in body


def test_a_post_with_its_own_time_is_marked_as_such_and_a_posted_one_appears_on_its_day(client, queue_file):
    queue_file.write([pending("timed", scheduled_for=(NOW + timedelta(days=1, hours=6)).isoformat(timespec="minutes")),
                      {"id": "out", "type": "tip", "status": "posted", "topic": "Out",
                       "posted_at": (NOW - timedelta(days=1)).astimezone().isoformat()}])
    html = page(client, "/schedule")
    assert re.search(r'<li class="pchip pchip-scheduled"[ >]', html) and '<li class="pchip pchip-posted">' in html
    assert "18:00" in cells(html)[2] and "(scheduled)" in cells(html)[2] and "(posted)" in cells(html)[0]


def test_held_back_posts_are_listed_under_the_calendar_and_not_on_it(client, queue_file):
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Studio in Ajman", "price": "1", "location": "A",
          "copy_override": {**SAVED, "headline": "Studio in Ajman"}}
    queue_file.write([pending("ok"), ad])
    html = page(client, "/schedule")
    held = html.split('id="held-h"', 1)[1].split("</section>", 1)[0]
    assert "Held back (1)" in text(held) and "Studio in Ajman" in held and ">Permit</span>" in held
    assert "Studio in Ajman" not in "".join(cells(html))


def test_calendar_chips_link_to_the_post_and_are_escaped(client, queue_file):
    queue_file.write([pending("a", copy_override={**SAVED, "headline": "<script>alert(1)</script>"})])
    html = page(client, "/schedule")
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert re.search(r'href="/queue\?item=a"', html)


def test_the_calendar_has_a_full_date_for_a_screen_reader_in_every_cell(client, queue_file):
    queue_file.write([pending("a")])
    html = page(client, "/schedule")
    assert "Tuesday 22 September, today" in text(html) and "Monday 21 September" in text(html)
    assert 'aria-hidden="true">Tue </span>' in html and "Posts by day for the next four weeks" in html


def test_the_calendar_says_when_more_pending_posts_come_after_the_four_weeks(client, queue_file):
    queue_file.write([pending(f"p{n}", poster=False) for n in range(60)])
    assert "7 more pending posts come after these four weeks." in text(page(client, "/schedule"))


def test_the_calendar_is_its_own_tab_and_the_queue_has_no_calendar_view(client, queue_file):
    queue_file.write([pending("a")])
    queue = page(client, "/queue")
    assert "Calendar</a>" not in queue.split("<main", 1)[1] and 'class="cal"' not in queue
    assert 'class="cal"' in page(client, "/schedule")


def test_every_view_reads_and_writes_nothing(client, queue_file):
    queue_file.write([pending("a"), pending("b")])
    before = config.CONTENT_QUEUE_PATH.read_bytes()
    for path in ("/queue", "/queue?view=list", "/schedule"):
        assert client.get(path).status_code == 200
    assert config.CONTENT_QUEUE_PATH.read_bytes() == before
    assert not config.SETUP_CHECK_PATH.exists() and not config.LEADS_PATH.exists()
