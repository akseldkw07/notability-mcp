"""Write marks into a note: encode CreateShape / CreateInk / text-box ops, the inverse of
`bundle.decode_local`, and append them to the Mac app's change log for the note.

The change log (`notes/<UUID>` in the app's container) is an OpsBundle: root {0: [Op], 1:
schemaVersion}. Each Op is {0: id (site, Lamport timestamp), 1: clientTime ms, 2: serverTime ms
(set once the server has the op), 3: audioTime, 4/5: payload}. New ops are written with this
Mac's site for the note (`note_metadata.editorSite`), timestamps after the newest op in the log,
and no serverTime: the app treats them as its own ops that the server hasn't acknowledged yet.

Appending never rewrites the existing ops: the old log is kept byte for byte after a new root
and ops vector (FlatBuffers offsets are relative, so a block moved as a whole stays valid).

Coordinates are page points with the origin at the page's top left, like PyMuPDF: for a page
on a PDF, the PDF page scaled to the page's width (see `bundle._page`).
"""

import os
import struct
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import flatbuffers

from notability_mcp import local
from notability_mcp.bundle import SeqId, _Table, decode_local

CREATE_INK, CREATE_SHAPE, CREATE_BLOCK, INSERT_STRING, MODIFY_STYLE = 15, 18, 22, 8, 12
DELETE_ENTITIES = 25
LINE, POLYGON = 1, 2
SCHEMA_VERSION = 24  # root field 1 of the logs this was written against (Notability 16.16)
KNOWN_SCHEMAS = {24}
_ALIGN = 16  # blocks are placed at offsets aligned to this (u64 fields need 8)

type Rgba = tuple[int, int, int, int]


class DrawError(ValueError):
    pass


def parse_color(value: Any, default: Rgba = (0, 0, 0, 255)) -> Rgba:
    """'#rgb', '#rrggbb', '#rrggbbaa' or [r, g, b(, a)]."""
    if value is None:
        return default
    if isinstance(value, str):
        h = value.strip().lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) not in (6, 8) or any(c not in "0123456789abcdefABCDEF" for c in h):
            raise DrawError(f"bad colour {value!r}: use '#rrggbb'")
        rgba = [int(h[i : i + 2], 16) for i in range(0, len(h), 2)]
        return (rgba[0], rgba[1], rgba[2], rgba[3] if len(rgba) == 4 else 255)
    if isinstance(value, list | tuple) and len(value) in (3, 4):
        c = [int(v) for v in value]
        if not all(0 <= v <= 255 for v in c):
            raise DrawError(f"bad colour {value!r}")
        return (c[0], c[1], c[2], c[3] if len(c) == 4 else 255)
    raise DrawError(f"bad colour {value!r}")


@dataclass
class Rect:
    x0: float
    y0: float
    x1: float
    y1: float
    fill: Rgba | None = (0, 0, 0, 255)
    color: Rgba = (0, 0, 0, 255)
    width: float = 0.5


@dataclass
class Line:
    x0: float
    y0: float
    x1: float
    y1: float
    color: Rgba = (0, 0, 0, 255)
    width: float = 1.5
    arrow: int = 0  # Line.arrowHead: 0 none (other values not yet measured)


@dataclass
class Polygon:
    points: list[tuple[float, float]]
    fill: Rgba | None = None
    color: Rgba = (0, 0, 0, 255)
    width: float = 1.0


@dataclass
class Stroke:
    """Freehand ink: a pen stroke through `points`."""

    points: list[tuple[float, float]]
    color: Rgba = (0, 0, 0, 255)
    width: float = 1.5


@dataclass
class Text:
    """A text box: its top left at (x, y)."""

    x: float
    y: float
    text: str
    size: float = 10.0
    bold: bool = False
    color: Rgba | None = None
    box: tuple[float, float] | None = None  # width, height; default from the text


type Mark = Rect | Line | Polygon | Stroke | Text

MAX_MARKS = 2000
MAX_TEXT = 500
COORD_LIMIT = 20_000.0


def _num(d: dict, key: str, default: float | None = None) -> float:
    v = d.get(key, default)
    if v is None:
        raise DrawError(f"missing {key!r} in {d}")
    try:
        f = float(v)
    except (TypeError, ValueError) as e:
        raise DrawError(f"{key!r} must be a number in {d}") from e
    if not -COORD_LIMIT <= f <= COORD_LIMIT:
        raise DrawError(f"{key!r} out of range in {d}")
    return f


def _points(d: dict) -> list[tuple[float, float]]:
    pts = d.get("points")
    if not isinstance(pts, list) or len(pts) < 2:
        raise DrawError(f"'points' must be a list of [x, y] (2 or more) in {d}")
    return [(_num({"x": p[0]}, "x"), _num({"y": p[1]}, "y")) for p in pts]


def parse_marks(items: Iterable[dict]) -> list[Mark]:
    """Tool input (dicts with a 'type') as marks; raises DrawError on anything malformed."""
    out: list[Mark] = []
    for d in items:
        if not isinstance(d, dict):
            raise DrawError(f"each shape must be an object, got {d!r}")
        kind = d.get("type")
        if kind == "rect":
            fill = d.get("fill", "#000")
            out.append(
                Rect(
                    _num(d, "x0"), _num(d, "y0"), _num(d, "x1"), _num(d, "y1"),
                    fill=None if fill in (None, "none", "") else parse_color(fill),
                    color=parse_color(d.get("color")),
                    width=_num(d, "width", 0.5),
                )
            )  # fmt: skip
        elif kind == "line":
            out.append(
                Line(
                    _num(d, "x0"), _num(d, "y0"), _num(d, "x1"), _num(d, "y1"),
                    color=parse_color(d.get("color")), width=_num(d, "width", 1.5),
                )
            )  # fmt: skip
        elif kind == "polygon":
            fill = d.get("fill")
            out.append(
                Polygon(
                    _points(d),
                    fill=None if fill in (None, "none", "") else parse_color(fill),
                    color=parse_color(d.get("color")),
                    width=_num(d, "width", 1.0),
                )
            )
        elif kind == "stroke":
            out.append(
                Stroke(_points(d), color=parse_color(d.get("color")), width=_num(d, "width", 1.5))
            )
        elif kind == "text":
            text = d.get("text")
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
                raise DrawError(f"'text' must be 1-{MAX_TEXT} characters in {d}")
            size = _num(d, "size", 10.0)
            if not 2 <= size <= 200:
                raise DrawError(f"'size' must be 2-200 in {d}")
            box = None
            if "box_width" in d or "box_height" in d:
                box = (_num(d, "box_width", 0) or 0.0, _num(d, "box_height", 0) or 0.0)
            out.append(
                Text(
                    _num(d, "x"), _num(d, "y"), text, size=size, bold=bool(d.get("bold")),
                    color=parse_color(d["color"]) if d.get("color") else None, box=box,
                )
            )  # fmt: skip
        else:
            raise DrawError(f"unknown shape type {kind!r}: use rect, line, polygon, stroke or text")
        if len(out) > MAX_MARKS:
            raise DrawError(f"at most {MAX_MARKS} shapes per call")
    return out


# --- FlatBuffers encoding ------------------------------------------------------------------


def _seq_id(b: flatbuffers.Builder, seq: SeqId) -> int:
    site, ts, index = seq
    b.Prep(4, 12)
    b.PrependUint32(index)
    b.PrependUint32(ts)
    b.Pad(2)
    b.PrependUint16(site)
    return b.Offset()


def _id(b: flatbuffers.Builder, site: int, ts: int) -> int:
    b.Prep(4, 8)
    b.PrependUint32(ts)
    b.Pad(2)
    b.PrependUint16(site)
    return b.Offset()


def _point(b: flatbuffers.Builder, x: float, y: float) -> int:
    b.Prep(4, 8)
    b.PrependFloat32(y)
    b.PrependFloat32(x)
    return b.Offset()


def _color(b: flatbuffers.Builder, rgba: Rgba) -> int:
    b.Prep(1, 4)
    for c in reversed(rgba):
        b.PrependUint8(c)
    return b.Offset()


def _boundary(b: flatbuffers.Builder, seq: SeqId, kind: int) -> int:
    site, ts, index = seq
    b.Prep(4, 16)
    b.Pad(3)
    b.PrependInt8(kind)
    b.PrependUint32(index)
    b.PrependUint32(ts)
    b.Pad(2)
    b.PrependUint16(site)
    return b.Offset()


def encode_path(points: list[tuple[float, float]], width: float) -> bytes:
    """An encoded centre path (see bundle.decode_path): version 0, f32 points, a move-to then
    line-tos, each with the stroke width, unit force and zero pen angles."""
    if not points or len(points) > 0xFFFF:
        raise DrawError("a stroke needs 1-65535 points")
    out = bytearray([1])  # version 0 << 3 | precision 1 (f32)
    out += len(points).to_bytes(2, "little")
    for i, (x, y) in enumerate(points):
        out.append(3 if i == 0 else 2)  # move-to, then line-to (kinds with width)
        out += struct.pack("<ff", x, y)
        out += struct.pack("<ee", width, 1.0) + b"\0\0"
    return bytes(out)


@dataclass
class _Ops:
    site: int
    ts: int  # next Lamport timestamp
    page: SeqId
    now_ms: int
    b: flatbuffers.Builder = field(default_factory=lambda: flatbuffers.Builder(1024))
    ops: list[int] = field(default_factory=list)
    ids: list[tuple[int, int]] = field(default_factory=list)

    def _op(self, tag: int, payload: int) -> tuple[int, int]:
        b, oid = self.b, (self.site, self.ts)
        self.ts += 1
        b.StartObject(6)
        b.PrependUint64Slot(1, self.now_ms, 0)
        b.PrependStructSlot(0, _id(b, *oid), 0)
        b.PrependUint8Slot(4, tag, 0)
        b.PrependUOffsetTRelativeSlot(5, payload, 0)
        self.ops.append(b.EndObject())
        self.ids.append(oid)
        return oid

    def shape(self, origin, kind: int, definition: int, color, width, fill=None) -> None:
        b = self.b
        b.StartObject(13)
        b.PrependStructSlot(0, _seq_id(b, self.page), 0)
        b.PrependStructSlot(1, _point(b, *origin), 0)
        b.PrependUint8Slot(4, kind, 0)
        b.PrependUOffsetTRelativeSlot(5, definition, 0)
        b.PrependInt8Slot(7, 1, -1)  # fixed width
        b.PrependStructSlot(9, _color(b, color), 0)
        b.PrependFloat32Slot(10, width, -1.0)
        if fill:
            b.PrependStructSlot(11, _color(b, fill), 0)
        self._op(CREATE_SHAPE, b.EndObject())

    def polygon(self, points, color, width, fill) -> None:
        b = self.b
        ox, oy = points[0]
        rel = [(x - ox, y - oy) for x, y in points]
        b.StartVector(8, len(rel), 4)
        for x, y in reversed(rel):
            _point(b, x, y)
        vec = b.EndVector()
        b.StartObject(1)
        b.PrependUOffsetTRelativeSlot(0, vec, 0)
        self.shape((ox, oy), POLYGON, b.EndObject(), color, width, fill)

    def line(self, m: Line) -> None:
        b = self.b
        b.StartObject(5)
        b.PrependStructSlot(0, _point(b, 0.0, 0.0), 0)
        b.PrependStructSlot(3, _point(b, m.x1 - m.x0, m.y1 - m.y0), 0)
        if m.arrow:
            b.PrependInt8Slot(4, m.arrow, 0)
        self.shape((m.x0, m.y0), LINE, b.EndObject(), m.color, m.width)

    def stroke(self, m: Stroke) -> None:
        b = self.b
        ox, oy = m.points[0]
        path = b.CreateByteVector(encode_path([(x - ox, y - oy) for x, y in m.points], m.width))
        b.StartObject(10)
        b.PrependStructSlot(0, _seq_id(b, self.page), 0)
        b.PrependStructSlot(1, _point(b, ox, oy), 0)
        b.PrependInt8Slot(5, 1, -1)
        b.PrependStructSlot(7, _color(b, m.color), 0)
        b.PrependFloat32Slot(8, m.width, -1.0)
        b.PrependUOffsetTRelativeSlot(9, path, 0)
        self._op(CREATE_INK, b.EndObject())

    def text(self, m: Text) -> None:
        b = self.b
        w, h = m.box or (max(m.size, 0.62 * m.size * len(m.text) + 4), 1.3 * m.size + 2)
        b.StartObject(7)
        b.PrependInt8Slot(0, 0, -1)  # a text block
        b.PrependStructSlot(2, _seq_id(b, self.page), 0)
        b.PrependStructSlot(3, _point(b, m.x, m.y), 0)
        b.PrependStructSlot(6, _point(b, w, h), 0)
        block = self._op(CREATE_BLOCK, b.EndObject())
        s = b.CreateString(m.text)
        b.StartObject(3)
        b.PrependUOffsetTRelativeSlot(1, s, 0)
        b.PrependStructSlot(2, _id(b, *block), 0)
        ins = self._op(INSERT_STRING, b.EndObject())
        # style the whole string: size (field 8: {0: float}), bold (3), colour (9)
        subs: list[tuple[int, int]] = []
        b.StartObject(1)
        b.PrependFloat32Slot(0, m.size, -1.0)
        subs.append((8, b.EndObject()))
        if m.bold:
            b.StartObject(1)
            b.PrependBoolSlot(0, True, False)
            subs.append((3, b.EndObject()))
        if m.color:
            b.StartObject(1)
            b.PrependStructSlot(0, _color(b, m.color), 0)
            subs.append((9, b.EndObject()))
        n = len(m.text)  # characters, as InsertString numbers them
        b.StartObject(10)
        b.PrependStructSlot(0, _boundary(b, (ins[0], ins[1], 0), 0), 0)
        b.PrependStructSlot(1, _boundary(b, (ins[0], ins[1], n - 1), 1), 0)
        b.PrependStructSlot(2, _id(b, *block), 0)
        for fid, off in subs:
            b.PrependUOffsetTRelativeSlot(fid, off, 0)
        self._op(MODIFY_STYLE, b.EndObject())

    def add(self, m: Mark) -> None:
        match m:
            case Rect():
                x0, x1 = sorted((m.x0, m.x1))
                y0, y1 = sorted((m.y0, m.y1))
                pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                self.polygon(pts, m.color, m.width, m.fill)
            case Line():
                self.line(m)
            case Polygon():
                self.polygon(m.points, m.color, m.width, m.fill)
            case Stroke():
                self.stroke(m)
            case Text():
                self.text(m)

    def finish(self) -> bytes:
        """The new ops alone, as an OpsBundle."""
        b = self.b
        b.StartVector(4, len(self.ops), 4)
        for off in reversed(self.ops):
            b.PrependUOffsetTRelative(off)
        vec = b.EndVector()
        b.StartObject(2)
        b.PrependUOffsetTRelativeSlot(0, vec, 0)
        b.PrependUint16Slot(1, SCHEMA_VERSION, 0)
        b.Finish(b.EndObject())
        return bytes(b.Output())


def _root(buf: bytes) -> _Table:
    return _Table(buf, struct.unpack_from("<I", buf, 0)[0])


def _op_positions(buf: bytes) -> list[int]:
    root = _root(buf)
    start, n = root._vec(0)
    return [start + 4 * i + struct.unpack_from("<I", buf, start + 4 * i)[0] for i in range(n)]


def schema_version(buf: bytes) -> int | None:
    return _root(buf).scalar(1, "<H", None)


def max_timestamp(buf: bytes) -> int:
    root = _root(buf)
    return max((op.id(0) or (0, 0))[1] for op in root.tables(0)) if root._vec(0)[1] else 0


def _pad(out: bytearray) -> None:
    out += b"\0" * (-len(out) % _ALIGN)


def append(old: bytes, fresh: bytes) -> bytes:
    """A log holding `old`'s ops then `fresh`'s, both blocks copied unchanged."""
    old_ops, new_ops = _op_positions(old), _op_positions(fresh)
    count = len(old_ops) + len(new_ops)
    version = schema_version(old)
    head = bytearray()
    head += struct.pack("<I", 12)  # root table at 12
    head += struct.pack("<HHHH", 8, 12, 8, 6)  # vtable at 4: field 0 at +8, field 1 at +6
    # the table: its vtable 8 back, 2 bytes of padding, field 1 (u16), field 0 (offset)
    head += struct.pack("<iHH", 8, 0, version if version is not None else SCHEMA_VERSION)
    head += struct.pack("<I", 4)  # field 0 at 20: the vector at 24
    head += struct.pack("<I", count)
    vec_at = len(head)
    head += b"\0" * (4 * count)
    _pad(head)
    old_base = len(head)
    head += old
    _pad(head)
    new_base = len(head)
    head += fresh
    _pad(head)
    targets = [old_base + p for p in old_ops] + [new_base + p for p in new_ops]
    for i, target in enumerate(targets):
        at = vec_at + 4 * i
        struct.pack_into("<I", head, at, target - at)
    return bytes(head)


@dataclass
class Plan:
    log: bytes  # the new change log
    ids: list[tuple[int, int]]  # the new ops' ids
    page_id: SeqId
    page_size: tuple[float, float]


def plan(note_id: str, log: bytes, page: int, marks: list[Mark], site: int) -> Plan:
    """The change log with `marks` drawn on 1-based `page`, as ops from `site`."""
    version = schema_version(log)
    if version not in KNOWN_SCHEMAS:
        raise DrawError(
            f"this note's log has schema version {version}, which this version can't write "
            f"(knows {sorted(KNOWN_SCHEMAS)}); refusing rather than guessing"
        )
    note = decode_local(note_id, log)
    if not 1 <= page <= len(note.pages):
        raise DrawError(f"the note has {len(note.pages)} pages; ask for 1-{len(note.pages)}")
    target = note.pages[page - 1]
    ops = _Ops(site, max_timestamp(log) + 1, target.id, int(time.time() * 1000))
    for m in marks:
        ops.add(m)
    return Plan(append(log, ops.finish()), ops.ids, target.id, (target.width, target.height))


_backed_up: list[Path] = []  # this process's backup, made before its first write


def _count_files(root: Path) -> int:
    return sum(len(files) for _, _, files in os.walk(root))


def backup() -> Path:
    """An APFS clone of the app's whole `Data/Library` under the cache dir, once per process;
    raises if the copy's file count differs from the original's."""
    if _backed_up:
        return _backed_up[0]
    src = local.library_dir()
    dst = local.cache_dir() / "backups" / time.strftime("%Y%m%d-%H%M%S")
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/bin/cp", "-c", "-R", str(src), str(dst)], check=True, capture_output=True)
    want, got = _count_files(src), _count_files(dst)
    if got < want:  # the app may add a file between the two walks, never remove many
        raise OSError(f"backup at {dst} has {got} files, the library {want}")
    _backed_up.append(dst)
    return dst


def site_for(note_id: str) -> int:
    """This Mac's site for the note (`note_metadata.editorSite`), from a database snapshot."""
    import uuid

    with local.snapshot() as con:
        row = con.execute(
            "SELECT editorSite FROM note_metadata WHERE id = ?", (uuid.UUID(note_id).bytes,)
        ).fetchone()
    if row is None:
        raise DrawError(f"no note {note_id} in the app's database")
    if row[0] is None:
        raise DrawError("the app has no editor site for this note yet; open it in the app once")
    return int(row[0])


def write_log(note_id: str, expected: bytes, new: bytes) -> Path:
    """Replace the note's change log with `new`, if it still holds `expected` (the app may have
    written it since it was read). Written to a temporary file beside it, then renamed."""
    path = local.data_dir() / "notes" / note_id.upper()
    if path.read_bytes() != expected:
        raise DrawError("the note changed while drawing was planned; try again")
    tmp = path.with_name(f".{path.name}.notability-mcp")
    tmp.write_bytes(new)
    os.replace(tmp, path)
    if path.read_bytes() != new:
        raise OSError("the change log didn't read back as written")
    decode_local(note_id, new)  # still decodes
    return path


def delete_op(note_id: str, log: bytes, ids: list[tuple[int, int]], site: int) -> bytes:
    """The log with one DeleteEntities op removing the entities `ids` (shapes, inks, blocks)."""
    b = flatbuffers.Builder(256)
    b.StartVector(8, len(ids), 4)
    for s, t in reversed(ids):
        _id(b, s, t)
    vec = b.EndVector()
    b.StartObject(4)
    b.PrependUOffsetTRelativeSlot(0, vec, 0)
    payload = b.EndObject()
    ops = _Ops(site, max_timestamp(log) + 1, (0, 0, 0), int(time.time() * 1000), b=b)
    ops._op(DELETE_ENTITIES, payload)
    return append(log, ops.finish())
