"""Scheduling in the dashboard: setting a time, seeing what waits, the Schedule page and its batch tool."""
import html as htmllib
import re
from datetime import datetime, timedelta

import pytest

import dashboard_app
import schedule
import store

UAE = schedule.UAE
NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)  # a Tuesday, noon in the UAE


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)
    monkeypatch.setattr(schedule, "local_tz", lambda: UAE)  # as if this Mac is set to the UAE, like the real one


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


def page(client, path="/queue"):
    return client.get(path).get_data(as_text=True)


def at(days=0, hours=0, minutes=0):
    return (NOW + timedelta(days=days, hours=hours, minutes=minutes)).isoformat(timespec="minutes")


def tip(item_id="t1", when=None, **extra):
    item = {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}
    if when is not None:
        item["scheduled_for"] = when
    return item


def inspector(client, item_id):
    return page(client, f"/queue?item={item_id}").split('<aside class="inspector"', 1)[1].split("</aside>", 1)[0]


def card(client, item_id):
    html = page(client)
    return re.search(rf'<article class="card[^"]*" data-item-id="{item_id}">.*?</article>', html, re.S).group(0)


# ---------------------------------------------------------------- seeing a schedule

def test_a_scheduled_post_shows_its_time_on_the_card_and_is_not_next_up(client, queue_file):
    queue_file.write([tip("later", at(days=1)), tip("plain")])
    assert "Tomorrow, 12:00" in card(client, "later") and "Next up" not in card(client, "later")
    assert "Next up" in card(client, "plain") and "badge-info\">" in card(client, "later")


@pytest.mark.parametrize("when, text, colour", [(at(minutes=-5), "Due now", "badge-posting"),
                                                (at(hours=-30), "Missed its time", "badge-failed"),
                                                ("soon", "Bad time", "badge-failed")])
def test_the_card_badge_says_when_a_post_is_due_or_missed(client, queue_file, when, text, colour):
    queue_file.write([tip("x", when)])
    assert f'<span class="badge {colour}">' in card(client, "x") and text in card(client, "x")


def test_a_post_without_a_schedule_has_no_schedule_badge_or_remove_button(client, queue_file):
    queue_file.write([tip("x")])
    assert "Tomorrow" not in card(client, "x") and "Due now" not in card(client, "x")
    assert "Remove schedule" not in inspector(client, "x")


def test_the_inspector_explains_the_schedule_and_offers_to_remove_it(client, queue_file):
    queue_file.write([tip("x", at(days=1))])
    html = inspector(client, "x")
    assert "Scheduled for Tomorrow, 12:00 (UAE time). It won&#39;t go out before then." in html
    assert "Remove schedule" in html and "/queue/x/unschedule" in html
    assert 'type="datetime-local" name="scheduled_for" value="2026-09-23T12:00"' in html


def test_a_missed_post_is_flagged_as_an_error_with_what_to_do(client, queue_file):
    queue_file.write([tip("x", at(hours=-30))])
    html = inspector(client, "x")
    assert "notice-error" in html and "passed more than 24 hours ago" in html and "use Post now" in html


def test_the_time_field_appears_for_drafts_and_pending_posts_only(client, queue_file):
    queue_file.write([tip("p"), {**tip("d"), "status": "draft"}, {**tip("s"), "status": "posted"},
                      {**tip("f"), "status": "failed"}])
    for item_id, shown in (("p", True), ("d", True), ("s", False), ("f", False)):
        assert ('name="scheduled_for"' in inspector(client, item_id)) is shown, item_id


def test_post_now_stays_available_on_a_scheduled_post(client, queue_file):
    queue_file.write([tip("x", at(days=2))])
    assert "/queue/x/post-now" in inspector(client, "x")


def test_the_queue_warns_about_missed_posts_and_links_to_the_schedule(client, queue_file):
    queue_file.write([tip("a", at(hours=-30)), tip("b", at(hours=-40)), tip("c", at(days=1))])
    html = page(client)
    assert "2 scheduled posts missed their time</strong> and were not posted late" in html and 'href="/schedule"' in html
    queue_file.write([tip("a", at(hours=-30))])
    assert "1 scheduled post missed its time</strong> and was not posted late" in page(client)
    queue_file.write([tip("a", at(days=1))])
    assert "missed" not in page(client).split('class="page-head"', 1)[1].split("queue-layout", 1)[0]


def chip(html, item_id):
    """A post's card in Home's week, or None."""
    found = re.search(rf'<a class="plan-post[^"]*" href="/queue\?item={item_id}">.*?</a>', html, re.S)
    return found.group(0) if found else None


def test_home_places_scheduled_posts_and_counts_missed_ones(client, queue_file):
    queue_file.write([tip("a", at(days=1)), tip("b", at(days=3)), tip("c", at(minutes=-1)), tip("d", at(hours=-30))])
    html = page(client, "/")
    assert 'class="plan-post is-next' in chip(html, "c")             # due now: the next pick
    assert "12:00" in chip(html, "a") and "Set time" in chip(html, "a")   # waiting: shown at its own time
    assert chip(html, "d") is None                                    # missed by more than a day: not posted late
    assert re.search(r'href="/schedule">.*?1 scheduled post missed its time', html, re.S)
    queue_file.write([tip("a")])
    html = page(client, "/")
    assert "missed its time" not in html


def test_home_shows_a_post_waiting_for_its_time_on_its_day_and_not_today(client, queue_file):
    queue_file.write([tip("later", at(days=1))])
    html = page(client, "/")
    today = re.search(r'<li class="plan-day is-today"[^>]*>.*?</li>', html, re.S).group(0)
    assert "Nothing planned" in today and "later" not in today
    assert "12:00" in chip(html, "later")


# ---------------------------------------------------------------- setting a time

def test_the_add_dialog_asks_for_an_optional_time_for_every_kind_of_post(client, queue_file):
    queue_file.write([])
    dialog = page(client).split('<dialog id="add-dialog"', 1)[1].split("</dialog>", 1)[0]
    # a top-level sibling of the per-type field groups, so it is shown whatever kind of post is chosen
    assert re.search(r'</div>\n\n    <div class="field">\n      <label for="add-scheduled">', dialog)
    assert 'type="datetime-local" name="scheduled_for"' in dialog.split('for="add-scheduled"', 1)[1]


def test_adding_a_post_with_a_time_saves_it_in_uae_time(client, queue_file):
    queue_file.write([])
    response = post(client, "/queue/add", type="tip", topic="A tip", scheduled_for="2026-09-24T18:00")
    assert response.status_code == 302
    assert queue_file.read()[0]["scheduled_for"] == "2026-09-24T18:00+04:00"
    assert "Scheduled for Thu 24 Sep, 18:00 (UAE time)." in notices(client.get("/queue"))[0]


def test_adding_a_listing_with_a_time_keeps_it_as_a_draft_with_the_time(client, queue_file):
    queue_file.write([])
    post(client, "/queue/add", type="listing", title="Flat", price="AED 1", location="Ajman",
         scheduled_for="2026-09-24T18:00")
    saved = queue_file.read()[0]
    assert saved["status"] == "draft" and saved["scheduled_for"] == "2026-09-24T18:00+04:00"


def test_adding_a_post_without_a_time_saves_no_schedule(client, queue_file):
    queue_file.write([])
    post(client, "/queue/add", type="tip", topic="A tip", scheduled_for="")
    assert "scheduled_for" not in queue_file.read()[0]


@pytest.mark.parametrize("typed, why", [("2026-09-20T18:00", "already passed"), ("nonsense", "valid date and time"),
                                        ("2031-01-01T10:00", "more than a year")])
def test_adding_a_post_with_a_bad_time_is_refused_and_keeps_what_was_typed(client, queue_file, typed, why):
    queue_file.write([])
    response = post(client, "/queue/add", type="tip", topic="A tip", scheduled_for=typed)
    html = response.get_data(as_text=True)
    assert response.status_code == 400 and why in html and queue_file.read() == []
    assert 'name="scheduled_for" value="' + typed + '"' in html


def test_editing_sets_changes_and_clears_a_time(client, queue_file):
    queue_file.write([tip("x")])
    post(client, "/queue/x/edit", topic="Topic x", scheduled_for="2026-09-25T09:30")
    assert queue_file.read()[0]["scheduled_for"] == "2026-09-25T09:30+04:00"
    assert notices(client.get("/queue")) == ["Saved x.",
                                             "Scheduled for Fri 25 Sep, 09:30 (UAE time). It won't go out before then."]
    post(client, "/queue/x/edit", topic="Topic x", scheduled_for="2026-09-26T09:30")
    assert queue_file.read()[0]["scheduled_for"] == "2026-09-26T09:30+04:00"
    post(client, "/queue/x/edit", topic="Topic x", scheduled_for="")
    assert "scheduled_for" not in queue_file.read()[0]


def test_editing_with_a_past_time_is_refused_and_changes_nothing(client, queue_file):
    queue_file.write([tip("x", at(days=1))])
    response = post(client, "/queue/x/edit", topic="Changed", scheduled_for="2026-09-20T18:00")
    assert response.status_code == 302
    assert "already passed" in notices(client.get("/queue"))[0]
    saved = queue_file.read()[0]
    assert saved["scheduled_for"] == at(days=1) and saved["topic"] == "Topic x"


def test_saving_other_details_keeps_a_time_that_has_since_come(client, queue_file):
    """Its time has arrived and it is waiting for the next run: editing the topic must not fail on 'in the past'."""
    queue_file.write([tip("x", at(hours=-2))])
    post(client, "/queue/x/edit", topic="Better topic", scheduled_for=at(hours=-2)[:16])
    saved = queue_file.read()[0]
    assert saved["topic"] == "Better topic" and saved["scheduled_for"] == at(hours=-2)


def test_saving_an_empty_time_field_does_not_drop_a_time_the_form_could_not_show(client, queue_file):
    queue_file.write([tip("x", "soon")])
    post(client, "/queue/x/edit", topic="Topic x", scheduled_for="")
    assert queue_file.read()[0]["scheduled_for"] == "soon"   # only "Remove schedule" clears an unreadable time


def test_a_forged_time_on_a_posted_post_is_ignored(client, queue_file):
    queue_file.write([{**tip("x"), "status": "posted"}])
    post(client, "/queue/x/edit", topic="Topic x", scheduled_for="2026-09-25T09:30")
    assert "scheduled_for" not in queue_file.read()[0]


def test_setting_a_draft_to_pending_and_a_time_in_one_save_works(client, queue_file):
    queue_file.write([{**tip("x"), "status": "draft"}])
    post(client, "/queue/x/edit", topic="Topic x", status="pending", scheduled_for="2026-09-25T09:30")
    saved = queue_file.read()[0]
    assert saved["status"] == "pending" and saved["scheduled_for"] == "2026-09-25T09:30+04:00"


# ---------------------------------------------------------------- removing a time

def test_remove_schedule_clears_it_and_the_post_goes_back_to_its_normal_turn(client, queue_file):
    queue_file.write([tip("x", at(days=1))])
    response = post(client, "/queue/x/unschedule")
    assert response.status_code == 302 and response.headers["Location"].endswith("/queue?item=x")
    assert "scheduled_for" not in queue_file.read()[0]
    assert "Schedule removed from x." in notices(client.get("/queue"))[0]
    post(client, "/queue/x/unschedule")
    assert "had no schedule to remove" in notices(client.get("/queue"))[0]


def test_remove_schedule_from_the_schedule_page_returns_to_it(client, queue_file):
    queue_file.write([tip("x", at(days=1))])
    response = post(client, "/queue/x/unschedule", next="schedule")
    assert response.headers["Location"].endswith("/schedule")


def test_the_schedule_routes_need_the_csrf_token_and_a_real_id(client, queue_file):
    queue_file.write([tip("x", at(days=1))])
    for url in ("/queue/x/unschedule", "/schedule/clear", "/schedule/spread"):
        assert client.post(url).status_code == 403, url
        assert client.post(url, headers={"Origin": "http://evil.example"},
                           data={"csrf_token": csrf(client)}).status_code == 403, url
    assert queue_file.read()[0]["scheduled_for"] == at(days=1)
    assert post(client, "/queue/..%2Fx/unschedule").status_code == 404


# ---------------------------------------------------------------- the Schedule page

def test_the_page_groups_posts_by_day_and_separates_the_rest(client, queue_file):
    queue_file.write([tip("today", at(hours=3)), tip("tomorrow", at(days=1)), tip("later", "2026-09-27T08:00+04:00"),
                      tip("late", at(hours=-30)), tip("open1"), tip("open2"),
                      {**tip("dr", at(days=2)), "status": "draft"}, {**tip("done"), "status": "posted"}])
    html = page(client, "/schedule")
    assert html.index('id="stale-heading"') < html.index('id="coming-heading"') < html.index('id="open-heading"')
    days = re.findall(r'<h3 id="day-\d+">(.*?)</h3>', html)
    assert days == ["Today", "Tomorrow", "Thursday 24 September", "Sunday 27 September"]
    assert re.search(r'sched-time mono">15:00</span>', html) and "Draft: won't post yet" in html
    assert "Not scheduled (2)" in html and 'value="open1"' in html and 'value="open2"' in html
    assert 'value="done"' not in html and 'value="today"' not in html
    stale = html.split('id="stale-heading"', 1)[1].split('id="coming-heading"', 1)[0]
    assert "Topic late" in stale and "Missed" in stale and "/queue/late/unschedule" in stale


def test_the_page_offers_a_sensible_first_time_and_will_not_accept_the_past(client, queue_file):
    queue_file.write([tip("a")])
    html = page(client, "/schedule")
    assert 'name="start" value="2026-09-23T18:00" min="2026-09-22T12:00" required' in html
    assert re.search(r'<option value="1">every day</option>.*<option value="7">every week</option>', html, re.S)


def test_the_suggested_first_time_follows_the_last_scheduled_post_so_a_batch_never_double_books(client, queue_file):
    queue_file.write([tip("a"), tip("booked1", "2026-09-25T18:00+04:00"), tip("booked2", "2026-09-27T09:00+04:00")])
    html = page(client, "/schedule")
    assert 'name="start" value="2026-09-28T18:00"' in html
    assert "suggested is the day after your last scheduled post (Sun 27 Sep, 09:00)" in html
    queue_file.write([tip("a"), tip("soon", at(hours=3))])         # earlier than tomorrow evening: no change
    html = page(client, "/schedule")
    assert 'name="start" value="2026-09-23T18:00"' in html and "day after your last scheduled post" not in html


def test_an_empty_page_says_so_and_does_not_break(client, queue_file):
    queue_file.write([])
    html = page(client, "/schedule")
    assert "Nothing is scheduled yet" in html and "Every pending post has a time" in html
    assert 'id="stale-heading"' not in html and "Remove all schedules" not in html


def test_the_page_explains_that_a_post_goes_out_at_the_next_run_after_its_time(client, queue_file):
    queue_file.write([])
    html = page(client, "/schedule")
    assert "never goes out <em>before</em> its time; it goes out when the posting job next runs after it" in html and "--scheduled-only" in html
    assert "it is Tuesday 22 September, 12:00 now" in html


def test_the_calendar_is_a_tab_of_posts(client, queue_file):
    queue_file.write([])
    html = page(client, "/schedule")
    assert 'aria-current="true">Posts' in html and 'aria-current="page">Calendar' in html
    assert 'href="/schedule">Calendar</a>' in page(client, "/queue")


# ---------------------------------------------------------------- the batch tool

def spread(client, ids, **extra):
    return post(client, "/schedule/spread", ids=ids, **{"start": "2026-09-23T18:00", "every": "1", **extra})


def test_spreading_schedules_the_ticked_posts_one_per_gap_in_queue_order(client, queue_file):
    queue_file.write([tip("a"), tip("b"), tip("c"), tip("d")])
    response = spread(client, ["c", "a", "b"], every="2")
    assert response.status_code == 302 and response.headers["Location"].endswith("/schedule")
    assert [i.get("scheduled_for") for i in queue_file.read()] == [
        "2026-09-23T18:00+04:00", "2026-09-25T18:00+04:00", "2026-09-27T18:00+04:00", None]
    assert ("Scheduled 3 posts: the first Tomorrow, 18:00, the last Sun 27 Sep, 18:00." ==
            notices(client.get("/schedule"))[0])


def test_spreading_one_post_says_so_in_the_singular(client, queue_file):
    queue_file.write([tip("a")])
    spread(client, ["a"])
    assert notices(client.get("/schedule"))[0] == "Scheduled 1 post: the first Tomorrow, 18:00."


@pytest.mark.parametrize("data, why", [
    ({"start": ""}, "Choose when the first post should go out."),
    ({"start": "2026-09-20T18:00"}, "already passed"),
    ({"start": "garbage"}, "valid date and time"),
    ({"every": "0"}, "between every day and every 30 days"),
    ({"every": "x"}, "between every day and every 30 days"),
    ({"every": "99"}, "between every day and every 30 days"),
])
def test_spreading_with_bad_input_says_why_and_changes_nothing(client, queue_file, data, why):
    queue_file.write([tip("a"), tip("b")])
    post(client, "/schedule/spread", ids=["a", "b"], **{"start": "2026-09-23T18:00", "every": "1", **data})
    assert why in notices(client.get("/schedule"))[0]
    assert all("scheduled_for" not in i for i in queue_file.read())


def test_spreading_with_nothing_ticked_asks_for_a_post(client, queue_file):
    queue_file.write([tip("a")])
    post(client, "/schedule/spread", start="2026-09-23T18:00", every="1")
    assert notices(client.get("/schedule"))[0] == "Tick at least one post first."


def test_spreading_skips_posted_and_unknown_posts_and_reports_them(client, queue_file):
    queue_file.write([tip("a"), {**tip("done"), "status": "posted"}])
    spread(client, ["a", "done", "ghost", "../x"])
    (message,) = notices(client.get("/schedule"))
    assert message.startswith("Scheduled 1 post:") and "done (it is posted" in message and "ghost (not in the queue)" in message
    assert "../x" not in message   # an id that isn't shaped like one is dropped before it reaches anything
    assert "scheduled_for" not in queue_file.read()[1]


def test_removing_every_schedule_at_once(client, queue_file):
    queue_file.write([tip("a", at(days=1)), tip("b"), tip("c", at(days=2))])
    post(client, "/schedule/clear")
    assert all("scheduled_for" not in i for i in queue_file.read())
    assert "Removed the schedule from 2 posts." in notices(client.get("/schedule"))[0]
    post(client, "/schedule/clear")
    assert "No post had a schedule." in notices(client.get("/schedule"))[0]


def test_a_scheduled_post_goes_out_through_the_dashboards_own_next_up(client, queue_file):
    """The dashboard's idea of 'next up' is the same as the posting cycle's, so what it shows is what will post."""
    queue_file.write([tip("plain"), tip("due", at(minutes=-1))])
    assert "Next up" in card(client, "due") and "Next up" not in card(client, "plain")
    assert store.peek_next(eligible=dashboard_app.common.gates.eligible)["id"] == "due"
