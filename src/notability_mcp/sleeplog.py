"""One row of a CBT-I sleep diary ("Sleep Log": 7 rows per page, each 48 half-hour cells from
noon to noon) as marks for `draw`, the way the form asks to fill it in: half hours asleep
blocked in, half hours resting in bed marked with a bold diagonal, ↓ above the time the person
went to bed and ↑ above the time they got up, letters (S medicine, C caffeine, A alcohol, P
pain, E exercise, N nightmares) above the time they happened, the date at the left and the
hours slept at the right.

Geometry is the form's, in PDF points from its top left (landscape, 792 x 612), measured from
its text and rules: the same on every page of the 8-week log.
"""

import re
from dataclasses import dataclass, field

from notability_mcp.draw import DrawError, Line, Mark, Rect, Text

GRID_X0 = 107.2  # left edge of the noon cell
CELL_W = 12.952  # one half hour
CELLS = 48
ROW1_TOP = 309.4  # top of the first diary row (below the example row)
ROW_H = 13.8
ROW_PITCH = 40.6  # from one row's top to the next
ROWS = 7
DATE_CENTER = 76.8  # the date box, left of the grid
TOTAL_CENTER = 743.0  # the total box, right of the grid
TIME_LABEL_GAP = 7.4  # the row's time labels (Noon, 1 PM...) sit just above the row
LABEL_SIZE, LETTER_SIZE = 9.0, 10.0
MERGE_WITHIN = 9.0  # marks closer than this (points) share one label, e.g. "↑C"


@dataclass
class Row:
    row: int  # 1-7
    label: str | None = None  # e.g. "Wed 12/16"
    in_bed: str | None = None  # "23:44"
    out_bed: str | None = None
    asleep: list[tuple[str, str]] = field(default_factory=list)  # [("23:30", "02:00"), ...]
    resting: list[tuple[str, str]] = field(default_factory=list)
    marks: list[tuple[str, str]] = field(default_factory=list)  # [("23:14", "S"), ...]
    total: str | None = None  # "5.7"


_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")


def hours(t: str) -> float:
    """A clock time as hours after the row's noon, in [0, 24): '12:00' is the row's start
    (noon), '11:59' the next morning."""
    m = _TIME.match(t.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise DrawError(f"times look like '23:44' (24-hour), got {t!r}")
    h = int(m[1]) + int(m[2]) / 60
    return h - 12 if h >= 12 else h + 12


def x_at(t: float) -> float:
    return GRID_X0 + 2 * CELL_W * t


def _cells(start: str, end: str) -> range:
    """The half-hour cells from `start` to `end`, each rounded to the nearest half hour
    (an end at noon is the row's end)."""
    a = round(hours(start) * 2)
    b = round(hours(end) * 2) or CELLS  # ending at noon: the row's end
    if b <= a:
        raise DrawError(f"{start}-{end} runs backwards within the noon-to-noon row")
    return range(a, min(b, CELLS))


def row_marks(r: Row) -> list[Mark]:
    if not 1 <= r.row <= ROWS:
        raise DrawError(f"row must be 1-{ROWS}")
    top = ROW1_TOP + (r.row - 1) * ROW_PITCH
    bottom = top + ROW_H
    middle = top + ROW_H / 2
    baseline = middle + 0.36 * LABEL_SIZE  # cap height centred in the row
    out: list[Mark] = []
    if r.label:
        out.append(Text(DATE_CENTER, baseline, r.label, LABEL_SIZE, "center"))
    if r.total:
        out.append(Text(TOTAL_CENTER, baseline, r.total, LABEL_SIZE, "center"))
    for start, end in r.asleep:
        for i in _cells(start, end):
            x = GRID_X0 + i * CELL_W
            out.append(Rect(x, top, x + CELL_W, bottom))
    for start, end in r.resting:
        for i in _cells(start, end):
            x = GRID_X0 + i * CELL_W
            out.append(Line(x + 1.5, bottom - 1.5, x + CELL_W - 1.5, top + 1.5, width=1.4))
    above: list[tuple[float, str]] = []
    if r.in_bed:
        above.append((hours(r.in_bed), "↓"))
    if r.out_bed:
        above.append((hours(r.out_bed), "↑"))
    above += [(hours(t), letters) for t, letters in r.marks]
    above.sort(key=lambda m: (m[0], m[1] not in "↓↑"))  # an arrow before letters at its time
    merged: list[tuple[float, str]] = []
    for t, text in above:
        if merged and x_at(t) - x_at(merged[-1][0]) < MERGE_WITHIN:
            merged[-1] = (merged[-1][0], merged[-1][1] + text)
        else:
            merged.append((t, text))
    for t, text in merged:
        x = max(x_at(t), GRID_X0 + 3)  # a mark at noon stays above the row's first cell
        out.append(Text(x, top - TIME_LABEL_GAP, text, LETTER_SIZE, "center"))
    return out


def parse_row(d: dict) -> Row:
    def pairs(key: str) -> list[tuple[str, str]]:
        v = d.get(key) or []
        if not isinstance(v, list) or not all(
            isinstance(p, list | tuple) and len(p) == 2 for p in v
        ):
            raise DrawError(f"{key} is a list of [start, end] times")
        return [(str(a), str(b)) for a, b in v]

    try:
        row = int(d["row"])
    except (KeyError, TypeError, ValueError) as e:
        raise DrawError("row (1-7) is required") from e
    return Row(
        row=row,
        label=d.get("label"),
        in_bed=d.get("in_bed"),
        out_bed=d.get("out_bed"),
        asleep=pairs("asleep"),
        resting=pairs("resting"),
        marks=pairs("marks"),
        total=None if d.get("total") is None else str(d["total"]),
    )
