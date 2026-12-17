"""Dev probe (not shipped): which notes hold a file's SHA-512, plus library counts and the
newest notes' ids/created/folder (titles only for notes named 'ZZ MCP TEST...').
`uv run python scripts/probe_import.py <file>`."""

import hashlib
import sys
import uuid

from notability_mcp import local


def main() -> None:
    sha = hashlib.sha512(open(sys.argv[1], "rb").read()).hexdigest()  # noqa: SIM115
    with local.snapshot() as con:
        (n,) = con.execute("SELECT count(*) FROM note_metadata WHERE deleted IS NULL").fetchone()
        print("notes", n)
        rows = con.execute(
            "SELECT a.assetHash, a.noteId FROM asset_note_associations a"
            " WHERE lower(a.assetHash) = ?",
            (sha,),
        ).fetchall()
        print(
            "holders",
            [(h[:12], str(uuid.UUID(bytes=b)) if isinstance(b, bytes) else b) for h, b in rows],
        )
        for blob, title, created, _modified, deleted, folder in con.execute(
            "SELECT n.id, n.title, n.created, n.modified, n.deleted, m.organizerId"
            " FROM note_metadata n LEFT JOIN organizer_note_membership m ON m.noteId = n.id"
            " ORDER BY n.created DESC LIMIT 4"
        ):
            mine = isinstance(title, str) and title.startswith("ZZ MCP TEST")
            fname = con.execute("SELECT title FROM organizers WHERE id = ?", (folder,)).fetchone()
            print(
                str(uuid.UUID(bytes=blob)) if isinstance(blob, bytes) else type(blob),
                created,
                deleted,
                "folder:",
                (fname or [None])[0] if mine else "(hidden)",
                "title:",
                title if mine else "(other)",
            )


if __name__ == "__main__":
    main()
