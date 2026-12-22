"""The opt-in write tools: drawing into a note, erasing, the sleep-diary row, and the app
restart around a write. Nothing here touches a real Notability: the container is synthetic and
the app control is stubbed."""

import json

import pytest
from conftest import LECTURE, Container
from mcp import Client
from mcp.server import MCPServer
from mcp.types import ImageContent

from notability_mcp import appctl, draw, local, server, sleeplog
from notability_mcp.bundle import LINE, POLYGON, TEXT_BLOCK, decode_local


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _empty_log(schema: int) -> bytes:
    return draw._Ops(0, 1, (0, 0, 0), 0).finish(schema)


@pytest.fixture(params=[24, 27])
def writable(container: Container, monkeypatch, request) -> list[str]:
    """The synthetic note with an empty change log of each known schema, the app stubbed out
    (any start or quit recorded), and the note's editor site 0."""
    (container.store / "notes" / LECTURE.upper()).write_bytes(_empty_log(request.param))
    calls: list[str] = []
    state = {"running": True}
    monkeypatch.setattr(appctl, "running", lambda: state["running"])
    monkeypatch.setattr(appctl, "wait_quiet", lambda path, **kw: calls.append("quiet"))

    def quit_app(timeout: float = 30.0) -> bool:
        calls.append("quit")
        state["running"] = False
        return True

    def launch(note_id=None, timeout: float = 30.0) -> None:
        calls.append(f"launch {note_id}")
        state["running"] = True

    monkeypatch.setattr(appctl, "quit_app", quit_app)
    monkeypatch.setattr(appctl, "launch", launch)
    monkeypatch.setattr(draw, "site_for", lambda note_id: 0)
    return calls


def _app() -> MCPServer:
    app = MCPServer("test")
    server.add_ink_writes(app)
    return app


@pytest.mark.anyio
async def test_drawing_quits_the_app_writes_and_starts_it_again(writable):
    shapes = [
        {"type": "rect", "x0": 100, "y0": 100, "x1": 120, "y1": 110},
        {"type": "text", "x": 50, "y": 60, "text": "S", "size": 10, "align": "center"},
    ]
    async with Client(_app(), raise_exceptions=True) as client:
        result = await client.call_tool(
            "notability_draw", {"note_id": LECTURE, "page": 1, "shapes": shapes}
        )
    out = json.loads(result.content[0].text)  # type: ignore[union-attr]
    assert writable == ["quiet", "quit", f"launch {LECTURE}"]
    assert out["applied"] == "relaunched" and out["items"] == ["0:1", "0:2"]
    [page] = decode_local(LECTURE, local.change_log(LECTURE) or b"").pages
    assert [s.kind for s in page.shapes] == [POLYGON]
    assert [b.kind for b in page.blocks] == [TEXT_BLOCK]


@pytest.mark.anyio
async def test_erase_removes_what_was_drawn(writable):
    async with Client(_app(), raise_exceptions=True) as client:
        drawn = await client.call_tool(
            "notability_draw",
            {"note_id": LECTURE, "page": 1, "shapes": [
                {"type": "line", "x0": 0, "y0": 0, "x1": 5, "y1": 5}]},
        )  # fmt: skip
        [item] = json.loads(drawn.content[0].text)["items"]  # type: ignore[union-attr]
        await client.call_tool("notability_erase", {"note_id": LECTURE, "items": [item]})
        bad = await client.call_tool("notability_erase", {"note_id": LECTURE, "items": ["7:99"]})
    assert bad.is_error and "no such items" in bad.content[0].text  # type: ignore[union-attr]
    [page] = decode_local(LECTURE, local.change_log(LECTURE) or b"").pages
    assert page.shapes == []


@pytest.mark.anyio
async def test_a_sleep_row_is_written_and_erased_in_the_notes_own_schema(writable):
    schema = draw.schema_version(local.change_log(LECTURE) or b"")
    async with Client(_app(), raise_exceptions=True) as client:
        drawn = await client.call_tool(
            "notability_draw_sleep_row",
            {"note_id": LECTURE, "page": 1, "row": 1, "label": "Mon 1/1", "in_bed": "23:00",
             "asleep": [["23:30", "02:00"]], "resting": [["02:00", "03:00"]]},
        )  # fmt: skip
        out = json.loads(drawn.content[0].text)  # type: ignore[union-attr]
        [page] = decode_local(LECTURE, local.change_log(LECTURE) or b"").pages
        assert sorted(s.kind for s in page.shapes) == [LINE] * 2 + [POLYGON] * 5
        assert len(page.blocks) == 2
        await client.call_tool("notability_erase", {"note_id": LECTURE, "items": out["items"]})
    log = local.change_log(LECTURE) or b""
    [page] = decode_local(LECTURE, log).pages
    assert page.shapes == [] and page.blocks == []
    assert draw.schema_version(log) == schema


@pytest.mark.anyio
async def test_refusals_leave_the_app_running_and_the_log_alone(writable, container):
    line = {"type": "line", "x0": 0, "y0": 0, "x1": 5, "y1": 5}
    path = container.store / "notes" / LECTURE.upper()
    known = path.read_bytes()
    async with Client(_app(), raise_exceptions=False) as client:
        page = await client.call_tool(
            "notability_draw", {"note_id": LECTURE, "page": 9, "shapes": [line]}
        )
        assert path.read_bytes() == known
        path.write_bytes(newer := _empty_log(28))
        schema = await client.call_tool(
            "notability_draw", {"note_id": LECTURE, "page": 1, "shapes": [line]}
        )
    assert page.is_error and schema.is_error
    assert "schema version 28" in schema.content[0].text  # type: ignore[union-attr]
    assert path.read_bytes() == newer and writable == []


@pytest.mark.anyio
async def test_dry_run_returns_a_preview_and_writes_nothing(writable):
    before = local.change_log(LECTURE)
    async with Client(_app(), raise_exceptions=True) as client:
        result = await client.call_tool(
            "notability_draw_sleep_row",
            {"note_id": LECTURE, "page": 1, "row": 1, "asleep": [["23:30", "02:00"]],
             "dry_run": True},
        )  # fmt: skip
    assert isinstance(result.content[0], ImageContent)
    assert local.change_log(LECTURE) == before and writable == []


@pytest.mark.anyio
async def test_write_only_is_refused_while_the_app_runs(writable):
    async with Client(_app(), raise_exceptions=False) as client:
        result = await client.call_tool(
            "notability_draw",
            {"note_id": LECTURE, "page": 1, "apply": "write_only",
             "shapes": [{"type": "line", "x0": 0, "y0": 0, "x1": 5, "y1": 5}]},
        )  # fmt: skip
    assert result.is_error and "relaunch" in result.content[0].text  # type: ignore[union-attr]


@pytest.mark.anyio
async def test_write_tools_are_opt_in():
    async with Client(server.mcp, raise_exceptions=True) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert not names & {"notability_draw", "notability_erase", "notability_import_pdf"}


def test_a_sleep_row_blocks_half_hours_and_labels_above_the_times():
    marks = sleeplog.row_marks(
        sleeplog.Row(
            row=2,
            label="Wed 12/16",
            in_bed="23:44",
            out_bed="07:21",
            asleep=[("23:30", "02:00"), ("04:00", "07:30")],
            resting=[("02:00", "03:30")],
            marks=[("23:14", "S"), ("07:21", "C"), ("12:00", "C")],
            total="5.7",
        )
    )
    rects = [m for m in marks if isinstance(m, draw.Rect)]
    lines = [m for m in marks if isinstance(m, draw.Line)]
    texts = {m.text: m for m in marks if isinstance(m, draw.Text)}
    top = sleeplog.ROW1_TOP + sleeplog.ROW_PITCH
    assert len(rects) == 5 + 7 and len(lines) == 3
    assert rects[0].x0 == pytest.approx(sleeplog.GRID_X0 + 23 * sleeplog.CELL_W)
    assert rects[0].y0 == pytest.approx(top)
    assert set(texts) == {"Wed 12/16", "5.7", "S", "↓", "↑C", "C"}
    assert texts["C"].x < sleeplog.GRID_X0 + sleeplog.CELL_W  # noon is the row's start
    assert texts["↑C"].y < top - 5  # above the row's time labels


@pytest.mark.parametrize("bad", ["25:00", "7pm", "12:60"])
def test_sleep_row_times_are_checked(bad):
    with pytest.raises(draw.DrawError):
        sleeplog.hours(bad)


def test_cells_running_backwards_are_refused():
    with pytest.raises(draw.DrawError, match="backwards"):
        sleeplog.row_marks(sleeplog.Row(row=1, asleep=[("07:00", "23:00")]))


def test_with_app_closed_restarts_the_app_even_when_the_write_fails(writable):
    def fail():
        raise draw.DrawError("boom")

    with pytest.raises(draw.DrawError):
        appctl.with_app_closed(draw.log_path(LECTURE), fail, True, LECTURE)
    assert writable == ["quiet", "quit", f"launch {LECTURE}"]


def test_lines_and_polygons_decode_as_shapes():
    log = draw.plan(
        "n", _empty_log(27), 1,
        [draw.Line(0, 0, 3, 4)], site=0,
    ).log  # fmt: skip
    [shape] = decode_local("n", log).pages[0].shapes
    assert shape.kind == LINE
