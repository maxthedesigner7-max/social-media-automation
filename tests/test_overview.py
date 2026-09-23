"""The Home page's numbers: comparisons that don't mislead, honest empty states, and nothing read from disk."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import config
import overview
import schedule
import store
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)          # a Tuesday, noon in the UAE
SETUP = [{"key": "facebook_page", "state": "todo", "group": "posting", "title": "The Facebook Page is connected"},
         {"key": "cron", "state": "done", "group": "automation", "title": "It runs on a schedule"}]


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The scheduling rules (due, missed) read this clock; the page is built for the same moment."""
    monkeypatch.setattr(schedule, "now", lambda: NOW)


def utc(**ago):
    return (NOW - timedelta(**ago)).astimezone(timezone.utc).isoformat()


def row(item_id, ago=None, kind="tip", likes=4, comments=1, shares=0):
    blank = likes is None
    return {"timestamp_utc": utc(**(ago or {"days": 3})), "id": item_id, "type": kind, "fb_post_id": f"FB_{item_id}",
            "poster_path": f"{item_id}.png", "caption": f"Caption {item_id}", "deleted_at": "",
            "likes": "" if blank else likes, "comments": "" if blank else comments, "shares": "" if blank else shares}


def lead(lead_id, ago=None, stage="new", source="facebook_post", name=None, **extra):
    created = utc(**(ago or {"days": 1}))
    return {"id": lead_id, "name": name or f"Lead {lead_id}", "phone": "", "source": source, "stage": stage,
            "created_at": created, "updated_at": created, "follow_up": "", "post_id": "",
            "history": [{"at": created, "kind": "created", "text": "Added"}], **extra}


def item(item_id, status="pending", **extra):
    return {"id": item_id, "type": "tip", "status": status, "topic": f"Topic {item_id}", **extra}


def make(days=30, **kw):
    inputs = overview.Inputs(now=NOW, days=days, queue=kw.pop("queue", []), log_rows=kw.pop("rows", []),
                             leads=kw.pop("leads", []), inbox=kw.pop("inbox", []), setup=kw.pop("setup", []), **kw)
    return overview.build(inputs)


def kpi(data, key):
    return next(k for k in data["kpis"] if k["key"] == key)


# ---------------------------------------------------------------- comparing periods

@pytest.mark.parametrize("current, previous, expected", [
    (0, 0, ("\u2013", "flat")), (5, 0, ("New", "up")), (15, 10, ("+50%", "up")), (6, 8, ("−25%", "down")),
    (10, 10, ("0%", "flat")), (101, 100, ("+1%", "up")), (0, 4, ("−100%", "down"))])
def test_a_change_is_a_percentage_only_when_there_was_something_to_compare_with(current, previous, expected):
    found = overview.delta(current, previous, 30)
    assert (found["text"], found["tone"]) == expected


def test_the_change_says_what_it_was_compared_with():
    assert overview.delta(15, 10, 30)["title"] == "10 in the previous 30 days"
    assert overview.delta(3, 0, 7)["title"] == "Nothing in the previous 7 days"
    assert overview.delta(0, 0, 90)["title"] == "Nothing in this period or in the previous 90 days"


# ---------------------------------------------------------------- the four numbers

def test_posts_are_counted_for_the_period_and_compared_with_the_period_before_it():
    rows = [row(f"now{n}", {"days": n + 1}) for n in range(6)] + [row(f"before{n}", {"days": 31 + n}) for n in range(3)]
    card = kpi(make(rows=rows), "posts")
    assert card["value"] == 6 and card["delta"]["text"] == "+100%" and card["delta"]["title"] == "3 in the previous 30 days"
    assert card["hint"] == "Last 30 days"


def test_the_period_includes_today_and_the_days_back_from_it_and_no_more():
    rows = [row("today", {"hours": 1}), row("edge", {"days": 6}), row("out", {"days": 7})]
    week = make(days=7, rows=rows)
    assert kpi(week, "posts")["value"] == 2 and kpi(week, "posts")["delta"]["title"] == "1 in the previous 7 days"
    assert week["days"] == 7


def test_engagement_leaves_out_posts_that_have_not_been_measured_and_says_how_many():
    rows = [row("a", likes=10, comments=2, shares=0), row("b", likes=4, comments=0, shares=0),
            row("c", likes=None), row("d", likes=None)]
    card = kpi(make(rows=rows), "engagement")
    assert card["value"] == 16 and card["hint"] == "8 per post · 2 not measured yet"
    assert kpi(make(rows=[row("c", likes=None)]), "engagement")["hint"] == "No numbers yet"
    assert kpi(make(rows=[]), "engagement")["value"] == 0


def test_new_leads_are_counted_by_the_uae_day_they_were_added():
    late_utc = {"id": "l1", "created_at": "2026-09-21T22:30:00+00:00"}              # 02:30 on the 22nd in the UAE
    week = make(days=1, leads=[lead("l1", created_at=late_utc["created_at"]), lead("l2", {"days": 3})])
    assert kpi(week, "leads")["value"] == 1
    assert kpi(week, "leads")["delta"]["text"] == "New"


def test_leads_won_uses_when_they_were_won_and_reports_the_win_rate_of_closed_leads():
    won_now = lead("w1", {"days": 40}, "won", history=[
        {"at": utc(days=40), "kind": "created", "text": "Added"},
        {"at": utc(days=2), "kind": "stage", "text": "Viewing to Won"}])
    won_before = lead("w2", {"days": 50}, "won", history=[
        {"at": utc(days=50), "kind": "created", "text": "Added"},
        {"at": utc(days=45), "kind": "stage", "text": "Viewing to Won"}])
    lost = lead("x1", {"days": 20}, "lost")
    card = kpi(make(leads=[won_now, won_before, lost]), "won")
    assert card["value"] == 1 and card["delta"] == overview.delta(1, 1, 30) and card["hint"] == "67% win rate"
    assert kpi(make(leads=[lead("n1")]), "won")["hint"] == "No closed leads yet"


def test_the_cards_link_to_where_the_numbers_come_from():
    cards = {k["key"]: (k["endpoint"], k["args"]) for k in make(days=7)["kpis"]}
    assert cards == {"posts": ("history_page", {}), "engagement": ("analytics_page", {"period": "7"}),
                     "leads": ("leads_page", {}), "won": ("leads_page", {"filter": "won"})}


# ---------------------------------------------------------------- needs attention

def keys(data):
    return [a["key"] for a in data["attention"]]


def test_nothing_needs_attention_on_a_quiet_account():
    assert make()["attention"] == []


def test_each_thing_that_needs_a_person_is_listed_with_a_count_a_tone_and_a_place_to_go(monkeypatch):
    store.set_setting("approval_mode", "all")
    later = (NOW + timedelta(days=1)).isoformat(timespec="minutes")
    missed = (NOW - timedelta(hours=30)).isoformat(timespec="minutes")
    long_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()        # "stuck" is judged on the real clock
    queue = [item("failed", "failed"), item("stuck", "posting", claimed_at=long_ago),
             item("awaiting"), {**item("later"), "scheduled_for": later}, {**item("late"), "scheduled_for": missed},
             {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A"}]
    inbox = [{"id": "f00000001", "kind": "comment", "status": "new"}, {"id": "f00000002", "kind": "message",
                                                                     "status": "new"}]
    people = [lead("n1"), lead("n2"), lead("d1", stage="contacted", follow_up="2026-09-20")]
    data = make(queue=queue, leads=people, inbox=inbox, setup=SETUP, rows=[row("old", {"days": 6}, likes=None)])
    found = {a["key"]: a for a in data["attention"]}
    assert set(found) == {"failed", "stuck", "setup", "new_leads", "follow_ups", "permits", "missed", "inbox",
                          "approvals", "unmeasured"}      # a missed time shows even though approval also holds it
    assert found["failed"]["text"] == "1 post failed to post" and found["failed"]["endpoint"] == "queue_page"
    assert found["new_leads"]["count"] == 2 and found["new_leads"]["text"] == "2 new leads waiting for a first reply"
    assert found["follow_ups"]["text"] == "1 follow-up due" and found["follow_ups"]["args"] == {"filter": "due"}
    assert found["setup"]["text"] == "Not ready to post: The Facebook Page is connected"
    assert found["inbox"]["text"] == "2 new from Facebook to look at"
    assert found["missed"]["text"] == "1 scheduled post missed its time"


def test_the_list_puts_what_is_broken_before_what_is_merely_waiting():
    queue = [item("failed", "failed")]
    data = make(queue=queue, leads=[lead("n1")], inbox=[{"id": "f00000001", "kind": "comment", "status": "new"}],
                setup=SETUP)
    assert keys(data) == ["failed", "setup", "new_leads", "inbox"]
    assert [a["tone"] for a in data["attention"]] == ["danger", "warning", "warning", "info"]


def test_a_post_that_is_too_new_to_have_numbers_does_not_count_as_missing_them():
    assert "unmeasured" not in keys(make(rows=[row("fresh", {"hours": 5}, likes=None)]))
    assert make(rows=[row("old", {"days": 5}, likes=None)])["attention"][0]["text"] == (
        "1 post without engagement numbers: refresh engagement")


def test_the_facebook_setting_that_stops_everything_is_named_first_among_the_warnings():
    data = make(setup=SETUP + [{"key": "cron", "state": "todo", "group": "automation", "title": "Schedule"}])
    assert data["attention"][0]["key"] == "setup" and "Schedule" not in data["attention"][0]["text"]


# ---------------------------------------------------------------- the lead pipeline

def test_the_pipeline_counts_each_stage_and_scales_the_bars():
    people = ([lead(f"n{i}") for i in range(4)] + [lead("c1", stage="contacted"), lead("c2", stage="contacted")]
              + [lead("w1", stage="won"), lead("x1", stage="lost"), lead("x2", stage="lost"), lead("j", stage="???")])
    pipe = make(leads=people)["pipeline"]
    by_key = {s["key"]: s for s in pipe["stages"]}
    assert [s["key"] for s in pipe["stages"]] == ["new", "contacted", "viewing", "negotiating", "won", "lost"]
    assert (by_key["new"]["count"], by_key["contacted"]["count"], by_key["viewing"]["count"]) == (5, 2, 0)   # junk = new
    assert by_key["new"]["pct"] == 100 and by_key["contacted"]["pct"] == 40 and by_key["viewing"]["pct"] == 0
    assert (pipe["total"], pipe["open"], pipe["won"], pipe["lost"], pipe["win_rate"]) == (10, 7, 1, 2, 33)


def test_a_stage_with_a_few_leads_still_gets_a_visible_bar():
    pipe = make(leads=[lead(f"n{i}") for i in range(100)] + [lead("c", stage="contacted")])["pipeline"]
    assert {s["key"]: s["pct"] for s in pipe["stages"]}["contacted"] == 6


def test_follow_ups_that_are_due_are_listed_oldest_first_and_limited():
    people = [lead(f"f{i}", stage="contacted", follow_up=f"2026-09-{10 + i:02d}", phone="+971551234567" if i == 0 else "")
              for i in range(6)] + [lead("later", stage="contacted", follow_up="2026-09-30"), lead("none")]
    pipe = make(leads=people)["pipeline"]
    assert [f["id"] for f in pipe["follow_ups"]] == ["f0", "f1", "f2", "f3"] and pipe["more_follow_ups"] == 2
    assert pipe["follow_ups"][0]["state"] == "overdue" and pipe["follow_ups"][0]["text"] == "Overdue by 12 days"
    assert pipe["follow_ups"][0]["wa"].startswith("https://wa.me/") and pipe["follow_ups"][1]["wa"] is None
    assert pipe["follow_ups"][0]["endpoint"] == "lead_detail" and pipe["follow_ups"][0]["args"] == {"lead_id": "f0"}


# ---------------------------------------------------------------- odd and empty inputs

def test_empty_inputs_give_a_complete_empty_page_that_can_be_serialised():
    data = make()
    assert data["has_posts"] is False and data["attention"] == [] and data["pipeline"]["total"] == 0
    assert [k["value"] for k in data["kpis"]] == [0, 0, 0, 0]
    json.dumps(data)                                       # nothing in it that can't be sent to a template


def test_junk_in_the_data_is_skipped_not_fatal():
    people = [lead("ok"), {"id": "bad", "created_at": "never", "stage": None, "history": "junk"},
              {"id": "worse", "history": [None, 5]}, lead("odd", follow_up="tomorrow", stage="contacted")]
    rows = [row("ok"), {"timestamp_utc": "??", "id": "x"}, {"id": "y"}]
    data = make(leads=people, rows=rows, inbox=[{"id": "f00000001", "kind": "comment", "status": "new"}])
    assert data["has_posts"] is True and data["pipeline"]["total"] == 4


def test_building_the_page_reads_and_writes_no_files(isolated_project):
    before = sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*"))
    make(rows=[row("a")], queue=[item("a", "posted"), item("b")], leads=[lead("l1")])
    assert sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*")) == before
    assert not config.CONTENT_QUEUE_PATH.exists() and not config.LEADS_PATH.exists()
