"""The Overview's numbers: comparisons that don't mislead, honest empty states, and nothing read from disk."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import config
import leads
import overview
import overview_demo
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


@pytest.mark.parametrize("ago, expected", [
    ({"seconds": 10}, "just now"), ({"minutes": 5}, "5 min ago"), ({"hours": 3}, "3 h ago"),
    ({"hours": 30}, "yesterday"), ({"days": 5}, "5 days ago"), ({"seconds": -600}, "just now")])
def test_relative_times_read_the_way_people_say_them(ago, expected):
    assert overview.ago(utc(**ago), NOW) == expected


def test_a_time_that_is_not_a_time_gives_no_text():
    assert overview.ago("soon", NOW) == "" and overview.ago(None, NOW) == "" and overview.ago("", NOW) == ""


# ---------------------------------------------------------------- the four numbers

def test_posts_are_counted_for_the_period_and_compared_with_the_period_before_it():
    rows = [row(f"now{n}", {"days": n + 1}) for n in range(6)] + [row(f"before{n}", {"days": 31 + n}) for n in range(3)]
    card = kpi(make(rows=rows), "posts")
    assert card["value"] == 6 and card["delta"]["text"] == "+100%" and card["delta"]["title"] == "3 in the previous 30 days"
    assert len(card["spark"]["points"].split()) == 30 and card["hint"] == "Last 30 days"


def test_the_period_includes_today_and_the_days_back_from_it_and_no_more():
    rows = [row("today", {"hours": 1}), row("edge", {"days": 6}), row("out", {"days": 7})]
    week = make(days=7, rows=rows)
    assert kpi(week, "posts")["value"] == 2 and kpi(week, "posts")["delta"]["title"] == "1 in the previous 7 days"
    assert (week["first"], week["last"]) == ("16 Sep", "22 Sep")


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


# ---------------------------------------------------------------- the chart

def test_the_chart_has_one_point_per_day_and_a_table_of_the_days_that_had_anything():
    rows = [row("a", {"days": 2}, likes=10, comments=0), row("b", {"days": 2}, likes=6, comments=0),
            row("c", {"days": 9}, likes=3, comments=0)]
    data = make(rows=rows, leads=[lead("l1", {"days": 9})])
    chart = data["chart"]
    assert len(chart["engagement"]["line"].split()) == 30 and chart["engagement"]["max"] >= 16
    assert [r["label"] for r in chart["table"]] == ["13 Sep", "20 Sep"] and chart["table"][1] == {
        "label": "20 Sep", "posts": 2, "engagement": 16, "leads": 0}
    assert chart["summary"] == "Engagement per day, 24 Aug to 22 Sep: 19 in all, highest 16 on 20 Sep."
    assert (chart["posts"], chart["total"], chart["new_leads"]) == (3, 19, 1)


def test_an_empty_chart_says_there_is_nothing_to_show():
    chart = make()["chart"]
    assert chart["summary"] == "No engagement numbers in this period yet."
    assert chart["engagement"]["empty"] and chart["leads"]["empty"] and chart["table"] == []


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


# ---------------------------------------------------------------- pipeline and sources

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


def test_lead_sources_are_for_the_period_biggest_first_and_capped():
    people = ([lead(f"a{i}", source="facebook_post") for i in range(4)] + [lead("b1", source="call")]
              + [lead(f"c{i}", {"days": 40}, source="portal") for i in range(9)]
              + [lead(f"s{i}", source=s) for i, s in enumerate(("whatsapp", "website", "referral", "walk_in"))])
    rows = make(leads=people)["sources"]
    assert [r["key"] for r in rows][:2] == ["facebook_post", "call"] and len(rows) == 5
    assert "portal" not in [r["key"] for r in rows] and rows[0]["pct"] == 100 and rows[0]["total"] == 4
    assert make(days=90, leads=people)["sources"][0]["key"] == "portal"


# ---------------------------------------------------------------- posts and what is next

def test_the_best_posts_are_the_three_with_the_most_engagement_with_their_posters(monkeypatch):
    rows = [row(f"p{i}", {"days": 10 + i}, likes=i * 5) for i in range(1, 6)]
    queue = [item(f"p{i}", "posted") for i in range(1, 6)]
    data = make(rows=rows, queue=queue, renders={"p5": "p5-new.png"}, poster_exists=lambda name: name == "p4.png")
    top = data["top_posts"]
    assert [p["id"] for p in top] == ["p5", "p4", "p3"] and top[0]["engagement"] == 26
    assert (top[0]["poster"], top[1]["poster"], top[2]["poster"]) == ("p5-new.png", "p4.png", None)
    assert top[0]["endpoint"] == "queue_page" and top[0]["args"] == {"item": "p5"}


def test_a_best_post_that_is_no_longer_in_the_queue_links_to_the_history():
    top = make(rows=[row("gone", likes=9)])["top_posts"]
    assert top[0]["endpoint"] == "history_page" and top[0]["args"] == {}


def test_up_next_is_the_next_post_then_the_scheduled_ones_and_says_how_much_content_is_ready(tmp_path):
    saved = {"headline": "H", "body": "b", "caption": "c", "hashtags": []}
    later = lambda days: (NOW + timedelta(days=days)).isoformat(timespec="minutes")     # noqa: E731
    queue = [{**item("soon", copy_override=saved), "scheduled_for": later(1)}, item("first", copy_override=saved),
             item("second", copy_override=saved), {**item("far", copy_override=saved), "scheduled_for": later(3)},
             item("draft", "draft"), item("unposted-copy")]
    renders = {"soon": "s.png", "first": "f.png", "second": "2.png", "far": "far.png"}
    up = make(queue=queue, renders=renders)["up_next"]
    assert [(r["id"], r["kind"]) for r in up["rows"]] == [("first", "next"), ("soon", "scheduled"), ("far", "scheduled")]
    assert up["rows"][0]["when"] == "Goes out at the next run" and up["rows"][1]["when"] == "Tomorrow, 12:00"
    assert up["rows"][0]["poster"] == "f.png" and up["rows"][0]["title"] == "H"
    assert (up["pending"], up["ready"], up["drafts"], up["runway_days"]) == (5, 4, 1, 2)


def test_with_nothing_pending_there_is_no_next_post_and_no_runway():
    up = make(queue=[item("done", "posted")])["up_next"]
    assert up["rows"] == [] and up["next"] is None and (up["pending"], up["runway_days"]) == (0, 0)


def test_only_a_post_that_is_allowed_to_go_out_is_offered_as_next():
    ad = {"id": "ad", "type": "listing", "status": "pending", "title": "Flat", "price": "1", "location": "A"}
    up = make(queue=[ad, item("ok")])["up_next"]
    assert [r["id"] for r in up["rows"]] == ["ok"]


# ---------------------------------------------------------------- activity and connections

def test_the_feed_merges_posts_leads_stage_moves_contacts_and_facebook_items_newest_first():
    person = lead("l1", {"hours": 30}, "viewing", name="Ahmed", history=[
        {"at": utc(hours=30), "kind": "created", "text": "Added"},
        {"at": utc(hours=20), "kind": "stage", "text": "New to Contacted"},
        {"at": utc(hours=19), "kind": "call", "text": "x"},
        {"at": utc(hours=2), "kind": "note", "text": "ignored"}, "junk", {"kind": "stage"}])
    inbox = [{"id": "f00000001", "kind": "message", "status": "new", "from_name": "Omar", "received_at": utc(minutes=30)},
             {"id": "f00000002", "kind": "leadform", "status": "new", "from_name": "", "received_at": utc(hours=5)}]
    feed = make(rows=[row("p1", {"hours": 10})], queue=[item("p1", "posted", copy_override={
        "headline": "Deposit tips", "caption": "c"})], leads=[person], inbox=inbox)["feed"]
    assert [(e["kind"], e["text"], e["ago"]) for e in feed] == [
        ("inbox", "Message from Omar", "30 min ago"), ("inbox", "New lead form submission", "5 h ago"),
        ("post", "Posted: Deposit tips", "10 h ago"), ("contact", "Ahmed: phone call logged", "19 h ago"),
        ("stage", "Ahmed: New to Contacted", "20 h ago"), ("lead", "New lead: Ahmed via Facebook post", "yesterday")]
    assert feed[2]["endpoint"] == "queue_page" and feed[3]["endpoint"] == "lead_detail"


def test_the_feed_is_limited_and_only_looks_back_three_weeks():
    people = [lead(f"l{i}", {"hours": i + 1}) for i in range(20)] + [lead("old", {"days": 40})]
    feed = make(leads=people)["feed"]
    assert len(feed) == overview.FEED_LIMIT and all(e["text"] != "New lead: Lead old via Facebook post" for e in feed)
    assert [e["ago"] for e in feed][0] == "1 h ago"


def test_connections_come_from_the_setup_rows_and_use_plain_words():
    setup = [{"key": key, "state": state, "title": key, "group": "extras"} for key, state in (
        ("facebook_page", "todo"), ("cron", "done"), ("whatsapp", "optional"), ("lead_capture", "attention"),
        ("unrelated", "done"), ("pms", "unknown"))]
    found = make(setup=setup)["connections"]
    assert [(c["label"], c["word"]) for c in found] == [
        ("Facebook Page", "To do"), ("Schedule", "On"), ("WhatsApp", "Off"), ("Lead capture", "Check"),
        ("Property system", "Not tested")]


# ---------------------------------------------------------------- odd and empty inputs

def test_empty_inputs_give_a_complete_empty_page_that_can_be_serialised():
    data = make()
    assert data["has_posts"] is False and data["has_leads"] is False and data["sample"] is False
    assert [k["value"] for k in data["kpis"]] == [0, 0, 0, 0]
    assert data["top_posts"] == [] and data["feed"] == [] and data["sources"] == []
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


# ---------------------------------------------------------------- the sample data

def sample(days=30, queue=(), renders=None):
    return overview_demo.sample_inputs(NOW, days, list(queue), renders or {}, lambda name: bool(renders), SETUP)


def test_the_sample_is_the_same_every_time_for_the_same_day():
    a, b = sample(), sample()
    assert (a.queue, a.log_rows, a.leads, a.inbox) == (b.queue, b.log_rows, b.leads, b.inbox)


def test_the_sample_covers_190_days_of_posting_and_is_marked_as_a_sample():
    inputs = sample()
    days = {r["timestamp_utc"][:10] for r in inputs.log_rows}
    assert inputs.sample is True and len(days) > 150 and 250 < len(inputs.log_rows) < 400
    assert all(i["status"] in ("posted", "pending", "failed") for i in inputs.queue)
    assert all(r["id"].startswith("demo-post-") for r in inputs.log_rows)


def test_the_sample_gives_nobody_a_phone_number_or_an_email_so_nothing_can_reach_a_real_person():
    inputs = sample()
    assert inputs.leads and all(not lead_["phone"] and not lead_["email"] for lead_ in inputs.leads)
    assert all(leads.whatsapp_url(lead_) is None for lead_ in inputs.leads)
    assert all(i["from_id"] == "0" for i in inputs.inbox)


def test_the_newest_posts_have_no_numbers_yet_and_older_ones_do():
    rows = sample().log_rows
    assert rows[-1]["likes"] == "" and rows[0]["likes"] != ""


def test_the_sample_uses_copies_of_your_pending_posts_and_never_changes_the_real_ones():
    real = [item(f"real{i}", copy_override={"headline": f"H{i}", "caption": "c"}) for i in range(5)] + [
        item("done", "posted")]
    snapshot = json.loads(json.dumps(real))
    inputs = sample(queue=real)
    pending = [i for i in inputs.queue if i["status"] == "pending"]
    assert [i["id"] for i in pending] == [f"real{i}" for i in range(5)]
    assert sum(1 for i in pending if i.get("scheduled_for")) == 3
    assert real == snapshot                                # nothing was written into your real data
    assert any(i["status"] == "failed" for i in inputs.queue)


def test_without_any_real_pending_posts_the_sample_invents_a_few():
    pending = [i for i in sample().queue if i["status"] == "pending"]
    assert len(pending) == 8 and all(i["id"].startswith("demo-next-") for i in pending)


def test_the_sample_page_is_full_and_its_links_stay_on_pages_that_exist():
    data = overview.build(sample(30, renders={"real1": "r1.png"}))
    assert data["sample"] is True and data["has_posts"] and data["has_leads"]
    assert all(k["value"] > 0 for k in data["kpis"]) and len(data["top_posts"]) == 3 and len(data["feed"]) == 8
    assert {"new_leads", "follow_ups", "inbox", "failed"} <= {a["key"] for a in data["attention"]}
    for link in [*data["feed"], *data["top_posts"], *data["pipeline"]["follow_ups"]]:
        assert link["endpoint"] in ("leads_page", "history_page", "leads_inbox") and link["args"] == {}
    assert data["chart"]["engagement"]["max"] >= 20 and len(data["sources"]) == 5


def test_the_sample_shows_growth_in_every_period_because_each_has_a_full_period_before_it():
    for days in (7, 30, 90):
        data = overview.build(sample(days))
        posts = kpi(data, "posts")["delta"]
        assert posts["text"] != "New" and posts["title"].endswith(f"in the previous {days} days"), days
    assert kpi(overview.build(sample(30)), "engagement")["delta"]["tone"] == "up"


def test_the_sample_is_built_in_memory_only(isolated_project):
    before = sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*"))
    overview.build(sample())
    assert sorted(p.relative_to(isolated_project) for p in isolated_project.rglob("*")) == before


# ---------------------------------------------------------------- days whose numbers are not in yet

def test_a_day_with_posts_but_no_numbers_is_left_out_of_the_line_not_drawn_as_zero():
    rows = [row("a", {"days": 5}, likes=10, comments=0), row("today", {"hours": 2}, likes=None)]
    data = make(rows=rows)
    series = overview._engagement_series(overview.analytics.posts(rows, [], [], NOW), NOW.date() - timedelta(days=29), 30)
    assert series[-1] is None and series[-6] == 10 and series[-2] == 0.0             # no posts on a day is a real zero
    assert data["chart"]["pending_days"] == 1
    assert len(data["chart"]["engagement"]["line"].split()) == 29                     # the unmeasured day has no point
    spark = kpi(data, "engagement")["spark"]
    assert spark["end"][0] < spark["width"] - 2                                     # it stops a day short of the edge
    assert data["chart"]["table"][-1] == {"label": "22 Sep", "posts": 1, "engagement": None, "leads": 0}


def test_a_day_that_has_one_measured_post_and_one_that_is_not_counts_what_is_measured():
    rows = [row("a", {"hours": 30}, likes=6, comments=0), row("b", {"hours": 30}, likes=None)]
    series = overview._engagement_series(overview.analytics.posts(rows, [], [], NOW), NOW.date() - timedelta(days=1), 2)
    assert series == [6.0, 0.0]


def test_when_no_day_has_any_numbers_the_chart_is_empty_and_says_how_many_days_are_waiting():
    chart = make(rows=[row("a", {"days": 2}, likes=None), row("b", {"hours": 3}, likes=None)])["chart"]
    assert chart["engagement"]["empty"] is True and chart["pending_days"] == 2
    assert chart["summary"] == "No engagement numbers in this period yet." and chart["total"] == 0
