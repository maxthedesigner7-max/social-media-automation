"""The queue forecast: it replays the posting rules against the run times, and never places what is held back."""
from datetime import datetime, timedelta, timezone

import pytest

import forecast
import schedule
import store
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)              # Tuesday, noon: today's 11:00 run has already happened
SAVED = {"headline": "H", "body": "b", "caption": "c", "hashtags": []}
SLOTS = [(11, 0), (16, 0)]


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(schedule, "now", lambda: NOW)


def item(item_id, status="pending", **extra):
    return {"id": item_id, "type": "tip", "status": status, "topic": f"Topic {item_id}", "copy_override": dict(SAVED),
            **extra}


def at(**delta):
    return (NOW + timedelta(**delta)).isoformat(timespec="minutes")


def ids(day):
    return [c["id"] for c in day["posts"]]


def all_days(result):
    return [d for week in result["weeks"] for d in week]


def day_of(result, day_number):
    return next(d for d in all_days(result) if d["num"] == day_number and d["month"] == "Sep")


# ---------------------------------------------------------------- reading the crontab

@pytest.mark.parametrize("lines, expected", [
    (['0 11,16 * * * cd "/x" && .venv/bin/python run_cycle.py >> logs/cron.log 2>&1'], [(11, 0), (16, 0)]),
    (["30 9 * * * cd /x && python run_cycle.py"], [(9, 30)]),
    (["0 16,11,16 * * * python run_cycle.py"], [(11, 0), (16, 0)]),
    (["0 11 * * * a run_cycle.py", "0 16 * * * b run_cycle.py"], [(11, 0), (16, 0)]),
    (["# 0 11 * * * run_cycle.py", "", "  "], None),
    (['3-59/15 * * * * cd /x && python run_cycle.py --scheduled-only'], None),
    (["0 11 * * 1 python run_cycle.py"], None),                      # weekly: not a plain daily job
    (["0 11 1 * * python run_cycle.py"], None),
    (["*/15 * * * * python run_cycle.py"], None),
    (["0 11-16 * * * python run_cycle.py"], None),
    (["0 24 * * * python run_cycle.py", "60 11 * * * python run_cycle.py", "0 x * * * python run_cycle.py"], None),
    (["0 9 * * * backup.sh"], None), ([], None), (None, None),
    (["0 11,x,25 * * * python run_cycle.py"], [(11, 0)]),
])
def test_only_a_plain_daily_posting_job_gives_run_times(lines, expected):
    assert forecast.slots_from_cron(lines) == expected


# ---------------------------------------------------------------- the next run

@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 9, 22, 9, 0, tzinfo=UAE), (22, 11)), (datetime(2026, 9, 22, 12, 0, tzinfo=UAE), (22, 16)),
    (datetime(2026, 9, 22, 11, 0, tzinfo=UAE), (22, 16)),           # a run at exactly this minute has started
    (datetime(2026, 9, 22, 16, 0, 1, tzinfo=UAE), (23, 11)), (datetime(2026, 9, 22, 23, 59, tzinfo=UAE), (23, 11))])
def test_the_next_run_is_the_first_slot_after_now(now, expected):
    following = forecast.next_run(SLOTS, now)
    assert (following.day, following.hour) == expected


def test_run_times_are_read_in_the_computers_own_zone_and_shown_in_uae_time():
    utc = timezone.utc                                              # a Mac set to UTC: its 07:00 is 11:00 in the UAE
    following = forecast.next_run([(7, 0)], datetime(2026, 9, 22, 6, 0, tzinfo=UAE), tz=utc)
    assert (following.day, following.hour) == (22, 11) and following.tzinfo == UAE


@pytest.mark.parametrize("minutes, text", [(0, "in 0 min"), (45, "in 45 min"), (60, "in 1 h"), (200, "in 3 h 20 min"),
                                           (24 * 60 * 3, "in 3 days")])
def test_how_long_until_a_run_is_said_plainly(minutes, text):
    assert forecast._in(NOW + timedelta(minutes=minutes), NOW) == text


def test_days_are_named_today_tomorrow_or_by_date():
    assert forecast._day_word(NOW, NOW) == "today" and forecast._day_word(NOW + timedelta(days=1), NOW) == "tomorrow"
    assert forecast._day_word(NOW + timedelta(days=3), NOW) == "Fri 25 Sep"


# ---------------------------------------------------------------- the health strip

def test_the_strip_counts_what_is_ready_held_scheduled_and_missing_a_poster():
    from_ads = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A",
                "copy_override": dict(SAVED)}
    queue = [item("a"), item("b"), item("c"), item("no-poster"), item("no-text"), from_ads,
             {**item("later"), "scheduled_for": at(days=2)}, item("failed", "failed"), item("draft", "draft")]
    queue[4].pop("copy_override")
    renders = {i: f"{i}.png" for i in ("a", "b", "c", "ad", "later", "no-text")}
    strip = forecast.summary(queue, NOW, SLOTS, renders)
    assert (strip["pending"], strip["ready"], strip["held"], strip["scheduled"], strip["failed"]) == (7, 4, 1, 1, 1)
    assert strip["needs_poster"] == 2 and strip["held_by"] == {"permit": 1, "approval": 0, "schedule": 0}
    assert strip["runway_days"] == 2 and strip["next_scheduled"] == "Thu 24 Sep, 12:00"
    assert (strip["next_run"], strip["next_run_in"]) == ("today at 16:00", "in 4 h") and strip["per_day"] == 2


def test_the_strip_says_when_the_run_times_are_only_assumed():
    assumed = forecast.summary([item("a")], NOW, None, {"a": "a.png"})
    assert assumed["assumed"] is True and assumed["slots"] == ["11:00", "16:00"] and assumed["next_run"] == "today at 16:00"
    known = forecast.summary([item("a")], NOW, [(9, 30)], {"a": "a.png"})
    assert known["assumed"] is False and known["slots"] == ["09:30"] and known["next_run"] == "tomorrow at 09:30"
    assert known["runway_days"] == 1


def test_an_empty_queue_has_a_strip_of_zeros_and_no_runway():
    strip = forecast.summary([], NOW, SLOTS, {})
    assert (strip["pending"], strip["ready"], strip["runway_days"], strip["next_scheduled"]) == (0, 0, 0, None)


def test_held_back_reasons_are_counted_separately():
    store.set_setting("approval_mode", "all")
    missed = {**item("missed"), "scheduled_for": at(hours=-30)}
    strip = forecast.summary([item("waiting-ok"), missed], NOW, SLOTS, {})
    assert strip["held"] == 2 and strip["held_by"]["approval"] == 2


# ---------------------------------------------------------------- the projection

def test_the_calendar_covers_four_whole_weeks_from_this_weeks_monday():
    result = forecast.project([], NOW, SLOTS, {})
    days = all_days(result)
    assert len(result["weeks"]) == 4 and all(len(w) == 7 for w in result["weeks"]) and len(days) == 28
    assert (days[0]["weekday"], days[0]["num"]) == ("Mon", 21) and days[-1]["date"] == NOW.date() + timedelta(days=26)
    assert [d["today"] for d in days].count(True) == 1 and day_of(result, 22)["today"] is True
    assert day_of(result, 21)["past"] is True and day_of(result, 23)["past"] is False
    assert (result["first"], result["last"]) == ("21 Sep", "18 Oct")


def test_unscheduled_posts_take_the_run_slots_still_to_come_in_queue_order():
    queue = [item(c) for c in "abcde"]
    result = forecast.project(queue, NOW, SLOTS, {})
    assert ids(day_of(result, 22)) == ["a"]                          # today's 11:00 has passed: only 16:00 is left
    assert ids(day_of(result, 23)) == ["b", "c"] and ids(day_of(result, 24)) == ["d", "e"]
    assert [c["time"] for c in day_of(result, 23)["posts"]] == ["11:00", "16:00"]
    assert all(c["kind"] == "queue" for d in all_days(result) for c in d["posts"])
    assert result["beyond"] == 0


def test_a_post_that_keeps_failing_goes_after_the_others_as_it_does_when_posting():
    queue = [item("flaky", attempts=2), item("fresh"), item("also-fresh")]
    assert ids(day_of(forecast.project(queue, NOW, SLOTS, {}), 22)) == ["fresh"]
    assert ids(day_of(forecast.project(queue, NOW, SLOTS, {}), 23)) == ["also-fresh", "flaky"]


def test_a_scheduled_post_sits_at_its_own_time_and_does_not_use_up_a_run_slot():
    queue = [item("plain-1"), {**item("timed"), "scheduled_for": at(days=1, hours=6)}, item("plain-2")]
    result = forecast.project(queue, NOW, SLOTS, {})
    day = day_of(result, 23)
    assert [(c["id"], c["kind"], c["time"]) for c in day["posts"]] == [
        ("plain-2", "queue", "11:00"), ("timed", "scheduled", "18:00")]
    assert ids(day_of(result, 22)) == ["plain-1"]


def test_a_scheduled_post_that_is_due_now_is_shown_today_not_in_the_past():
    queue = [{**item("due"), "scheduled_for": at(minutes=-5)}]
    (chip,) = day_of(forecast.project(queue, NOW, SLOTS, {}), 22)["posts"]
    assert chip["id"] == "due" and chip["kind"] == "scheduled" and chip["time"] == "12:00"


def test_held_back_posts_are_listed_and_never_placed():
    store.set_setting("approval_mode", "ads")
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A",
          "copy_override": dict(SAVED), "permit_number": "AJ-1", "permit_expires": "2999-01-01"}
    no_permit = {**ad, "id": "no-permit", "permit_number": ""}
    missed = {**item("missed"), "scheduled_for": at(hours=-40)}
    result = forecast.project([item("ok"), ad, no_permit, missed], NOW, SLOTS, {})
    assert [(h["item"]["id"], h["reason"]) for h in result["held"]] == [
        ("ad", "approval"), ("no-permit", "permit"), ("missed", "schedule")]
    assert [c["id"] for d in all_days(result) for c in d["posts"]] == ["ok"]


def test_posts_already_out_appear_on_the_days_they_went_out_this_week():
    queue = [item("out-yesterday", "posted", posted_at=(NOW - timedelta(days=1)).astimezone(timezone.utc).isoformat()),
             item("out-long-ago", "posted", posted_at="2026-01-01T00:00:00+00:00"), item("no-date", "posted"),
             item("next")]
    result = forecast.project(queue, NOW, SLOTS, {})
    assert [(c["id"], c["kind"]) for c in day_of(result, 21)["posts"]] == [("out-yesterday", "posted")]
    assert not any(c["id"] in ("out-long-ago", "no-date") for d in all_days(result) for c in d["posts"])


def test_only_pending_posts_are_ever_forecast_and_the_rest_are_counted_as_beyond():
    queue = [item("draft", "draft"), item("failed", "failed"), item("posting", "posting")] + [
        item(f"p{n}") for n in range(60)]
    result = forecast.project(queue, NOW, SLOTS, {})
    placed = [c["id"] for d in all_days(result) for c in d["posts"]]
    assert len(placed) == 53 and "draft" not in placed and "failed" not in placed        # 26 days x 2 slots + today's 1
    assert result["beyond"] == 7


def test_a_busy_day_shows_a_few_and_says_how_many_more():
    queue = [{**item(f"t{n}"), "scheduled_for": at(days=1, hours=n // 2, minutes=n)} for n in range(5)]
    day = day_of(forecast.project(queue, NOW, SLOTS, {}), 23)
    assert len(day["posts"]) == 5 and len(day["shown"]) == forecast.MAX_CHIPS_SHOWN and day["more"] == 2


def test_chips_carry_the_title_poster_and_type_and_the_day_is_in_time_order():
    queue = [item("a", copy_override={**SAVED, "headline": "Deposit tips"}, type="awareness")]
    (chip,) = day_of(forecast.project(queue, NOW, SLOTS, {"a": "a-poster.png"}), 22)["posts"]
    assert (chip["title"], chip["poster"], chip["type"]) == ("Deposit tips", "a-poster.png", "awareness")


def test_without_a_known_schedule_the_projection_assumes_eleven_and_four_and_says_so():
    result = forecast.project([item("a"), item("b")], NOW, None, {})
    assert result["assumed"] is True and result["slots"] == ["11:00", "16:00"]
    assert forecast.project([], NOW, [(9, 0)], {})["assumed"] is False


def test_one_slot_a_day_stretches_the_queue_over_more_days():
    queue = [item(c) for c in "abc"]
    result = forecast.project(queue, NOW, [(16, 0)], {})
    assert [ids(day_of(result, n)) for n in (22, 23, 24)] == [["a"], ["b"], ["c"]]


def test_the_forecast_reads_and_writes_nothing(isolated_project):
    before = sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*"))
    forecast.project([item("a")], NOW, SLOTS, {})
    forecast.summary([item("a")], NOW, SLOTS, {})
    assert sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*")) == before


# ---------------------------------------------------------------- runs that were slept through

def at_time(day, hour, minute=0):
    return datetime(2026, 9, day, hour, minute, tzinfo=UAE)


def test_a_run_with_nothing_recorded_after_it_is_missed_once_the_grace_period_is_over():
    now = at_time(24, 15, 20)                              # Thursday afternoon; last recorded run: Wednesday 11:00
    last = at_time(23, 11, 0)
    assert forecast.missed_runs(SLOTS, last, now) == [at_time(23, 16), at_time(24, 11)]


def test_a_run_is_not_missed_while_it_may_still_be_running_or_just_ran():
    assert forecast.missed_runs(SLOTS, at_time(24, 10, 0), at_time(24, 11, 20)) == []      # 11:00 is only 20 min ago
    assert forecast.missed_runs(SLOTS, at_time(24, 10, 0), at_time(24, 11, 31)) == [at_time(24, 11)]
    assert forecast.missed_runs(SLOTS, at_time(24, 11, 2), at_time(24, 15, 0)) == []       # ran at 11:02: not missed


def test_a_run_by_hand_after_a_slot_counts_as_the_job_having_run():
    assert forecast.missed_runs(SLOTS, at_time(24, 12, 30), at_time(24, 15, 20)) == []


def test_only_the_last_36_hours_are_looked_at_so_an_old_gap_is_not_a_permanent_alarm():
    now = at_time(24, 15, 20)
    assert forecast.missed_runs(SLOTS, at_time(20, 11), now) == [at_time(23, 11), at_time(23, 16), at_time(24, 11)]
    assert at_time(22, 16) not in forecast.missed_runs(SLOTS, at_time(20, 11), now)


def test_no_known_last_run_or_no_slots_means_nothing_can_be_called_missed():
    assert forecast.missed_runs(SLOTS, None, NOW) == []
    assert forecast.missed_runs([], at_time(20, 11), NOW) == []


def test_slots_are_read_in_the_machines_own_zone():
    india = timezone(timedelta(hours=5, minutes=30))          # 11:00 there is 09:30 in the UAE
    now = datetime(2026, 9, 24, 15, 20, tzinfo=UAE)
    missed = forecast.missed_runs([(11, 0)], at_time(23, 12), now, tz=india)
    assert missed == [datetime(2026, 9, 24, 11, 0, tzinfo=india).astimezone(UAE)]


def test_runs_are_described_in_words():
    now = at_time(24, 15, 20)
    assert forecast.describe_runs([at_time(24, 11)], now) == "11:00 today"
    assert forecast.describe_runs([at_time(23, 16), at_time(24, 11)], now) == "16:00 yesterday and 11:00 today"
    assert forecast.describe_runs([at_time(22, 11), at_time(23, 16), at_time(24, 11)], now) == \
        "11:00 Tue 22 Sep, 16:00 yesterday and 11:00 today"
