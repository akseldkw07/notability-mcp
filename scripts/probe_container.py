"""Dev probe (not shipped): the app database's schema and row counts, from a private clone.
Prints structure only, never note content. `uv run python scripts/probe_container.py`."""

import sys

from notability_mcp import local


def main() -> None:
    with local.snapshot() as con:
        tables = con.execute(
            "SELECT name, sql FROM sqlite_master WHERE type IN ('table','index','trigger')"
            " ORDER BY type, name"
        ).fetchall()
        for name, sql in tables:
            print(f"--- {name}\n{sql}")
            if sql and sql.startswith("CREATE TABLE"):
                try:
                    (n,) = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()
                    print(f"rows: {n}")
                except Exception as e:
                    print(f"rows: ? ({e})", file=sys.stderr)


if __name__ == "__main__":
    main()
