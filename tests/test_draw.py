import pytest

from notability_mcp import draw
from notability_mcp.bundle import LINE, POLYGON, TEXT_BLOCK, decode_local
from notability_mcp.text import Font, baseline_depth


def _empty_log() -> bytes:
    """A change log with no ops (the note's implicit first page), schema 24."""
    return draw._Ops(0, 1, (0, 0, 0), 0).finish()


def test_marks_round_trip_through_the_decoder():
    marks = draw.parse_marks(
        [
            {"type": "rect", "x0": 100, "y0": 300, "x1": 112.95, "y1": 313.8},
            {"type": "line", "x0": 10, "y0": 20, "x1": 30, "y1": 5, "width": 1.2},
            {"type": "text", "x": 50, "y": 60, "text": "Wed 12/16", "size": 9, "bold": True},
            {"type": "stroke", "points": [[1, 2], [3, 4], [5, 2]], "color": "#ff0000"},
        ]
    )
    p = draw.plan("n", _empty_log(), 1, marks, site=0)

    [page] = decode_local("n", p.log).pages
    rect, line = page.shapes
    assert (rect.kind, rect.origin, rect.fill) == (POLYGON, (100.0, 300.0), (0, 0, 0, 255))
    assert rect.points[2] == pytest.approx((12.95, 13.8), abs=1e-4)
    assert (line.kind, line.origin, line.points) == (LINE, (10.0, 20.0), [(0, 0), (20, -15)])
    assert line.width == pytest.approx(1.2)
    [box] = page.blocks
    # the box sits around the text: (50, 60) is where its baseline starts
    font = Font("Helvetica Neue", 9.0, True)  # the note's default family
    assert box.kind == TEXT_BLOCK
    assert box.origin == pytest.approx(
        (50 - draw.TEXT_INSET, 60 - baseline_depth(font) - draw.TEXT_INSET)
    )
    [run] = box.text
    assert (run.text, run.style.size, run.style.bold) == ("Wed 12/16", 9.0, True)
    [ink] = page.inks
    assert (ink.origin, ink.color) == ((1.0, 2.0), (255, 0, 0, 255))
    # after the newest op; a text box is three ops (block, string, style)
    assert p.ids == [(0, t) for t in range(1, 7)]


def test_appending_keeps_the_old_ops_and_numbers_after_them():
    first = draw.plan("n", _empty_log(), 1, draw.parse_marks([{"type": "rect", "x0": 0,
                      "y0": 0, "x1": 1, "y1": 1}]), site=3)  # fmt: skip
    second = draw.plan("n", first.log, 1, draw.parse_marks([{"type": "line", "x0": 0,
                       "y0": 0, "x1": 1, "y1": 1}]), site=3)  # fmt: skip

    assert second.ids == [(3, first.ids[-1][1] + 1)]
    assert draw.schema_version(second.log) == 24
    assert len(decode_local("n", second.log).pages[0].shapes) == 2
    assert second.log.find(first.log) > 0  # the old log, byte for byte


def test_unknown_schema_versions_are_refused():
    log = bytearray(_empty_log())
    root = draw._root(bytes(log))
    at = root._at(1)
    assert at is not None
    log[at] = 99
    with pytest.raises(draw.DrawError, match="schema version 99"):
        draw.plan("n", bytes(log), 1, [], site=0)


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "circle"},
        {"type": "rect", "x0": 0, "y0": 0, "x1": 1},
        {"type": "rect", "x0": 0, "y0": 0, "x1": 1, "y1": 1, "fill": "black"},
        {"type": "text", "x": 0, "y": 0, "text": ""},
        {"type": "line", "x0": 1e9, "y0": 0, "x1": 1, "y1": 1},
    ],
)
def test_malformed_marks_are_refused(bad):
    with pytest.raises(draw.DrawError):
        draw.parse_marks([bad])


def test_a_page_out_of_range_is_refused():
    with pytest.raises(draw.DrawError, match="1 pages"):
        draw.plan("n", _empty_log(), 2, [], site=0)
