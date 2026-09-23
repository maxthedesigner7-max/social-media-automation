"""Per-post scheduling: nothing goes out before its time, due posts go first, a missed one is held, and the shared
gate, the posting cycle and the WhatsApp automation all agree."""
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import approvals
import config
import content_generator
import facebook_poster
import gates
import permits
import poster_generator
import run_cycle
import schedule
import store
import whatsapp_auto

UAE = schedule.UAE
NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)  # a Tuesday, noon in the UAE
COPY = {"headline": "Headline", "body": "Body", "caption": "Caption", "caption_ar": "", "hashtags": ["ajman"]}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A fixed 'now'. Tests move it with clock.set(...)."""
    state = SimpleNamespace(value=NOW)
    monkeypatch.setattr(schedule, "now", lambda: state.value)
    state.set = lambda when: setattr(state, "value", when)
    return state


def at(days=0, hours=0, minutes=0):
    """A stored time relative to the fixed now."""
    return (NOW + timedelta(days=days, hours=hours, minutes=minutes)).isoformat(timespec="minutes")


def tip(item_id="t1", when=None, **extra):
    item = {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}", **extra}
    if when is not None:
        item["scheduled_for"] = when
    return item


@pytest.fixture
def pipeline(monkeypatch, isolated_project):
    """Fake Claude, poster renderer and Facebook/Instagram - records what was posted."""
    calls = SimpleNamespace(posted=[], synced=0, refilled=0)
    for name, value in (("FB_PAGE_ID", "PAGE"), ("FB_PAGE_ACCESS_TOKEN", "TOKEN"), ("ANTHROPIC_API_KEY", "KEY")):
        monkeypatch.setattr(config, name, value)

    def fake_poster(item, copy):
        path = isolated_project / f"{item['id']}.png"
        Image.new("RGB", (8, 8)).save(path)
        return path

    monkeypatch.setattr(content_generator, "generate_copy", lambda item: dict(COPY))
    monkeypatch.setattr(poster_generator, "generate_poster", fake_poster)
    monkeypatch.setattr(facebook_poster, "post_photo",
                        lambda path, caption: (calls.posted.append(Path(path).stem), f"PAGE_{len(calls.posted)}")[1])
    monkeypatch.setattr(facebook_poster, "post_instagram_photo", lambda path, caption: "IG")
    monkeypatch.setattr(run_cycle, "_sync_from_pms", lambda log: setattr(calls, "synced", calls.synced + 1))
    monkeypatch.setattr(run_cycle, "_refill_topics", lambda log: setattr(calls, "refilled", calls.refilled + 1))
    return calls


def run(**kwargs):
    lines: list[str] = []
    run_cycle.run(log=lines.append, **kwargs)
    return lines


# ---------------------------------------------------------------- reading a time

def test_a_time_without_a_zone_is_uae_time_and_others_are_converted():
    assert schedule.parse("2026-09-24T18:00") == datetime(2026, 9, 24, 18, 0, tzinfo=UAE)
    assert schedule.parse("2026-09-24T14:00+00:00") == datetime(2026, 9, 24, 18, 0, tzinfo=UAE)
    assert schedule.parse("2026-09-24T18:00").utcoffset() == timedelta(hours=4)


@pytest.mark.parametrize("junk", [None, "", "  ", "tomorrow", "2026-13-40T99:00", 5, ["2026-09-24"], {"a": 1}, True])
def test_anything_that_is_not_a_time_parses_to_none(junk):
    assert schedule.parse(junk) is None


def test_clean_stores_one_canonical_form_and_treats_empty_as_no_schedule():
    assert schedule.clean("") == "" and schedule.clean("   ") == ""
    assert schedule.clean("2026-09-24T18:00") == "2026-09-24T18:00+04:00"
    assert schedule.clean("2026-09-24 18:00") == "2026-09-24T18:00+04:00"
    assert schedule.clean("2026-09-24T14:00:59+00:00") == "2026-09-24T18:00+04:00"  # minutes; seconds are dropped


@pytest.mark.parametrize("typed, why", [
    ("not a time", "valid date and time"),
    ("2026-09-22T11:00", "already passed"),
    ("2026-09-21T18:00", "already passed"),
    ("2027-12-01T18:00", "more than a year"),
])
def test_clean_rejects_a_bad_past_or_far_off_time(typed, why):
    with pytest.raises(schedule.ScheduleError, match=why):
        schedule.clean(typed)


def test_a_time_typed_a_moment_ago_is_not_in_the_past():
    assert schedule.clean("2026-09-22T11:57") == "2026-09-22T11:57+04:00"
    with pytest.raises(schedule.ScheduleError):
        schedule.clean("2026-09-22T11:50")


# ---------------------------------------------------------------- what a schedule means

def test_state_follows_the_clock_from_waiting_to_due_to_missed(clock):
    item = tip(when="2026-09-24T18:00+04:00")
    assert schedule.state(tip()) == "none" and schedule.state(tip(when="")) == "none"
    assert schedule.state(item) == "waiting"
    clock.set(datetime(2026, 9, 24, 17, 59, 59, tzinfo=UAE))
    assert schedule.state(item) == "waiting"
    clock.set(datetime(2026, 9, 24, 18, 0, tzinfo=UAE))
    assert schedule.state(item) == "due"
    clock.set(datetime(2026, 9, 25, 17, 59, tzinfo=UAE))
    assert schedule.state(item) == "due"
    clock.set(datetime(2026, 9, 25, 18, 0, tzinfo=UAE))
    assert schedule.state(item) == "missed"


@pytest.mark.parametrize("junk", ["soon", 12, ["x"], False, "2026-99-99"])
def test_an_unreadable_time_is_held_not_ignored(junk):
    item = tip(when=junk)
    assert schedule.state(item) == "invalid"
    assert "isn't a valid date and time" in schedule.problem(item) and not schedule.eligible(item)


def test_only_pending_posts_are_held_by_their_schedule():
    later = at(days=1)
    assert "Scheduled for Tomorrow, 12:00" in schedule.problem(tip(when=later))
    for status in ("draft", "posted", "failed", "posting"):
        assert schedule.problem({**tip(when=later), "status": status}) is None


def test_a_due_post_is_eligible_and_a_late_one_is_not():
    assert schedule.eligible(tip(when=at(minutes=-1)))
    late = tip(when=at(hours=-25))
    assert not schedule.eligible(late) and "passed more than 24 hours ago" in schedule.problem(late)
    assert schedule.is_due(tip(when=at(minutes=-1))) and not schedule.is_due(late)
    assert not schedule.is_due(tip(when=at(hours=1))) and not schedule.is_due(tip())


def test_labels_say_today_tomorrow_or_the_date():
    assert schedule.label(datetime(2026, 9, 22, 18, 0, tzinfo=UAE)) == "Today, 18:00"
    assert schedule.label(datetime(2026, 9, 23, 9, 5, tzinfo=UAE)) == "Tomorrow, 09:05"
    assert schedule.label(datetime(2026, 9, 24, 18, 0, tzinfo=UAE)) == "Thu 24 Sep, 18:00"
    assert schedule.label(datetime(2027, 1, 3, 18, 0, tzinfo=UAE)) == "Sun 3 Jan 2027, 18:00"
    assert schedule.label(None) == "an unknown time"


def test_the_flag_describes_the_schedule_for_drafts_and_pending_posts_only():
    assert schedule.flag(tip()) is None and schedule.flag({**tip(when=at(days=1)), "status": "posted"}) is None
    waiting = schedule.flag(tip(when="2026-09-24T18:00+04:00"))
    assert waiting["state"] == "waiting" and waiting["input"] == "2026-09-24T18:00" and waiting["level"] == "info"
    assert "Thu 24 Sep, 18:00 (UAE time)" in waiting["message"]
    draft = schedule.flag({**tip(when=at(days=1)), "status": "draft"})
    assert draft["state"] == "waiting" and "draft" in draft["message"]
    assert schedule.flag(tip(when=at(minutes=-5)))["message"].endswith("goes out at the next run.")
    for item in (tip(when=at(hours=-30)), tip(when="junk")):
        assert schedule.flag(item)["level"] == "danger"
    assert schedule.flag(tip(when="junk"))["input"] == ""


# ---------------------------------------------------------------- the queue pick and the shared gate

def test_a_post_waiting_for_its_time_is_skipped_and_the_next_one_goes(queue_file):
    queue_file.write([tip("later", at(days=1)), tip("plain")])
    assert store.peek_next(eligible=gates.eligible)["id"] == "plain"


def test_due_scheduled_posts_go_before_unscheduled_ones_earliest_first(queue_file):
    queue_file.write([tip("plain"), tip("second", at(hours=-1)), tip("first", at(hours=-3)), tip("future", at(hours=2))])
    order = []
    for _ in range(4):
        item = store.claim(eligible=gates.eligible)
        order.append(item["id"] if item else None)
    assert order == ["first", "second", "plain", None]


def test_a_post_that_keeps_failing_still_goes_behind_the_others(queue_file):
    queue_file.write([tip("flaky", at(hours=-2), attempts=2), tip("fresh")])
    assert store.peek_next(eligible=gates.eligible)["id"] == "fresh"


def test_the_gate_reports_a_permit_before_an_approval_before_a_schedule(queue_file):
    store.set_setting("approval_mode", "all")
    listing = {"id": "l", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "Ajman",
               "scheduled_for": at(days=1)}
    assert gates.problem(listing)[0] == "permit"
    with_permit = {**listing, "permit_number": "AJ-1", "permit_expires": "2999-01-01"}
    assert gates.problem(with_permit)[0] == "approval"
    store.set_setting("approval_mode", "off")
    assert gates.problem(with_permit)[0] == "schedule"
    assert gates.problem({**with_permit, "scheduled_for": at(minutes=-1)}) is None


def test_held_groups_scheduled_posts_under_their_own_reason(queue_file):
    queue = [tip("a", at(days=1)), tip("b"), tip("c", at(hours=-30)), tip("d", at(minutes=-2)),
             {**tip("e", at(days=1)), "status": "draft"}]
    held = gates.held(queue)
    assert [i["id"] for i in held["schedule"]] == ["a", "c"] and held["permit"] == [] and held["approval"] == []


def test_due_scheduled_is_the_gate_for_the_scheduled_only_job():
    assert gates.due_scheduled(tip(when=at(minutes=-1)))
    assert not gates.due_scheduled(tip()) and not gates.due_scheduled(tip(when=at(hours=1)))
    assert not gates.due_scheduled(tip(when=at(hours=-30)))
    store.set_setting("approval_mode", "all")
    assert not gates.due_scheduled(tip(when=at(minutes=-1)))  # due, but the other rules still apply


# ---------------------------------------------------------------- the posting cycle

def test_a_run_posts_a_due_scheduled_post_before_the_rest_and_leaves_future_ones(pipeline, queue_file):
    queue_file.write([tip("plain"), tip("due", at(minutes=-10)), tip("future", at(days=1))])
    run()
    assert pipeline.posted == ["due"]
    by_id = {i["id"]: i for i in queue_file.read()}
    assert by_id["due"]["status"] == "posted" and "scheduled_for" not in by_id["due"]  # the time was used up
    assert by_id["plain"]["status"] == "pending" and by_id["future"]["scheduled_for"] == at(days=1)


def test_a_run_never_posts_before_the_time_even_if_nothing_else_is_pending(pipeline, queue_file):
    queue_file.write([tip("future", at(minutes=1))])
    lines = run()
    assert pipeline.posted == [] and queue_file.read()[0]["status"] == "pending"
    assert lines == ["Nothing posted: 1 pending post is scheduled for later (next: Today, 12:01, UAE time)."]


def test_a_run_says_when_the_soonest_of_several_is_due(pipeline, queue_file):
    queue_file.write([tip("a", at(days=3)), tip("b", at(days=1)), tip("c", at(days=2))])
    assert run() == ["Nothing posted: 3 pending posts are scheduled for later (next: Tomorrow, 12:00, UAE time)."]


def test_a_missed_post_is_not_posted_late_and_the_run_says_so(pipeline, queue_file):
    queue_file.write([tip("old", at(hours=-30), topic="Eid greetings")])
    lines = run()
    assert pipeline.posted == [] and queue_file.read()[0]["status"] == "pending"
    assert "1 scheduled post missed its time and was not posted late (Eid greetings)" in lines[0]
    assert "Schedule page" in lines[0]


def test_the_message_combines_every_reason_a_post_is_held(pipeline, queue_file):
    store.set_setting("approval_mode", "ads")   # ads need approval; the tip below does not
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "Ajman",
          "permit_number": "AJ-1", "permit_expires": "2999-01-01"}
    queue_file.write([ad, tip("later", at(days=1)), tip("old", at(hours=-30)), tip("odd", "soon")])
    (line,) = run()
    assert line.startswith("Nothing posted: 1 pending post is waiting for your approval (Flat)")
    assert "1 pending post is scheduled for later (next: Tomorrow, 12:00, UAE time)." in line
    assert "1 scheduled post missed its time and was not posted late (Topic old)" in line
    assert "1 pending post has a scheduled time that can't be read (Topic odd)" in line


def test_the_message_for_an_empty_queue_is_unchanged(pipeline, queue_file):
    queue_file.write([{**tip("done"), "status": "posted"}])
    assert run()[0].startswith("No pending content in the queue.")


def test_a_dry_run_skips_a_future_post_and_previews_a_due_one(pipeline, queue_file):
    queue_file.write([tip("future", at(days=1)), tip("due", at(minutes=-1))])
    lines = run(dry_run=True)
    assert lines[0] == "Selected: due (tip)" and pipeline.posted == []
    assert all(i["status"] == "pending" for i in queue_file.read())


def test_post_now_ignores_the_schedule(pipeline, queue_file):
    queue_file.write([tip("future", at(days=2))])
    result = run_cycle.post_item_now("future", log=lambda m: None)
    assert result["fb_post_id"] == "PAGE_1"
    item = queue_file.read()[0]
    assert item["status"] == "posted" and "scheduled_for" not in item


# ---------------------------------------------------------------- --scheduled-only

def test_scheduled_only_posts_a_due_scheduled_post_and_nothing_else(pipeline, queue_file):
    queue_file.write([tip("plain"), tip("due", at(minutes=-10)), tip("future", at(hours=1))])
    lines = run(scheduled_only=True)
    assert pipeline.posted == ["due"] and lines[0] == "Selected: due (tip)"
    assert run(scheduled_only=True) == ["No scheduled post is due."]
    assert pipeline.posted == ["due"]  # the unscheduled post was left alone
    assert {i["id"]: i["status"] for i in queue_file.read()} == {"plain": "pending", "due": "posted", "future": "pending"}


def test_scheduled_only_does_no_pms_sync_and_no_topic_top_up(pipeline, queue_file):
    queue_file.write([tip("due", at(minutes=-1))])
    run(scheduled_only=True)
    run(scheduled_only=True, dry_run=True)
    assert pipeline.synced == 0 and pipeline.refilled == 0
    run()
    assert pipeline.synced == 1 and pipeline.refilled == 1


def test_scheduled_only_mentions_a_missed_post_but_stays_quiet_about_future_ones(pipeline, queue_file):
    queue_file.write([tip("future", at(days=1))])
    assert run(scheduled_only=True) == ["No scheduled post is due."]
    queue_file.write([tip("future", at(days=1)), tip("old", at(hours=-30))])
    (line,) = run(scheduled_only=True)
    assert line.startswith("No scheduled post is due. 1 scheduled post missed its time and was not posted late")


def test_scheduled_only_respects_the_other_gates(pipeline, queue_file):
    store.set_setting("approval_mode", "all")
    queue_file.write([tip("due", at(minutes=-1))])
    assert run(scheduled_only=True) == ["No scheduled post is due."] and pipeline.posted == []


def test_a_scheduled_only_run_with_nothing_due_does_not_overwrite_the_last_run(pipeline, queue_file, monkeypatch):
    recorded = []
    monkeypatch.setattr(run_cycle, "_write_last_run", lambda status, message: recorded.append((status, message)))
    queue_file.write([tip("future", at(days=1))])
    run_cycle.run_and_record(log=lambda m: None, scheduled_only=True)
    assert recorded == []
    queue_file.write([tip("due", at(minutes=-1))])
    run_cycle.run_and_record(log=lambda m: None, scheduled_only=True)
    assert len(recorded) == 1 and recorded[0][0] == "success" and recorded[0][1].startswith("Posted to Facebook")
    run_cycle.run_and_record(log=lambda m: None)  # a normal run is recorded even when nothing was posted
    assert len(recorded) == 2


def test_the_command_line_flag_is_passed_through(monkeypatch):
    seen = []
    monkeypatch.setattr(run_cycle, "run_and_record", lambda **kw: seen.append(kw) or 0)
    assert run_cycle.main(["--scheduled-only"]) == 0 and seen[0]["scheduled_only"] is True
    assert run_cycle.main([]) == 0 and seen[1]["scheduled_only"] is False


# ---------------------------------------------------------------- posted, undone, duplicated

def test_a_duplicate_of_a_scheduled_post_is_not_scheduled(queue_file):
    queue_file.write([tip("orig", at(days=1))])
    clone = store.duplicate_item("orig")
    assert "scheduled_for" not in clone and queue_file.read()[0]["scheduled_for"] == at(days=1)


def test_undoing_a_post_drops_any_schedule_so_it_can_not_go_straight_back_out(queue_file):
    queue_file.write([{**tip("x", at(minutes=-5)), "status": "posted", "fb_post_id": "F1"}])
    store.append_log({"timestamp_utc": store.now_iso(), "id": "x", "type": "tip", "fb_post_id": "F1", "ig_post_id": "",
                      "poster_path": "", "caption": ""})
    store.mark_undone("F1")
    item = queue_file.read()[0]
    assert item["status"] == "draft" and "scheduled_for" not in item


# ---------------------------------------------------------------- batches

def test_spread_gives_each_post_its_own_day_in_queue_order(queue_file):
    queue_file.write([tip("a"), tip("skip"), tip("b"), tip("c")])
    start = datetime(2026, 9, 23, 18, 0, tzinfo=UAE)
    done, skipped = schedule.spread(["c", "a", "b"], start, 2)   # the order asked for is ignored: queue order wins
    assert done == ["a", "b", "c"] and skipped == []
    times = {i["id"]: i.get("scheduled_for") for i in queue_file.read()}
    assert times == {"a": "2026-09-23T18:00+04:00", "skip": None, "b": "2026-09-25T18:00+04:00",
                     "c": "2026-09-27T18:00+04:00"}


def test_spread_schedules_drafts_but_skips_posted_and_unknown_posts(queue_file):
    queue_file.write([{**tip("d"), "status": "draft"}, {**tip("p"), "status": "posted"}, tip("ok")])
    done, skipped = schedule.spread(["d", "p", "ok", "ghost", "ghost"], NOW + timedelta(days=1), 1)
    assert done == ["d", "ok"]
    assert dict(skipped)["ghost"] == "not in the queue" and "posted" in dict(skipped)["p"] and len(skipped) == 2
    assert "scheduled_for" not in queue_file.read()[1]


def test_spread_changes_nothing_when_a_slot_would_be_a_year_away(queue_file):
    queue_file.write([tip(f"t{n}") for n in range(30)])
    with pytest.raises(schedule.ScheduleError, match="more than a year"):
        schedule.spread([f"t{n}" for n in range(30)], NOW + timedelta(days=200), 30)
    assert all("scheduled_for" not in i for i in queue_file.read())


@pytest.mark.parametrize("gap", [0, -1, 31])
def test_spread_rejects_a_silly_gap(queue_file, gap):
    queue_file.write([tip("a")])
    with pytest.raises(schedule.ScheduleError, match="between every day and every 30 days"):
        schedule.spread(["a"], NOW + timedelta(days=1), gap)


def test_spread_rejects_a_first_time_in_the_past(queue_file):
    queue_file.write([tip("a")])
    with pytest.raises(schedule.ScheduleError, match="already passed"):
        schedule.spread(["a"], NOW - timedelta(hours=1), 1)
    assert "scheduled_for" not in queue_file.read()[0]


def test_clear_many_removes_only_existing_schedules(queue_file):
    queue_file.write([tip("a", at(days=1)), tip("b"), tip("c", at(days=2))])
    assert schedule.clear_many(["a", "b", "ghost"]) == ["a"]
    assert [i.get("scheduled_for") for i in queue_file.read()] == [None, None, at(days=2)]


# ---------------------------------------------------------------- lists for the page

def test_the_lists_group_sort_and_separate_the_posts(queue_file):
    queue = [tip("n1"), tip("late", at(hours=-30)), tip("d2", "2026-09-24T09:00+04:00"), tip("d1b", at(hours=6)),
             tip("d1a", at(hours=3)), tip("bad", "soon"), {**tip("dr", at(days=5)), "status": "draft"},
             {**tip("gone", at(days=1)), "status": "posted"}, tip("n2")]
    assert [i["id"] for i in schedule.upcoming(queue)] == ["d1a", "d1b", "d2", "dr"]
    assert [i["id"] for i in schedule.stale(queue)] == ["late", "bad"]
    assert [i["id"] for i in schedule.unscheduled(queue)] == ["n1", "n2"]
    groups = schedule.days(queue)
    assert [g["label"] for g in groups] == ["Today", "Thursday 24 September", "Sunday 27 September"]
    assert [[p["id"] for p in g["posts"]] for g in groups] == [["d1a", "d1b"], ["d2"], ["dr"]]


def test_the_summary_counts_pending_posts_only(queue_file):
    queue = [tip("a", at(days=1)), tip("b", at(days=2)), tip("due", at(minutes=-1)), tip("old", at(hours=-30)),
             tip("bad", "??"), {**tip("draft", at(days=1)), "status": "draft"}, tip("none")]
    assert schedule.summary(queue) == {"waiting": 2, "due": 1, "missed": 2, "next": "Tomorrow, 12:00"}
    assert schedule.summary([tip()]) == {"waiting": 0, "due": 0, "missed": 0, "next": None}


# ---------------------------------------------------------------- approvals and permits are not disturbed

def test_changing_the_time_does_not_take_back_an_approval():
    store.set_setting("approval_mode", "all")
    item = {**tip("t"), "copy_override": dict(COPY)}
    before = approvals.fingerprint(item)
    assert approvals.fingerprint({**item, "scheduled_for": at(days=3)}) == before


def test_permits_are_still_checked_for_a_due_ad():
    ad = {"id": "l", "type": "listing", "status": "pending", "title": "F", "price": "1", "location": "A",
          "scheduled_for": at(minutes=-1)}
    assert permits.problem(ad) is not None and gates.problem(ad)[0] == "permit"


# ---------------------------------------------------------------- WhatsApp automation

def test_the_whatsapp_automation_holds_back_a_post_until_its_time(queue_file):
    def ready(item_id, when=None):
        return {**tip(item_id, when), "copy_override": dict(COPY)}

    renders = {i: Path(f"{i}.png") for i in ("soon", "due", "plain")}
    queue = [ready("soon", at(hours=1)), ready("due", at(minutes=-1)), ready("plain")]
    assert [e["item"]["id"] for e in whatsapp_auto.sendable_posts(queue, renders)] == ["due", "plain"]
    posted = {**ready("done", at(days=5)), "status": "posted"}   # a post that already went out is not held by a time
    assert [e["item"]["id"] for e in whatsapp_auto.sendable_posts([posted], {"done": Path("done.png")})] == ["done"]
