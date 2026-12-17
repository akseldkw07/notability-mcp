# pyright: reportOptionalOperand=false, reportOptionalSubscript=false
"""Dev probe (not shipped): the structure of one note's change log and the app's bookkeeping
rows for it. Prints field layout, op kinds, ids, page geometry; no text.
`uv run python scripts/probe_log.py <note-id> [log-file]`."""

import struct
import sys
import uuid
from collections import Counter

from notability_mcp import local
from notability_mcp.bundle import _Table, decode_local


def fields(t: _Table) -> list[int]:
    n = (t.vlen - 4) // 2
    return [f for f in range(n) if t._at(f) is not None]


def main() -> None:
    note = sys.argv[1]
    path = sys.argv[2] if len(sys.argv) > 2 else str(local.data_dir() / "notes" / note.upper())
    buf = open(path, "rb").read()  # noqa: SIM115
    print("bytes", len(buf), "head", buf[:16].hex())
    root = _Table(buf, struct.unpack_from("<I", buf, 0)[0])
    print("root fields", fields(root), "vlen", root.vlen)
    for f in fields(root):
        p = root._at(f)
        print("  root field", f, "at", p, "raw", buf[p : p + 8].hex())
    ops = list(root.tables(0))
    print("ops", len(ops))
    fieldsets = Counter(tuple(fields(o)) for o in ops)
    print("op field sets", fieldsets)
    kinds = Counter(o.scalar(4, "<B", 0) for o in ops)
    print("kinds", sorted(kinds.items()))
    sites = Counter(o.id(0)[0] for o in ops if o.id(0))
    print("sites", sites)
    ts = [o.id(0)[1] for o in ops if o.id(0)]
    print("ts min/max", min(ts), max(ts), "in file order sorted?", ts == sorted(ts))
    for o in ops[-3:]:
        print(
            "  last op",
            o.id(0),
            "kind",
            o.scalar(4, "<B", 0),
            "fields",
            fields(o),
            {f: buf[o._at(f) : o._at(f) + 8].hex() for f in fields(o) if f not in (0, 5)},
        )
    for o in ops[:2]:
        print(
            "  first op",
            o.id(0),
            "kind",
            o.scalar(4, "<B", 0),
            "fields",
            fields(o),
            {f: buf[o._at(f) : o._at(f) + 8].hex() for f in fields(o) if f not in (0, 5)},
        )
    # payload field sets per kind
    per = {}
    for o in ops:
        k = o.scalar(4, "<B", 0)
        p = o.table(5)
        if p is not None:
            per.setdefault(k, Counter())[tuple(fields(p))] += 1
    for k, c in sorted(per.items()):
        print("  payload fields kind", k, dict(c))
    n = decode_local(note, buf)
    for pg in n.pages:
        print(
            "page",
            pg.number,
            pg.id,
            round(pg.width, 2),
            round(pg.height, 2),
            "pdf",
            (pg.pdf.asset[:10], pg.pdf.index) if pg.pdf else None,
            "inks",
            len(pg.inks),
            "shapes",
            len(pg.shapes),
            "blocks",
            len(pg.blocks),
        )
    # inks: a sample of tools/colors/widths
    for pg in n.pages:
        for ink in pg.inks[:2]:
            print(
                "  ink",
                pg.number,
                ink.tool,
                ink.color,
                ink.width,
                ink.origin,
                ink.scale,
                "path0",
                ink.paths[0][:12].hex(),
            )
    blob = uuid.UUID(note).bytes
    with local.snapshot() as con:
        for table, col in (
            ("ops_bundle_cache", "noteId"),
            ("data_loss_baselines", "noteId"),
            ("server_connection_info", "noteId"),
            ("note_metadata", "id"),
            ("cloudkit_note_site_id_maps", "id"),
            ("server_thumbnail_ref", "id"),
            ("op_buffer", "noteId"),
        ):
            cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
            for key in (blob, note.upper(), note):
                rows = con.execute(f"SELECT * FROM {table} WHERE {col} = ?", (key,)).fetchall()
                if rows:
                    for r in rows:
                        d = dict(zip(cols, r, strict=True))
                        d.pop("title", None)
                        print(
                            table,
                            {k: (v.hex() if isinstance(v, bytes) else v) for k, v in d.items()},
                        )
                    break
        print("op_buffer total", con.execute("SELECT count(*) FROM op_buffer").fetchone())
        print(
            "cache sample",
            con.execute(
                "SELECT noteId, opsGeneration, cacheGeneration, serverOpCount, totalOpCount"
                " FROM ops_bundle_cache LIMIT 3"
            ).fetchall(),
        )


if __name__ == "__main__":
    main()
