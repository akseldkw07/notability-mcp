"""Dev: draw into a note for real, the way notability_draw does: backup, quit the app, plan,
write, relaunch. `uv run python scripts/draw_write.py <note-id> <page> <marks.json>
[--erase 0:58,0:61] [--row row.json] [--preview out.png] [--no-relaunch]`."""

import argparse
import json
from pathlib import Path

from notability_mcp import appctl, draw, local, sleeplog
from notability_mcp.bundle import decode_local
from notability_mcp.render import render_page
from notability_mcp.text import page_spans


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("note")
    ap.add_argument("page", type=int)
    ap.add_argument("marks", nargs="?")
    ap.add_argument("--row")
    ap.add_argument("--erase", default="")
    ap.add_argument("--preview")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-relaunch", action="store_true")
    a = ap.parse_args()
    marks = draw.parse_marks(json.loads(Path(a.marks).read_text())) if a.marks else []
    if a.row:
        marks += sleeplog.row_marks(sleeplog.parse_row(json.loads(Path(a.row).read_text())))
    erase = [draw.parse_id(i) for i in a.erase.split(",") if i]
    site = draw.site_for(a.note)

    def go() -> draw.Plan:
        log = local.change_log(a.note)
        assert log
        p = draw.plan(a.note, log, a.page, marks, site, erase=erase)
        if not a.dry_run:
            draw.write_log(a.note, log, p.log)
        return p

    if a.dry_run:
        p = go()
    else:
        print("backup", draw.backup())
        p, relaunched = appctl.with_app_closed(
            draw.log_path(a.note), go, relaunch=not a.no_relaunch, note_id=a.note
        )
        print("relaunched", relaunched)
    print("ops", [draw.format_id(i) for i in (p.ids[0], p.ids[-1])], "entities",
          [draw.format_id(i) for i in p.entities])  # fmt: skip
    if a.preview:
        note = decode_local(a.note, p.log)
        pg = note.pages[a.page - 1]
        bg = local.asset(pg.pdf.asset) if pg.pdf else None
        Path(a.preview).write_bytes(render_page(pg, 2000, bg, None, page_spans(note, pg)))


if __name__ == "__main__":
    main()
