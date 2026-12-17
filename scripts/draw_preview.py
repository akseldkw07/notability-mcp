"""Dev: plan marks onto a note's live change log WITHOUT writing it; save the planned log and a
PNG preview. `uv run python scripts/draw_preview.py <note-id> <page> <marks.json> <out-dir>`."""

import json
import sys
from pathlib import Path

from notability_mcp import draw, local
from notability_mcp.bundle import decode_local
from notability_mcp.render import render_page
from notability_mcp.text import page_spans


def main() -> None:
    note_id, page, marks_file, out = sys.argv[1], int(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
    out.mkdir(parents=True, exist_ok=True)
    log = local.change_log(note_id)
    assert log
    marks = draw.parse_marks(json.loads(Path(marks_file).read_text()))
    p = draw.plan(note_id, log, page, marks, site=0)
    (out / "planned.log").write_bytes(p.log)
    note = decode_local(note_id, p.log)
    pg = note.pages[page - 1]
    print("ids", p.ids[0], "..", p.ids[-1], "count", len(p.ids), "page", p.page_id, p.page_size)
    print("decoded shapes", len(pg.shapes), "blocks", len(pg.blocks), "inks", len(pg.inks))
    bg = local.asset(pg.pdf.asset) if pg.pdf else None
    png = render_page(pg, 2000, bg, None, page_spans(note, pg))
    (out / "preview.png").write_bytes(png)
    print("wrote", out / "preview.png")


if __name__ == "__main__":
    main()
