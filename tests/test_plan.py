"""The Planner home page's data: the next seven days, what stops posting, what's left to do, and the runway."""
from datetime import datetime

import plan
from schedule import UAE

NOW = datetime(2026, 9, 23, 17, 40, tzinfo=UAE)          # a Wednesday evening: today's 11:00 and 16:00 have passed
SLOTS = [(11, 0), (16, 0)]


def tip(item_id, **extra):
    return {"id": item_id, "type": "tip", "status": "pending", "topic": f"Topic {item_id}",
            "copy_override": {"headline": f"Headline {item_id}", "caption": "c"}, **extra}


def row(key, state="done", title="A check", detail="", fix=""):
    return {"key": key, "state": state, "title": title, "detail": detail, "fix": fix, "group": "posting"}


READY = [row("facebook_page"), row("anthropic_key"), row("cron", detail="Posting job found.")]


def build(queue, setup=READY, renders=None):
    renders = renders if renders is not None else {i["id"]: f"20260101-000000_{i['id']}.png" for i in queue}
    return plan.build(queue, NOW, SLOTS, renders, setup, tz=UAE)


def test_the_week_starts_today_and_places_posts_at_the_run_times_in_queue_order():
    p = build([tip(f"t{n}") for n in range(5)])
    assert [d["weekday"] for d in p["week"]] == ["Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue"]
    assert p["week"][0]["today"] and p["week"][0]["posts"] == []           # today's runs are over
    thursday = p["week"][1]["posts"]
    assert [(c["id"], c["time"]) for c in thursday] == [("t0", "11:00"), ("t1", "16:00")]
    assert p["next_id"] == "t0" and thursday[0]["poster"] == "20260101-000000_t0.png"
    assert p["slots"] == ["11:00", "16:00"] and not p["assumed"]


def test_a_post_that_failed_before_goes_after_the_others_like_the_posting_job_does():
    p = build([tip("tried", attempts=1), tip("fresh")])
    assert p["next_id"] == "fresh"


def test_the_runway_counts_ready_posts_and_says_when_they_run_out():
    p = build([tip(f"t{n}") for n in range(6)])
    assert p["runway_days"] == 3 and p["runway_until"] == "Sat 26 Sep" and p["runway_pct"] == 21


def test_posts_beyond_the_week_are_listed_after_it():
    p = build([tip(f"t{n}") for n in range(16)])
    placed = sum(len(d["posts"]) for d in p["week"])
    assert placed == 12 and [c["id"] for c in p["later"]] == ["t12", "t13", "t14", "t15"] and p["later_more"] == 0


def test_a_held_back_post_is_listed_with_its_reason_not_placed():
    listing = {"id": "ad", "type": "listing", "status": "pending", "title": "Studio in Ajman", "price": "AED 1",
               "location": "Ajman", "copy_override": {"headline": "Studio in Ajman", "caption": "c"}}
    p = build([listing, tip("t0")])
    assert [h["id"] for h in p["held"]] == ["ad"] and "permit" in p["held"][0]["why"].lower()
    assert all(c["id"] != "ad" for d in p["week"] for c in d["posts"])


def test_what_stops_posting_comes_first_in_the_state_line():
    setup = [row("facebook_page", "todo", detail="FB_PAGE_ID is not set, so nothing can be posted."),
             row("anthropic_key", "todo", detail="The key is missing.")]
    state = build([tip("t0")], setup)["state"]
    assert state["tone"] == "paused" and state["title"] == "Posting is paused"
    assert state["detail"] == "FB_PAGE_ID is not set, so nothing can be posted. (1 more thing to fix.)"


def test_without_a_schedule_it_says_nothing_posts_by_itself():
    setup = [row("facebook_page"), row("cron", "todo", detail="No posting job was found.")]
    state = build([tip("t0")], setup)["state"]
    assert state == {"tone": "paused", "title": "Nothing posts by itself yet", "detail": "No posting job was found.",
                     "fix": ""}


def test_when_all_is_well_it_says_when_the_next_post_goes_out():
    state = build([tip("t0")])["state"]
    assert state["tone"] == "ok" and "tomorrow at 11:00" in state["detail"].lower()


def test_the_to_do_list_puts_what_blocks_posting_first_and_reads_as_actions():
    setup = [row("arabic_reviewed", "todo", title="Someone who reads Arabic has checked the Arabic captions"),
             row("alerts", "optional"), row("content_permits", "attention", title="Property ads have a valid permit"),
             row("facebook_page", "todo", title="The Facebook Page is connected"), row("mystery", "todo", title="Odd")]
    todo = build([tip("t0")], setup)["todo"]
    assert [t["title"] for t in todo["rows"]] == ["Connect the Facebook Page", "Have the Arabic captions checked",
                                                  "Odd", "Add the missing ad permit"]
    assert todo["rows"][0]["blocking"] and not todo["rows"][1]["blocking"] and todo["total"] == 4


def test_greeting_follows_the_time_of_day():
    assert plan._greeting(NOW.replace(hour=9)) == "Good morning" and plan._greeting(NOW.replace(hour=13)) == \
        "Good afternoon" and plan._greeting(NOW) == "Good evening"


def test_a_missed_run_is_not_reported_as_being_on_schedule():
    setup = [*READY, row("cron_missed", "attention", detail="The 11:00 today run didn't happen.", fix="Keep it awake.")]
    state = build([tip("t0")], setup)["state"]
    assert state == {"tone": "paused", "title": "A scheduled run was missed",
                     "detail": "The 11:00 today run didn't happen.", "fix": "Keep it awake."}
    assert [t["title"] for t in build([tip("t0")], setup)["todo"]["rows"]] == ["Keep the Mac awake at the posting times"]


def test_something_that_blocks_posting_still_outranks_a_missed_run():
    setup = [row("facebook_page", "todo", detail="Not set."), row("cron"), row("cron_missed", "attention")]
    assert build([tip("t0")], setup)["state"]["title"] == "Posting is paused"
