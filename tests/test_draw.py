import flatbuffers
import pytest

from notability_mcp import draw
from notability_mcp.bundle import LINE, POLYGON, TEXT_BLOCK, decode_local
from notability_mcp.text import Font, baseline_depth


def _empty_log(schema: int = 24) -> bytes:
    """A change log with no ops (the note's implicit first page)."""
    return draw._Ops(0, 1, (0, 0, 0), 0).finish(schema)


def _app_log_27() -> bytes:
    """A made-up schema-27 log using what versions 25-27 added: a text box with the new
    `sticky` field (22), and an op of a type this package doesn't know (34, ModifyTable)."""
    ops = draw._Ops(1, 5, (0, 0, 0), 0)
    b: flatbuffers.Builder = ops.b
    b.StartObject(23)
    b.PrependStructSlot(2, draw._seq_id(b, (0, 0, 0)), 0)
    b.PrependStructSlot(3, draw._point(b, 10.0, 20.0), 0)
    b.PrependStructSlot(6, draw._point(b, 240.0, 32.0), 0)
    b.PrependBoolSlot(22, True, False)
    ops._op(draw.CREATE_BLOCK, b.EndObject())
    b.StartObject(5)
    b.PrependStructSlot(0, draw._id(b, 1, 5), 0)
    ops._op(34, b.EndObject())
    return ops.finish(27)


@pytest.mark.parametrize("schema", [24, 27])
def test_marks_round_trip_through_the_decoder(schema):
    marks = draw.parse_marks(
        [
            {"type": "rect", "x0": 100, "y0": 300, "x1": 112.95, "y1": 313.8},
            {"type": "line", "x0": 10, "y0": 20, "x1": 30, "y1": 5, "width": 1.2},
            {"type": "text", "x": 50, "y": 60, "text": "Wed 12/16", "size": 9, "bold": True},
            {"type": "stroke", "points": [[1, 2], [3, 4], [5, 2]], "color": "#ff0000"},
        ]
    )
    p = draw.plan("n", _empty_log(schema), 1, marks, site=0)
    assert draw.schema_version(p.log) == schema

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


@pytest.mark.parametrize("schema", [24, 27])
def test_appending_keeps_the_old_ops_and_numbers_after_them(schema):
    first = draw.plan("n", _empty_log(schema), 1, draw.parse_marks([{"type": "rect", "x0": 0,
                      "y0": 0, "x1": 1, "y1": 1}]), site=3)  # fmt: skip
    second = draw.plan("n", first.log, 1, draw.parse_marks([{"type": "line", "x0": 0,
                       "y0": 0, "x1": 1, "y1": 1}]), site=3)  # fmt: skip

    assert second.ids == [(3, first.ids[-1][1] + 1)]
    assert draw.schema_version(second.log) == schema  # never relabelled
    assert len(decode_local("n", second.log).pages[0].shapes) == 2
    assert second.log.find(first.log) > 0  # the old log, byte for byte


def test_the_same_marks_are_the_same_ops_in_every_known_schema(monkeypatch):
    """25-27 only added fields and op types, so only the log's version differs."""
    monkeypatch.setattr(draw.time, "time", lambda: 1.0)
    marks = [draw.Rect(0, 0, 5, 5), draw.Line(0, 0, 3, 4), draw.Text(5, 5, "S")]
    logs = [draw.plan("n", _empty_log(v), 1, marks, site=0).log for v in (24, 27)]
    differing = [(a, b) for a, b in zip(*logs, strict=True) if a != b]
    assert differing == [(24, 27)] * 3  # the new root, and the two blocks copied into it


def test_drawing_on_a_schema_27_log_keeps_ops_this_package_does_not_know():
    old = _app_log_27()
    p = draw.plan("n", old, 1, [draw.Line(0, 0, 3, 4)], site=1)
    assert p.ids == [(1, 7)] and draw.op_ids(p.log) == {(1, 5), (1, 6), (1, 7)}
    assert p.log.find(old) > 0
    [page] = decode_local("n", p.log).pages
    assert [b.kind for b in page.blocks] == [TEXT_BLOCK] and [s.kind for s in page.shapes] == [LINE]
    erased = draw.plan_erase("n", p.log, [(1, 5), (1, 7)], site=1)
    assert draw.schema_version(erased.log) == 27
    [page] = decode_local("n", erased.log).pages
    assert page.blocks == [] and page.shapes == []


@pytest.mark.parametrize("schema", [0, 9, 20, 25, 26, 28, 99])
def test_unknown_schema_versions_are_refused(schema):
    log = _empty_log(schema)
    with pytest.raises(draw.DrawError, match="can't write"):
        draw.plan("n", log, 1, [draw.Line(0, 0, 1, 1)], site=0)
    with pytest.raises(draw.DrawError, match="can't write"):
        draw.plan_erase("n", log, [(0, 1)], site=0)


def test_ops_of_one_schema_are_not_added_to_a_log_of_another():
    with pytest.raises(draw.DrawError, match="schema 27 ops to a schema 24 log"):
        draw.append(_empty_log(24), _empty_log(27))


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
