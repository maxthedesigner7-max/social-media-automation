"""Moving a post to another day: dragging it on the Calendar or Home, or its Move button, gives it its own time."""
import re
from datetime import datetime, timedelta

import pytest

import dashboard_app
import schedule
import setup_check
import store
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)          # a Tuesday, noon in the UAE


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)
    monkeypatch.setattr(setup_check, "_crontab", lambda: [])


@pytest.fixture
def client():
    dashboard_app.core._FAILED_LOGINS.clear()
    dashboard_app.app.config["TESTING"] = True
    return dashboard_app.app.test_client()


def page(client, path):
    return client.get(path).get_data(as_text=True)


def move(client, item_id, **data):
    client.get("/")
    with client.session_transaction() as s:
        token = s["csrf"]
    return client.post(f"/queue/{item_id}/move", data={"csrf_token": token, **data})


def notices(client):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", " ".join(
        re.findall(r'<div class="notice-body">(.*?)</div>', page(client, "/schedule"), re.S))))


def item(queue_file, item_id="t1", **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}


# ---------------------------------------------------------------- the rule

def test_a_post_gets_its_own_time(queue_file):
    queue_file.write([item(queue_file)])
    saved = schedule.set_time("t1", "2026-09-25T16:00")
    assert saved["scheduled_for"] == "2026-09-25T16:00+04:00" == store.find_item(store.load_queue(), "t1")["scheduled_for"]


@pytest.mark.parametrize("value, why", [
    ("2026-09-22T09:00", "already passed"), ("2027-10-01T09:00", "more than a year"), ("soon", "isn't a valid"),
    ("", "Choose a day and a time")])
def test_a_time_that_cannot_be_used_changes_nothing(queue_file, value, why):
    queue_file.write([item(queue_file)])
    with pytest.raises(schedule.ScheduleError, match=why):
        schedule.set_time("t1", value)
    assert "scheduled_for" not in store.find_item(store.load_queue(), "t1")


def test_only_drafts_and_pending_posts_can_be_moved(queue_file):
    queue_file.write([item(queue_file, "p", status="posted"), item(queue_file, "d", status="draft")])
    with pytest.raises(schedule.ScheduleError, match="only drafts and pending posts"):
        schedule.set_time("p", "2026-09-25T11:00")
    with pytest.raises(schedule.ScheduleError, match="isn't in the queue"):
        schedule.set_time("gone", "2026-09-25T11:00")
    assert schedule.set_time("d", "2026-09-25T11:00")["scheduled_for"].startswith("2026-09-25T11:00")


# ---------------------------------------------------------------- the route

def test_moving_saves_the_time_says_so_and_goes_back_where_it_came_from(client, queue_file):
    queue_file.write([item(queue_file)])
    response = move(client, "t1", date="2026-09-24", time="16:00", next="home")
    assert response.status_code == 302 and response.headers["Location"].endswith("/")
    assert store.find_item(store.load_queue(), "t1")["scheduled_for"] == "2026-09-24T16:00+04:00"
    assert "Moved “Topic t1” to" in notices(client)
    assert move(client, "t1", date="2026-09-25", time="11:00", next="schedule").headers["Location"].endswith("/schedule")


def test_a_move_that_cannot_happen_says_why_and_changes_nothing(client, queue_file):
    queue_file.write([item(queue_file)])
    move(client, "t1", date="2026-09-22", time="09:00", via="drag")         # dragged onto today, its time has passed
    said = notices(client)
    assert "already passed" in said and "Use Move on the post to choose another time." in said
    assert "scheduled_for" not in store.find_item(store.load_queue(), "t1")
    move(client, "t1", date="2026-09-24")
    assert "Choose a day and a time." in notices(client)


def test_a_moved_draft_is_reminded_that_it_is_still_a_draft(client, queue_file):
    queue_file.write([item(queue_file, status="draft")])
    move(client, "t1", date="2026-09-24", time="11:00")
    assert "still a draft" in notices(client)


def test_moving_needs_the_form_token(client, queue_file):
    queue_file.write([item(queue_file)])
    assert client.post("/queue/t1/move", data={"date": "2026-09-24", "time": "11:00"}).status_code == 403


# ---------------------------------------------------------------- the pages

def test_the_calendar_lets_you_drag_or_move_every_post_that_has_not_gone_out(client, queue_file):
    queue_file.write([item(queue_file, "q1"), item(queue_file, "s1", scheduled_for="2026-09-26T18:30"),
                      item(queue_file, "p1", status="posted", posted_at="2026-09-21T08:00:00+00:00")])
    html = page(client, "/schedule")
    past = re.findall(r'<td class="cal-cell[^"]*is-past[^"]*"([^>]*)>', html)
    assert past and not any("data-drop-date" in attrs for attrs in past)          # nothing moves into the past
    assert 'data-drop-date="2026-09-22"' in html and 'data-drop-date="2026-10-18"' in html
    chip = re.search(r'<li class="pchip pchip-scheduled"([^>]*)>.*?</li>', html, re.S)
    assert 'draggable="true"' in chip.group(1) and 'data-move-id="s1"' in chip.group(1)
    assert 'data-move-date="2026-09-26" data-move-time="18:30"' in chip.group(1) and 'data-move-own="1"' in chip.group(1)
    assert '<span class="sr-only">Move Topic s1 to another day or time</span>' in chip.group(0)
    assert re.search(r'<li class="pchip pchip-queue" draggable="true" data-move-id="q1"[^>]*data-move-own="0"', html)
    assert '<li class="pchip pchip-posted">' in html                              # what went out stays put
    dialog = re.search(r'<dialog id="move-dialog".*?</dialog>', html, re.S).group(0)
    assert 'data-move-url="/queue/__ID__/move"' in dialog and 'data-back-url="/queue/__ID__/unschedule"' in dialog
    assert '<label for="move-date">Day</label><input id="move-date" type="date" name="date" min="2026-09-22"' in dialog
    assert '<label for="move-time">Time (UAE)</label>' in dialog and 'name="next" value="schedule"' in dialog
    assert 'data-busy="Moving…"' in dialog


def test_home_lets_you_drag_or_move_the_posts_of_the_week(client, queue_file):
    queue_file.write([item(queue_file, "q1")])
    html = page(client, "/")
    assert len(re.findall(r'<li class="plan-day[^"]*" data-drop-date="2026-09-\d\d">', html)) == 7
    slot = re.search(r'<div class="plan-slot" draggable="true"([^>]*)>.*?</div>', html, re.S)
    assert 'data-move-id="q1"' in slot.group(1) and "data-move-open" in slot.group(0)
    assert 'name="next" value="home"' in re.search(r'<dialog id="move-dialog".*?</dialog>', html, re.S).group(0)


def test_back_to_its_turn_returns_to_the_page_it_was_asked_from(client, queue_file):
    queue_file.write([item(queue_file, scheduled_for=(NOW + timedelta(days=2)).isoformat(timespec="minutes"))])
    client.get("/")
    with client.session_transaction() as s:
        token = s["csrf"]
    response = client.post("/queue/t1/unschedule", data={"csrf_token": token, "next": "home"})
    assert response.headers["Location"].endswith("/") and "scheduled_for" not in store.load_queue()[0]


def test_the_script_drags_and_opens_the_dialog():
    js = (dashboard_app.app.static_folder and open(f"{dashboard_app.app.static_folder}/js/app.js").read())
    for hook in ("[data-move-open]", "dragstart", "[data-drop-date]", "requestSubmit", "'drag'", "data-back-url"):
        assert hook in js, hook
