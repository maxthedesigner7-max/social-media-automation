"""The chart geometry: round axes, honest baselines, and nothing drawn outside the plot."""
import pytest

import charts


@pytest.mark.parametrize("raw, step", [(0, 1), (0.4, 1), (1, 1), (1.1, 2), (2, 2), (3, 5), (5, 5), (5.1, 10), (12, 20),
                                       (23, 50), (51, 100), (999, 1000), (1001, 2000)])
def test_the_tick_step_is_a_round_number_at_least_as_big_as_asked(raw, step):
    assert charts.nice_step(raw) == step


@pytest.mark.parametrize("vmax, ticks", [(0, [0, 1]), (1, [0, 1]), (3, [0, 1, 2, 3]), (7, [0, 2, 4, 6, 8]),
                                         (10, [0, 5, 10]), (18, [0, 5, 10, 15, 20]), (63, [0, 20, 40, 60, 80]),
                                         (-5, [0, 1])])
def test_axis_ticks_start_at_zero_and_end_at_or_above_the_top_value(vmax, ticks):
    assert charts.nice_ticks(vmax) == ticks
    assert ticks[-1] >= vmax


def test_a_sparkline_scales_to_its_own_top_from_a_zero_baseline():
    line = charts.sparkline([0, 5, 10], width=100, height=20, pad=0)
    assert line["points"] == "0.0,20.0 50.0,10.0 100.0,0.0" and line["end"] == (100.0, 0.0)
    assert line["area"] == "M0.0,20 L0.0,20.0 L50.0,10.0 L100.0,0.0 L100.0,20 Z"


def test_a_sparkline_of_nothing_or_of_zeros_or_of_one_point_still_draws_sensibly():
    assert charts.sparkline([])["points"] == "" and charts.sparkline([])["end"] is None
    flat = charts.sparkline([0, 0, 0], width=60, height=20, pad=2)
    assert all(pair.endswith(",18.0") for pair in flat["points"].split())         # along the bottom
    single = charts.sparkline([7], width=60, height=20, pad=2)
    assert len(single["points"].split()) == 2 and single["points"].split()[0].split(",")[1] == "2.0"


def test_an_area_chart_places_points_evenly_inside_the_plot_and_starts_at_zero():
    points = [("1 Sep", 0), ("2 Sep", 10), ("3 Sep", 20)]
    chart = charts.area_chart(points, width=200, height=110, left=20, right=10, top=10, bottom=20, x_labels=3)
    assert chart["max"] == 20 and [t["label"] for t in chart["ticks"]] == ["0", "5", "10", "15", "20"]
    assert chart["line"] == "20.0,90.0 105.0,50.0 190.0,10.0"
    assert chart["area"] == "M20.0,90 L20.0,90.0 L105.0,50.0 L190.0,10.0 L190.0,90 Z"
    assert (chart["left"], chart["right"], chart["bottom"]) == (20, 190, 90)
    assert [(d["value"], d["label"]) for d in chart["dots"]] == [(10, "2 Sep"), (20, "3 Sep")]     # no dot for a zero
    assert not chart["empty"]


def test_the_time_axis_labels_include_the_first_and_last_day_and_never_run_off_the_edges():
    for n in (2, 3, 5, 6, 30, 90):
        points = [(f"d{i}", i) for i in range(n)]
        labels = charts.area_chart(points, x_labels=5)["xlabels"]
        assert labels[0]["text"] == "d0" and labels[0]["anchor"] == "start"
        assert labels[-1]["text"] == f"d{n - 1}" and labels[-1]["anchor"] == "end"
        assert len(labels) == min(n, 5) and all(m["anchor"] == "middle" for m in labels[1:-1])
        xs = [m["x"] for m in labels]
        assert xs == sorted(xs) and xs[0] >= 34 and xs[-1] <= 640 - 10


def test_dots_are_dropped_when_there_are_too_many_points_to_read():
    many = [(f"d{i}", i + 1) for i in range(charts.MAX_DOT_POINTS + 1)]
    assert charts.area_chart(many)["dots"] == []
    assert len(charts.area_chart(many[:charts.MAX_DOT_POINTS])["dots"]) == charts.MAX_DOT_POINTS


def test_a_chart_with_no_data_says_so_and_a_single_point_sits_in_the_middle():
    assert charts.area_chart([])["empty"] is True and charts.area_chart([])["line"] == ""
    assert charts.area_chart([("a", 0), ("b", 0)])["empty"] is True
    one = charts.area_chart([("only", 4)], width=200, left=20, right=10)
    assert one["line"].startswith("105.0,") and one["xlabels"][0]["x"] == 105.0


def test_bar_charts_draw_no_bar_for_a_zero_day_and_scale_heights_to_the_axis():
    chart = charts.bar_chart([("a", 0), ("b", 2), ("c", 4), ("d", 0)], width=100, height=60, left=0, right=0, top=0,
                             bottom=10, x_labels=2)
    assert chart["max"] == 4 and [b["label"] for b in chart["bars"]] == ["b", "c"]
    short, tall = chart["bars"]
    assert tall["h"] == pytest.approx(2 * short["h"]) and tall["y"] == 0 and tall["y"] + tall["h"] == 50
    assert all(0 <= b["x"] and b["x"] + b["w"] <= 100 for b in chart["bars"])
    assert chart["empty"] is False and charts.bar_chart([("a", 0)])["empty"] is True


def test_bar_labels_sit_under_the_centre_of_their_bar_slot():
    chart = charts.bar_chart([(f"d{i}", 1) for i in range(4)], width=80, left=0, right=0, x_labels=4)
    assert [m["x"] for m in chart["xlabels"]] == [10.0, 30.0, 50.0, 70.0]


# ---------------------------------------------------------------- days with no reading

def test_a_sparkline_skips_a_missing_day_and_keeps_the_others_where_they_belong():
    line = charts.sparkline([0, 5, None, 10], width=90, height=20, pad=0)
    assert line["points"] == "0.0,20.0 30.0,10.0 90.0,0.0" and line["end"] == (90.0, 0.0)
    assert charts.sparkline([None, None])["points"] == "" and charts.sparkline([None, 3])["end"] is not None


def test_an_area_chart_joins_the_days_either_side_of_a_missing_one_and_draws_no_dot_for_it():
    chart = charts.area_chart([("a", 4), ("b", None), ("c", 8)], width=200, height=110, left=20, right=10, top=10,
                              bottom=20, x_labels=3)
    assert chart["line"] == "20.0,50.0 190.0,10.0" and [d["label"] for d in chart["dots"]] == ["a", "c"]
    assert [m["text"] for m in chart["xlabels"]] == ["a", "b", "c"] and chart["max"] == 8
    assert charts.area_chart([("a", None), ("b", None)])["empty"] is True
    assert charts.area_chart([("a", None), ("b", 0)])["empty"] is True and charts.area_chart([("a", None)])["line"] == ""
