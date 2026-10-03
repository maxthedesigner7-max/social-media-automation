"""Small SVG charts, worked out on the server: nothing to download and nothing to run in the browser.

Each function returns plain numbers (coordinates, labels) for a template to place inside an <svg>. Colours, fonts and
line widths come from the stylesheet, so the charts follow the light, dark and high-contrast themes for free. All
counts start at zero on purpose: a bar or line that starts halfway up the axis exaggerates small changes.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

MAX_DOT_POINTS = 45   # more points than this and the dots turn into noise


def _round(value: float) -> float:
    return round(value, 1)


def nice_step(raw: float) -> int:
    """A round tick step (1, 2, 5, 10, 20, 50...) at least as big as `raw`."""
    if raw <= 1:
        return 1
    magnitude = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 5, 10):
        if factor * magnitude >= raw:
            return int(factor * magnitude)
    return int(10 * magnitude)


def nice_ticks(vmax: float, count: int = 4) -> list[int]:
    """Axis ticks from 0 up to a round number at or above `vmax`: [0, 5, 10, 15, 20]. Never fewer than [0, 1]."""
    step = nice_step(max(vmax, 0) / count) if vmax > 0 else 1
    top = max(step, math.ceil(vmax / step) * step)
    return list(range(0, top + 1, step))


def sparkline(values: list[float | None], width: int = 96, height: int = 28, pad: int = 2) -> dict:
    """{"points": "x,y x,y ...", "area": "M... Z", "end": (x, y)} for a tiny trend line, or points "" if there is
    nothing to draw. All-zero data gives a flat line along the bottom. A None is a day with no reading: it is left
    out of the line (which joins its neighbours) rather than drawn as a drop to zero."""
    known = [(i, v) for i, v in enumerate(values) if v is not None]
    if not known:
        return {"points": "", "area": "", "end": None, "width": width, "height": height}
    count = max(len(values), 2)
    top = max(v for _, v in known) or 1
    step = (width - 2 * pad) / (count - 1)
    coords = [(_round(pad + i * step), _round(height - pad - (v / top) * (height - 2 * pad))) for i, v in known]
    if len(coords) == 1:
        coords = coords * 2
    points = " ".join(f"{x},{y}" for x, y in coords)
    baseline = height - pad
    area = f"M{coords[0][0]},{baseline} " + " ".join(f"L{x},{y}" for x, y in coords) + f" L{coords[-1][0]},{baseline} Z"
    return {"points": points, "area": area, "end": coords[-1], "width": width, "height": height}


def _frame(points: Sequence[tuple[str, float | None]], width: int, height: int, left: int, right: int, top: int,
           bottom: int, x_labels: int) -> dict:
    vmax = max((v for _, v in points if v is not None), default=0)
    ticks = nice_ticks(vmax)
    ceiling = ticks[-1]
    plot_w, plot_h = width - left - right, height - top - bottom

    def y_of(value: float) -> float:
        return _round(top + plot_h - (value / ceiling) * plot_h)

    n = len(points)
    labels = []
    if n:
        wanted = (list(range(n)) if n <= x_labels
                  else sorted({round(i * (n - 1) / (x_labels - 1)) for i in range(x_labels)}))   # always first and last
        labels = [{"index": i, "text": points[i][0]} for i in wanted]
    return {"width": width, "height": height, "left": left, "right": width - right, "top": top,
            "bottom": height - bottom, "plot_w": plot_w, "plot_h": plot_h, "max": ceiling, "y_of": y_of,
            "ticks": [{"y": y_of(t), "label": str(t)} for t in ticks], "labels": labels}


def area_chart(points: list[tuple[str, float | None]], width: int = 640, height: int = 210, left: int = 34,
               right: int = 10, top: int = 10, bottom: int = 26, x_labels: int = 5) -> dict:
    """A line with a soft area under it. `points` is [(label, value), ...] in time order, evenly spaced. A value of
    None is a day with no reading: no point is drawn for it and the line joins the days either side.
    Returns {"line", "area", "dots", "ticks", "xlabels", "max", "width", "height", "left", "right", "bottom",
    "empty"}."""
    frame = _frame(points, width, height, left, right, top, bottom, x_labels)
    n = len(points)
    step = frame["plot_w"] / (n - 1) if n > 1 else 0

    def x_of(i: int) -> float:
        return _round(left + (frame["plot_w"] / 2 if n == 1 else i * step))
    known = [(i, lab, v) for i, (lab, v) in enumerate(points) if v is not None]
    coords = [(x_of(i), frame["y_of"](v)) for i, _, v in known]
    baseline = frame["bottom"]
    line = " ".join(f"{x},{y}" for x, y in coords)
    area = (f"M{coords[0][0]},{baseline} " + " ".join(f"L{x},{y}" for x, y in coords)
            + f" L{coords[-1][0]},{baseline} Z") if coords else ""
    dots = ([{"x": x, "y": y, "value": v, "label": lab}
             for (x, y), (_, lab, v) in zip(coords, known, strict=True) if v > 0] if n <= MAX_DOT_POINTS else [])
    anchors = ["start" if lab["index"] == 0 else "end" if lab["index"] == n - 1 else "middle"
               for lab in frame["labels"]]
    return {"line": line, "area": area, "dots": dots, "ticks": frame["ticks"], "max": frame["max"],
            "xlabels": [{"x": x_of(lab["index"]), "text": lab["text"], "anchor": a}
                        for lab, a in zip(frame["labels"], anchors, strict=True)],
            "width": width, "height": height, "left": left, "right": frame["right"], "bottom": baseline,
            "empty": not any(v for _, v in points if v is not None)}


def bar_chart(points: list[tuple[str, float]], width: int = 640, height: int = 120, left: int = 34, right: int = 10,
              top: int = 8, bottom: int = 22, x_labels: int = 5) -> dict:
    """Columns from the axis up. Returns {"bars": [{"x", "y", "w", "h", "value", "label"}], "ticks", "xlabels", ...}.
    A day with a zero value gets no column (rather than a hairline), so a quiet day looks quiet."""
    frame = _frame(points, width, height, left, right, top, bottom, x_labels)
    n = len(points)
    slot = frame["plot_w"] / n if n else 0
    gap = min(3.0, slot * 0.25)
    bar_w = _round(max(1.0, slot - gap))
    bars = []
    for i, (label, value) in enumerate(points):
        if value <= 0:
            continue
        y = frame["y_of"](value)
        bars.append({"x": _round(left + i * slot + gap / 2), "y": y, "w": bar_w,
                     "h": _round(frame["bottom"] - y), "value": value, "label": label})
    anchors = ["start" if lab["index"] == 0 else "end" if lab["index"] == n - 1 else "middle"
               for lab in frame["labels"]]
    return {"bars": bars, "ticks": frame["ticks"], "max": frame["max"],
            "xlabels": [{"x": _round(left + lab["index"] * slot + slot / 2), "text": lab["text"], "anchor": a}
                        for lab, a in zip(frame["labels"], anchors, strict=True)],
            "width": width, "height": height, "left": left, "right": frame["right"], "bottom": frame["bottom"],
            "empty": not any(v for _, v in points)}
