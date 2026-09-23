"""Performance analysis: what counts as measured, what is compared, and what is (and isn't) claimed."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import analytics
import config
import facebook_poster
import refresh_metrics
import store
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)   # a Tuesday, noon in the UAE


def utc(**ago):
    """A log timestamp for a moment `ago` before NOW."""
    return (NOW - timedelta(**ago)).astimezone(timezone.utc).isoformat()


def row(item_id="p1", kind="tip", ago=None, likes=4, comments=1, shares=0, **extra):
    return {"timestamp_utc": utc(**(ago or {"days": 10})), "id": item_id, "type": kind, "fb_post_id": f"FB_{item_id}",
            "ig_post_id": "", "poster_path": f"20260101-000000_{item_id}.png", "caption": f"Caption of {item_id}",
            "likes": "" if likes is None else str(likes), "comments": "" if comments is None else str(comments),
            "shares": "" if shares is None else str(shares), "deleted_at": "", **extra}


def make(rows, queue=(), leads_list=(), days=None):
    return analytics.report(list(rows), list(queue), list(leads_list), days=days, now=NOW)


# ---------------------------------------------------------------- reading the log

@pytest.mark.parametrize("raw, expected", [("12", 12), (" 7 ", 7), ("0", 0), ("", None), (None, None), ("x", None),
                                           ("-3", None), ("2.5", None), ("١٢", None), (5, 5)])
def test_a_count_is_a_plain_whole_number_or_nothing(raw, expected):
    assert analytics._count(raw) == expected


def test_times_are_read_as_utc_when_they_have_no_zone_and_shown_in_uae_time():
    assert analytics._time("2026-09-21T22:30:00+00:00") == datetime(2026, 9, 22, 2, 30, tzinfo=UAE)
    assert analytics._time("2026-09-21T22:30:00").day == 22 and analytics._time("2026-09-21T22:30:00").hour == 2
    assert analytics._time("not a time") is None and analytics._time("") is None and analytics._time(None) is None


def test_a_post_without_numbers_is_not_measured_which_is_not_zero():
    found = analytics.posts([row("a", likes=None, comments=None, shares=None), row("b", likes=0, comments=0, shares=0),
                             row("c", likes=3, comments=None, shares=1)], [], [], NOW)
    assert [(p["id"], p["measured"], p["engagement"]) for p in found] == [("a", False, None), ("b", True, 0),
                                                                          ("c", False, None)]


def test_engagement_is_likes_plus_comments_plus_shares():
    (post,) = analytics.posts([row(likes=10, comments=3, shares=2)], [], [], NOW)
    assert post["engagement"] == 15 and (post["likes"], post["comments"], post["shares"]) == (10, 3, 2)


def test_taken_down_and_unreadable_rows_are_not_posts():
    rows = [row("live"), row("gone", deleted_at="2026-09-01T00:00:00+00:00"), {**row("bad"), "timestamp_utc": "??"},
            {**row("empty"), "timestamp_utc": ""}]
    assert [p["id"] for p in analytics.posts(rows, [], [], NOW)] == ["live"]


def test_a_post_is_settling_until_two_days_have_passed():
    found = analytics.posts([row("young", ago={"hours": 47}), row("old", ago={"hours": 48}),
                             row("new", ago={"minutes": 5})], [], [], NOW)
    assert {p["id"]: p["settling"] for p in found} == {"young": True, "old": False, "new": True}


def test_the_title_comes_from_the_saved_headline_then_the_item_then_the_caption():
    rows = [row("a"), row("b"), row("c"), row("d", caption="First line\nSecond"), row("e", caption=""), row("f")]
    queue = [{"id": "a", "type": "tip", "topic": "Topic A", "copy_override": {"headline": "Headline A"}},
             {"id": "b", "type": "listing", "title": "Flat B", "topic": "ignored"},
             {"id": "c", "type": "tip", "topic": "Topic C", "copy_override": "broken"}]
    titles = {p["id"]: p["title"] for p in analytics.posts(rows, queue, [], NOW)}
    assert titles == {"a": "Headline A", "b": "Flat B", "c": "Topic C", "d": "First line", "e": "e", "f": "Caption of f"}


def test_the_type_falls_back_to_the_queue_and_the_language_only_counts_when_it_is_known():
    rows = [{**row("a"), "type": ""}, row("b"), row("c")]
    queue = [{"id": "a", "type": "promotion", "poster_language": "ar"}, {"id": "b", "type": "tip",
             "poster_language": "fr"}]
    found = {p["id"]: p for p in analytics.posts(rows, queue, [], NOW)}
    assert found["a"]["type"] == "promotion" and found["a"]["language"] == "ar"
    assert found["b"]["language"] is None and found["c"]["language"] is None


def test_leads_are_counted_against_the_post_that_brought_them():
    leads = [{"post_id": "a", "stage": "won"}, {"post_id": "a", "stage": "new"}, {"post_id": "b", "stage": "lost"},
             {"post_id": "", "stage": "won"}, {"stage": "won"}]
    found = {p["id"]: (p["leads"], p["won"]) for p in analytics.posts([row("a"), row("b"), row("c")], [], leads, NOW)}
    assert found == {"a": (2, 1), "b": (1, 0), "c": (0, 0)}


def test_the_time_of_a_post_is_shown_in_uae_time_with_the_year_only_when_it_is_not_this_year():
    late = {**row("a"), "timestamp_utc": "2026-09-21T22:30:00+00:00"}      # 02:30 on Tuesday in the UAE
    old = {**row("b"), "timestamp_utc": "2025-12-31T20:05:00+00:00"}       # 00:05 on 1 Jan 2026 in the UAE: this year
    older = {**row("c"), "timestamp_utc": "2025-06-01T08:00:00+00:00"}
    found = {p["id"]: p["when_text"] for p in analytics.posts([late, old, older], [], [], NOW)}
    assert found == {"a": "Tue 22 Sep 02:30", "b": "Thu 1 Jan 00:05", "c": "Sun 1 Jun 2025 12:00"}


def test_the_type_names_cover_every_kind_of_post():
    assert set(analytics.TYPE_NAMES) == set(store.VALID_TYPES)


# ---------------------------------------------------------------- groups

def test_a_group_average_uses_only_posts_that_are_measured_and_old_enough():
    rows = [row("a", likes=10, comments=0, shares=0), row("b", likes=20, comments=0, shares=0),
            row("unmeasured", likes=None, comments=None, shares=None), row("new", ago={"hours": 3}, likes=500)]
    (tip,) = analytics.by_type(analytics.posts(rows, [], [], NOW))
    assert (tip["posts"], tip["n"], tip["avg"], tip["avg_text"]) == (4, 2, 15, "15")


def test_groups_keep_a_fixed_order_and_unknown_kinds_come_last():
    rows = [row("v", "video"), row("t", "tip"), row("x", "reel"), row("l", "listing"), row("a", "aardvark")]
    assert [r["key"] for r in analytics.by_type(analytics.posts(rows, [], [], NOW))] == [
        "tip", "listing", "video", "aardvark", "reel"]


def test_the_weekday_is_the_uae_weekday_not_the_utc_one():
    monday_night_utc = {**row("a"), "timestamp_utc": "2026-09-21T22:00:00+00:00"}   # already Tuesday 02:00 in the UAE
    found = analytics.by_weekday(analytics.posts([monday_night_utc], [], [], NOW))
    assert len(found) == 7 and [r["label"] for r in found if r["posts"]] == ["Tuesday"]
    assert [r["label"] for r in found] == ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                                           "Sunday"]


def test_the_hours_listed_are_the_ones_posts_went_out_in_uae_time():
    rows = [{**row("a"), "timestamp_utc": "2026-09-10T07:00:00+00:00"},      # 11:00 in the UAE
            {**row("b"), "timestamp_utc": "2026-09-11T12:30:00+00:00"},      # 16:30
            {**row("c"), "timestamp_utc": "2026-09-12T07:59:00+00:00"}]      # 11:59
    found = analytics.by_hour(analytics.posts(rows, [], [], NOW))
    assert [(r["label"], r["posts"]) for r in found] == [("11:00", 2), ("16:00", 1)]


def test_poster_languages_are_only_compared_once_an_arabic_poster_has_gone_out():
    queue = [{"id": "a", "poster_language": "en"}, {"id": "b", "poster_language": "en"}]
    assert analytics.by_language(analytics.posts([row("a"), row("b")], queue, [], NOW)) == []
    queue.append({"id": "c", "poster_language": "ar"})
    found = analytics.by_language(analytics.posts([row("a"), row("b"), row("c"), row("d")], queue, [], NOW))
    assert [(r["label"], r["posts"]) for r in found] == [("English posters", 2), ("Arabic posters", 1)]


def posts_with(kind, engagement, count, start=0):
    return [row(f"{kind}{start + n}", kind, likes=engagement, comments=0, shares=0) for n in range(count)]


def test_best_so_far_needs_two_groups_with_enough_posts_and_a_single_winner():
    rows = posts_with("tip", 12, 3) + posts_with("awareness", 4, 3) + posts_with("video", 90, 2)
    kinds = {r["key"]: r for r in analytics.by_type(analytics.posts(rows, [], [], NOW))}
    assert kinds["tip"]["best"] and not kinds["awareness"]["best"] and not kinds["video"]["best"]   # 2 posts: unranked
    only_one = posts_with("tip", 12, 3) + posts_with("awareness", 4, 2)
    assert not any(r["best"] for r in analytics.by_type(analytics.posts(only_one, [], [], NOW)))
    tied = posts_with("tip", 8, 3) + posts_with("awareness", 8, 3)
    assert not any(r["best"] for r in analytics.by_type(analytics.posts(tied, [], [], NOW)))


def test_bar_widths_scale_to_the_biggest_average_with_a_visible_minimum():
    rows = posts_with("tip", 100, 1) + posts_with("awareness", 50, 1) + posts_with("listing", 1, 1) + \
        posts_with("video", 0, 1)
    pct = {r["key"]: r["pct"] for r in analytics.by_type(analytics.posts(rows, [], [], NOW))}
    assert pct == {"tip": 100, "awareness": 50, "listing": 3, "video": 0}


def test_a_group_without_measured_posts_has_no_average_and_no_bar():
    (r,) = analytics.by_type(analytics.posts([row("a", likes=None, comments=None, shares=None)], [], [], NOW))
    assert (r["n"], r["avg"], r["avg_text"], r["pct"]) == (0, None, "–", 0)


# ---------------------------------------------------------------- week by week

def test_the_weekly_view_starts_at_the_first_week_with_a_post_and_ends_with_this_one():
    rows = [row("a", ago={"days": 15}), row("b", ago={"days": 8}), row("c", ago={"days": 8}, likes=None,
                                                                          comments=None, shares=None)]
    weeks = analytics.weekly(analytics.posts(rows, [], [], NOW), NOW)
    assert [w["label"] for w in weeks] == ["Mon 7 Sep", "Mon 14 Sep", "Mon 21 Sep"]
    assert [(w["posts"], w["engagement"], w["unmeasured"]) for w in weeks] == [(1, 5, 0), (2, 5, 1), (0, 0, 0)]
    assert [w["pct"] for w in weeks] == [100, 100, 0]
    assert [w["current"] for w in weeks] == [False, False, True]     # this week is still going: flagged as partial


def test_the_weekly_view_never_shows_more_than_twelve_weeks():
    rows = [row(f"p{n}", ago={"days": 7 * n}) for n in range(20)]
    weeks = analytics.weekly(analytics.posts(rows, [], [], NOW), NOW)
    assert len(weeks) == analytics.WEEKS and weeks[-1]["label"] == "Mon 21 Sep"


def test_an_empty_period_has_no_weeks():
    assert analytics.weekly([], NOW) == []


# ---------------------------------------------------------------- what stands out

def test_the_insights_are_plain_sentences_that_say_how_many_posts_they_rest_on():
    rows = posts_with("tip", 12, 3) + posts_with("awareness", 4, 5, start=10)
    lines = make(rows)["insights"]
    assert lines[0] == "Tips average 12 (3 posts), against 4 for awareness posts (5 posts)."


def test_weekday_hour_and_language_sentences_read_naturally():
    monday = "2026-09-07T07:00:00+00:00"       # Monday 11:00 UAE
    thursday = "2026-09-10T12:00:00+00:00"     # Thursday 16:00 UAE
    rows = [{**r, "timestamp_utc": monday if n < 3 else thursday}
            for n, r in enumerate(posts_with("tip", 20, 3) + posts_with("tip", 5, 3, start=10))]
    queue = [{"id": r["id"], "poster_language": "ar" if n < 3 else "en"} for n, r in enumerate(rows)]
    lines = make(rows, queue)["insights"]
    assert lines == ["Posts on Mondays average 20 (3 posts), against 5 for posts on Thursdays (3 posts).",
                     "Posts at 11:00 average 20 (3 posts), against 5 for posts at 16:00 (3 posts).",
                     "Posts with Arabic posters average 20 (3 posts), against 5 for posts with English posters "
                     "(3 posts)."]


def test_nothing_is_claimed_from_one_group_from_too_few_posts_or_from_a_tie():
    assert make(posts_with("tip", 12, 9))["insights"] == []
    assert make(posts_with("tip", 12, 3) + posts_with("awareness", 4, 2, start=10))["insights"] == []
    assert make(posts_with("tip", 7, 3) + posts_with("awareness", 7, 3, start=10))["insights"] == []


def test_counts_are_worded_in_the_singular_and_plural():
    assert analytics._plural(1) == "1 post" and analytics._plural(0) == "0 posts" and analytics._plural(3) == "3 posts"


def test_a_sentence_starts_with_a_capital_and_names_both_groups_and_their_sizes():
    groups = [{"n": 3, "avg": 4.0, "avg_text": "4"}, {"n": 1, "avg": 9.0, "avg_text": "9"},
              {"n": 3, "avg": 1.5, "avg_text": "1.5"}]
    # the group with one post is not qualified, so the comparison is between the two with three
    assert analytics._sentence(groups, lambda r: "group " + r["avg_text"]) == (
        "Group 4 average 4 (3 posts), against 1.5 for group 1.5 (3 posts).")


# ---------------------------------------------------------------- the whole report

def test_the_report_totals_and_says_what_was_left_out():
    rows = [row("a", likes=10, comments=2, shares=1), row("b", likes=4, comments=0, shares=0),
            row("none", likes=None, comments=None, shares=None), row("new", ago={"hours": 5}, likes=7, comments=0,
                                                                   shares=0)]
    result = make(rows)
    assert (result["posts"], result["measured"], result["unmeasured"], result["settling"], result["comparable"]) == (
        4, 3, 1, 1, 2)
    assert (result["likes"], result["comments"], result["shares"], result["engagement"]) == (21, 2, 1, 24)
    assert result["average"] == "8.5"          # (13 + 4) / 2: the unmeasured and the settling post are not in it


def test_an_empty_log_gives_an_empty_report():
    result = make([])
    assert result["posts"] == 0 and result["average"] == "–" and result["top"] == [] and result["weeks"] == []
    assert result["leads"] == {"total": 0, "from_posts": 0, "won": 0, "sources": []}


def test_the_period_keeps_only_posts_from_that_many_days_back():
    rows = [row("recent", ago={"days": 3}), row("month", ago={"days": 20}), row("old", ago={"days": 200})]
    assert make(rows, days=7)["posts"] == 1 and make(rows, days=30)["posts"] == 2 and make(rows, days=None)["posts"] == 3


def test_best_posts_are_ranked_by_engagement_then_leads_then_recency():
    rows = [row("low", likes=1), row("high", likes=9), row("tie_old", likes=5, ago={"days": 20}),
            row("tie_new", likes=5, ago={"days": 5}), row("tie_leads", likes=5, ago={"days": 30})]
    leads_list = [{"post_id": "tie_leads", "stage": "new"}]
    ranked = [p["id"] for p in make(rows, leads_list=leads_list)["top"]]
    assert ranked == ["high", "tie_leads", "tie_new", "tie_old", "low"]


def test_top_posts_are_capped_and_settling_or_unmeasured_posts_are_never_ranked():
    rows = [row(f"p{n}", likes=n + 1) for n in range(9)] + [row("new", ago={"hours": 2}, likes=999),
                                                            row("n", likes=None, comments=None, shares=None)]
    top = make(rows)["top"]
    assert len(top) == analytics.TOP and top[0]["id"] == "p8" and all(p["id"] not in ("new", "n") for p in top)


def test_the_least_engaging_posts_wait_for_enough_posts_and_never_repeat_the_best_ones():
    seven = [row(f"p{n}", likes=n) for n in range(7)]
    assert make(seven)["weakest"] == []
    eight = [row(f"p{n}", likes=n) for n in range(8)]
    result = make(eight)
    assert [p["id"] for p in result["top"]] == ["p7", "p6", "p5", "p4", "p3"]
    assert [p["id"] for p in result["weakest"]] == ["p0", "p1", "p2"]
    assert not {p["id"] for p in result["top"]} & {p["id"] for p in result["weakest"]}


def test_leads_are_counted_for_the_period_by_when_they_were_logged_and_by_source():
    leads_list = [
        {"id": "1", "created_at": utc(days=2), "source": "facebook_post", "post_id": "a", "stage": "won"},
        {"id": "2", "created_at": utc(days=3), "source": "facebook_post", "post_id": "", "stage": "new"},
        {"id": "3", "created_at": utc(days=4), "source": "call", "post_id": "b", "stage": "new"},
        {"id": "4", "created_at": utc(days=60), "source": "call", "post_id": "b", "stage": "won"},
        {"id": "5", "created_at": "junk", "source": "call", "post_id": "", "stage": "new"},
    ]
    week = make([row("a")], leads_list=leads_list, days=7)["leads"]
    assert (week["total"], week["from_posts"], week["won"]) == (3, 2, 1)
    assert [(s["key"], s["total"], s["won"], s["pct"]) for s in week["sources"]] == [("facebook_post", 2, 1, 100),
                                                                                    ("call", 1, 0, 50)]
    everything = make([row("a")], leads_list=leads_list, days=None)["leads"]
    assert everything["total"] == 5 and everything["won"] == 2


def test_the_report_carries_a_bar_chart_of_the_same_weekly_totals():
    rows = [row("a", ago={"days": 3}, likes=10, comments=0, shares=0)]
    result = make(rows)
    chart = result["weeks_chart"]
    assert len(chart["bars"]) == 1 and chart["bars"][0]["value"] == 10 and chart["bars"][0]["label"] == "Mon 14 Sep"
    assert chart["empty"] is False


def test_a_report_with_nothing_measured_has_an_empty_weekly_chart():
    rows = [row("a", ago={"days": 3}, likes=None, comments=None, shares=None)]
    assert make(rows)["weeks_chart"]["empty"] is True


# ---------------------------------------------------------------- comparing with the period before

def test_kpi_deltas_are_none_for_all_time_there_is_no_previous_all_time():
    rows = [row("a", ago={"days": 3})]
    assert analytics.kpi_deltas(rows, [], [], None, NOW) is None
    assert analytics.kpi_deltas(rows, [], [], 0, NOW) is None


def test_kpi_deltas_split_posts_and_engagement_at_the_period_boundary():
    rows = [row("this_week", ago={"days": 3}, likes=10, comments=0, shares=0),
            row("last_week", ago={"days": 10}, likes=4, comments=0, shares=0),
            row("two_periods_ago", ago={"days": 20}, likes=99, comments=0, shares=0)]   # outside both windows
    result = analytics.kpi_deltas(rows, [], [], 7, NOW)
    assert result["posts"] == (1, 1) and result["engagement"] == (10, 4)


def test_kpi_deltas_put_a_post_exactly_on_the_boundary_in_the_current_period_like_report_does():
    on_the_line = (NOW - timedelta(days=7)).isoformat()          # exactly `days` ago
    rows = [{**row("edge", ago={"days": 3}), "timestamp_utc": on_the_line}]
    assert make(rows, days=7)["posts"] == 1                      # report()'s own boundary: since <= p["at"]
    result = analytics.kpi_deltas(rows, [], [], 7, NOW)
    assert result["posts"] == (1, 0)


def test_kpi_deltas_count_leads_created_and_won_in_each_window():
    leads_list = [{"id": "1", "created_at": utc(days=2), "stage": "won"},
                  {"id": "2", "created_at": utc(days=5), "stage": "new"},
                  {"id": "3", "created_at": utc(days=10), "stage": "won"},
                  {"id": "4", "created_at": "junk", "stage": "won"}]           # unreadable: excluded from both
    result = analytics.kpi_deltas([], [], leads_list, 7, NOW)
    assert result["leads"] == (2, 1) and result["won"] == (1, 1)


def test_kpi_deltas_with_nothing_in_either_window_are_all_zero_pairs():
    result = analytics.kpi_deltas([], [], [], 7, NOW)
    assert result == {"posts": (0, 0), "engagement": (0, 0), "leads": (0, 0), "won": (0, 0)}


# ---------------------------------------------------------------- when the numbers were fetched

def test_the_refresh_time_is_remembered_and_read_back():
    assert analytics.last_refresh() is None
    analytics.record_refresh(3)
    assert json.loads(config.METRICS_PATH.read_text())["updated"] == 3
    assert datetime.fromisoformat(analytics.last_refresh()).tzinfo is not None


@pytest.mark.parametrize("content", ["", "not json", "[]", "null", '{"at": 5}', '{"at": "yesterday-ish"}', '{"x": 1}'])
def test_a_damaged_refresh_file_reads_as_never(content):
    config.METRICS_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.METRICS_PATH.write_text(content, encoding="utf-8")
    assert analytics.last_refresh() is None


def test_refreshing_engagement_records_when_it_happened_only_if_something_was_fetched(monkeypatch):
    store.append_log({"timestamp_utc": utc(days=5), "id": "a", "type": "tip", "fb_post_id": "FB_a"})
    monkeypatch.setattr(facebook_poster, "get_post_metrics", lambda post_id: {"likes": 3, "comments": 1, "shares": 0})
    assert refresh_metrics.refresh(log=lambda m: None) == 1
    assert analytics.last_refresh() is not None
    config.METRICS_PATH.unlink()

    def fail(post_id):
        raise RuntimeError("token expired")
    monkeypatch.setattr(facebook_poster, "get_post_metrics", fail)
    assert refresh_metrics.refresh(log=lambda m: None) == 0
    assert analytics.last_refresh() is None      # a failed refresh is not "updated just now"


# ---------------------------------------------------------------- which looks work best

def looked(item_id, template="glass", theme="orange", font="arial", language="en", kind="tip", **extra):
    return row(item_id, kind=kind, poster_template=template, poster_theme=theme, poster_font=font,
               poster_language=language, **extra)


def test_looks_are_compared_by_layout_theme_and_font_with_readable_names():
    rows = [looked(f"e{n}", "editorial", "ocean", "georgia", likes=10) for n in range(3)]
    rows += [looked(f"g{n}", likes=2) for n in range(3)]
    rows += [looked("l1", "frame", "ocean", "avenir", kind="listing", likes=1)]
    looks = make(rows)["looks"]
    layouts = {r["label"]: r for r in looks["layouts"]}
    assert set(layouts) == {"Editorial", "Glass"} and layouts["Editorial"]["best"] and layouts["Editorial"]["n"] == 3
    assert [r["label"] for r in looks["themes"]] == ["Ocean Blue", "Swiss Orange"]  # most used first, then by name
    assert {r["label"] for r in looks["fonts"]} == {"Georgia", "Arial"}
    assert looks["listing_layouts"] == []  # one listing in one layout: nothing to compare it with
    assert looks["recorded"] == 7
    assert "Posters with the Editorial layout average 11 (3 posts), against 3 for posters with the Glass layout " \
        "(3 posts)." in looks["insights"]
    assert any(line.startswith("Posters in Ocean Blue average") for line in looks["insights"])


def test_listings_are_only_compared_with_listings():
    rows = [looked("t1", "glass"), looked("t2", "editorial"),
            looked("l1", "glass", "ocean", "georgia", kind="listing", likes=40),
            looked("l2", "frame", "sunset", "avenir", kind="listing", likes=50)]
    looks = make(rows)["looks"]
    assert [r["label"] for r in looks["layouts"]] == ["Editorial", "Glass"]
    assert [r["label"] for r in looks["listing_layouts"]] == ["Frame", "Glass"]
    # The listings' colours and fonts differ, but the tips are all Swiss Orange in Arial: nothing to compare.
    assert looks["themes"] == [] and looks["fonts"] == []


def test_nothing_is_compared_until_posts_went_out_in_two_different_looks():
    same = [looked(f"p{n}") for n in range(5)]
    looks = make(same)["looks"]
    assert looks["layouts"] == looks["themes"] == looks["fonts"] == [] and looks["insights"] == []
    assert looks["recorded"] == 5
    only_fonts_differ = same + [looked("x", font="georgia")]
    looks = make(only_fonts_differ)["looks"]
    assert looks["layouts"] == looks["themes"] == [] and len(looks["fonts"]) == 2


def test_posts_from_before_looks_were_recorded_are_left_out_not_guessed():
    rows = [row("old1"), row("old2"), looked("a"), looked("b", "editorial")]
    looks = make(rows)["looks"]
    assert looks["recorded"] == 2 and sum(r["posts"] for r in looks["layouts"]) == 2


def test_an_unknown_style_name_still_reads_sensibly():
    assert analytics.layout_name("text:retired_layout") == "Retired Layout"
    assert analytics.theme_name("navy_gold") == "Navy & Gold" and analytics.theme_name("gone_theme") == "Gone Theme"
    assert analytics.font_name("gone_font") == "Gone Font"


def test_the_language_a_poster_was_really_drawn_in_beats_the_one_saved_on_the_post():
    queue = [{"id": "a", "type": "tip", "poster_language": "en"}, {"id": "b", "type": "tip"}]
    rows = [looked("a", language="ar"), looked("b", language="ar"), row("c")]
    by_id = {p["id"]: p["language"] for p in analytics.posts(rows, queue, [], NOW)}
    assert by_id == {"a": "ar", "b": "ar", "c": None}
