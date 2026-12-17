# pyright: reportOptionalOperand=false, reportOptionalSubscript=false
"""Dev probe (not shipped): raw field bytes of ops of given kinds in a note's change log.
`uv run python scripts/probe_ops.py <log-file> <kind>[,<kind>] [max]`."""

import struct
import sys

from notability_mcp.bundle import _Table


def fields(t: _Table) -> list[int]:
    n = (t.vlen - 4) // 2
    return [f for f in range(n) if t._at(f) is not None]


def main() -> None:
    buf = open(sys.argv[1], "rb").read()  # noqa: SIM115
    kinds = {int(k) for k in sys.argv[2].split(",")}
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    root = _Table(buf, struct.unpack_from("<I", buf, 0)[0])
    seen: dict[int, int] = {}
    for op in root.tables(0):
        k = op.scalar(4, "<B", 0)
        if k not in kinds or seen.get(k, 0) >= limit:
            continue
        seen[k] = seen.get(k, 0) + 1
        p = op.table(5)
        assert p is not None
        print(
            "op",
            op.id(0),
            "kind",
            k,
            "client",
            op.scalar(1, "<Q", None),
            "server",
            op.scalar(2, "<Q", None),
            "audio",
            op.scalar(3, "<Q", None),
            "f6",
            op._at(6) is not None,
        )
        for f in fields(p):
            at = p._at(f)
            assert at is not None
            print(f"   f{f} @{at} raw={buf[at : at + 16].hex()}")
            try:
                sub = p.table(f)
                if sub is not None and 0 < sub.vlen < 64:
                    print(
                        f"      table fields {fields(sub)}",
                        {g: buf[sub._at(g) : sub._at(g) + 12].hex() for g in fields(sub)},
                    )
            except Exception:
                pass


if __name__ == "__main__":
    main()
