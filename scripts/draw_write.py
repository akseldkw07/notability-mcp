"""Dev: draw marks into a note for real: backup, plan, write, verify.
`uv run python scripts/draw_write.py <note-id> <page> <marks.json>`."""

import json
import sys
from pathlib import Path

from notability_mcp import draw, local
from notability_mcp.bundle import decode_local


def main() -> None:
    note_id, page, marks_file = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    marks = draw.parse_marks(json.loads(Path(marks_file).read_text()))
    print("backup", draw.backup())
    site = draw.site_for(note_id)
    log = local.change_log(note_id)
    assert log
    p = draw.plan(note_id, log, page, marks, site=site)
    path = draw.write_log(note_id, log, p.log)
    pg = decode_local(note_id, path.read_bytes()).pages[page - 1]
    print(
        "wrote",
        len(p.ids),
        "ops",
        p.ids[0],
        "..",
        p.ids[-1],
        "site",
        site,
        "page now: shapes",
        len(pg.shapes),
        "blocks",
        len(pg.blocks),
        "inks",
        len(pg.inks),
    )


if __name__ == "__main__":
    main()
