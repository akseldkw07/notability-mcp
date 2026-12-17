"""Dev helper: the shapes for one row of the CBT-I sleep diary (8-week sleep log PDF), as
notability_draw input. `uv run python scripts/sleep_row.py` prints the Wed 12/16 test row."""

import json

X0, CELL = 107.2, 12.952  # first cell's left edge (noon), cell width (30 min)
ROW_TOP, ROW_H = 309.4, 13.8  # row 1


def x_at(hours_after_noon: float) -> float:
    return X0 + 2 * CELL * hours_after_noon


def letter(t: float, text: str, top: float, size: float = 10.0) -> dict:
    w = 0.62 * size * len(text) + 4
    return {"type": "text", "x": round(x_at(t) - w / 2, 2), "y": round(top - 1.3 * size - 2, 2),
            "text": text, "size": size}  # fmt: skip


def row(n: int = 1) -> list[dict]:
    top = ROW_TOP + (n - 1) * ROW_H
    bottom = top + ROW_H
    out: list[dict] = [
        {"type": "text", "x": 48, "y": top + 1, "text": "Wed 12/16", "size": 9},
        {"type": "text", "x": 733, "y": top + 1, "text": "5.7", "size": 9},
    ]
    for i in [*range(23, 28), *range(32, 39)]:
        out.append({"type": "rect", "x0": round(X0 + i * CELL, 2), "y0": top,
                    "x1": round(X0 + (i + 1) * CELL, 2), "y1": bottom, "fill": "#000"})  # fmt: skip
    for i in range(28, 31):
        x0, x1 = round(X0 + i * CELL + 1, 2), round(X0 + (i + 1) * CELL - 1, 2)
        out.append({"type": "line", "x0": x0, "y0": bottom - 1, "x1": x1, "y1": top + 1,
                    "width": 1.2})  # fmt: skip

    def hm(h: int, m: int) -> float:
        return h + m / 60 - 12 if h >= 12 else h + 12 + m / 60

    out += [
        letter(hm(23, 44), "↓", top),
        letter(hm(23, 14), "S", top),
        letter(hm(2, 35), "P", top),
        letter(hm(7, 21), "↑C", top),
        letter(24, "C", top),
    ]
    return out


if __name__ == "__main__":
    print(json.dumps(row()))
