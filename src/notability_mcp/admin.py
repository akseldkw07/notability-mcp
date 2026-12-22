"""Rename, trash, restore and move notes through Notability's own sync service.

These are the requests Notability's web app makes for the same actions, as mapped by
notability-cli (MIT, docs/PROTOCOL.md at d49dc45; see THIRD_PARTY_NOTICES.md):

- trash / restore / move are library mutations on the `/metadata` Socket.IO feed:
  `deleteNote{noteId}` (to Recently Deleted, never a purge), `undeleteNote{noteId}`, and
  `modifyNote{noteId, moveToFolder{parentId, workspaceId}}`;
- a title is not a library field: it is a `SetMetadata{title}` op in the note's own op log
  (last writer wins), appended with `PUT /collab-api/note/{id}/append`. The server then
  updates the library's title itself.

The server pushes each change to every signed-in device, the Mac app included, so nothing on
this Mac is written and the app needn't restart. `permanentlyDeleteNote` is never sent.

Each action is checked against the live library first (the note exists, is the user's own, and
isn't already in the asked-for state), its title echoed back, and what it changes is saved
under the cache dir's `backups/` before anything is sent.
"""

import json
import os
import struct
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import flatbuffers

from notability_mcp import api, local
from notability_mcp.bundle import _Table, read_ops

SET_METADATA = 1  # PayloadUnion tag
MAX_TITLE = 200
VERIFY_TIMEOUT = 20.0  # seconds to wait for the server's library to show a change
MAC_EPOCH = 978307200  # 2001-01-01, the epoch of Apple's cookie dates


class AdminError(ValueError):
    pass


# --- the session token -----------------------------------------------------------------------


def app_cookies_path() -> Path:
    return local.library_dir() / "Cookies" / "Cookies.binarycookies"


def parse_binary_cookies(data: bytes) -> list[dict[str, Any]]:
    """Cookies from an Apple `Cookies.binarycookies` file: domain, name, path, value and
    expiry (Unix seconds). Raises ValueError on a file that isn't one."""
    if data[:4] != b"cook":
        raise ValueError("not a binarycookies file")
    (pages,) = struct.unpack_from(">I", data, 4)
    sizes = struct.unpack_from(f">{pages}I", data, 8)
    at, out = 8 + 4 * pages, []
    for size in sizes:
        page = data[at : at + size]
        at += size
        (count,) = struct.unpack_from("<I", page, 4)
        for start in struct.unpack_from(f"<{count}I", page, 8):
            rec = page[start:]
            url, name, path, value = struct.unpack_from("<4I", rec, 16)
            (expiry,) = struct.unpack_from("<d", rec, 40)

            def text(offset: int, rec: bytes = rec) -> str:
                return rec[offset : rec.index(b"\0", offset)].decode("utf-8", "replace")

            out.append(
                {
                    "domain": text(url),
                    "name": text(name),
                    "path": text(path),
                    "value": text(value),
                    "expires": expiry + MAC_EPOCH,
                }
            )
    return out


def app_session_token(path: Path | None = None) -> str | None:
    """The `nb-auth-token` cookie the signed-in Notability Mac app keeps for notability.com, if
    it has one that hasn't expired. Read from the app's container (needs Full Disk Access, as
    `sync --source local` does); never written anywhere."""
    path = path or app_cookies_path()
    try:
        cookies = parse_binary_cookies(path.read_bytes())
    except (OSError, ValueError, struct.error):
        return None
    now = time.time()
    for c in cookies:
        if (
            c["name"] == "nb-auth-token"
            and c["domain"].lstrip(".") == "notability.com"
            and c["value"]
            and c["expires"] > now
        ):
            return c["value"]
    return None


def session_token() -> str:
    """NOTABILITY_TOKEN, else the token `notability-mcp login` stored in the keychain, else the
    Mac app's own session, but only if NOTABILITY_MCP_TOKEN_FROM_APP=1 (off by default)."""
    if env := os.environ.get("NOTABILITY_TOKEN"):
        return env
    try:
        import keyring

        if stored := keyring.get_password("notability-mcp", "nb-auth-token"):
            return stored
    except Exception:  # no keychain (e.g. headless Linux): fall through
        pass
    from_app = os.environ.get("NOTABILITY_MCP_TOKEN_FROM_APP", "0") == "1"
    if from_app and (token := app_session_token()):
        return token
    raise AdminError(
        "No Notability session: run `notability-mcp login` (stores your token in the keychain) "
        "or set NOTABILITY_TOKEN."
    )


# --- the library -----------------------------------------------------------------------------


def _space(library: dict) -> dict:
    return library.get("privateSpace") or {}


def folder_paths(library: dict) -> dict[str, str]:
    """Folder id -> 'Parent/Child' path, for the user's own folders."""
    folders = {f["id"]: f for f in _space(library).get("folders") or [] if f.get("id")}
    out: dict[str, str] = {}
    for fid in folders:
        parts, seen, cur = [], set(), folders.get(fid)
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            parts.append(cur.get("title") or "Untitled")
            cur = folders.get(cur.get("parentId") or "")
        out[fid] = "/".join(reversed(parts))
    return out


def find_note(library: dict, note_id: str) -> dict:
    """The user's own note `note_id` (trashed or not); AdminError if there's none."""
    try:
        wanted = str(uuid.UUID(note_id))
    except ValueError as e:
        raise AdminError("note_id must be a note id from search or list results.") from e
    for n in _space(library).get("notes") or []:
        if str(n.get("id", "")).lower() == wanted:
            return n
    shared = list(library.get("sharedNotes") or [])
    for space in library.get("sharedSpaces") or []:
        shared += space.get("notes") or []
    if any(str(n.get("id", "")).lower() == wanted for n in shared):
        raise AdminError("That note is shared with you, not yours; refusing to change it.")
    if wanted in {str(i).lower() for i in library.get("permanentlyDeletedNotes") or []}:
        raise AdminError("That note was permanently deleted; it can't be changed or restored.")
    raise AdminError(f"No note {wanted} in your Notability library.")


def is_trashed(note: dict) -> bool:
    return bool(note.get("deletedAt"))


def resolve_folder(library: dict, spec: str) -> tuple[str, str]:
    """(id, path) of the folder named by id, 'Parent/Child' path or unique title (both
    case-insensitive)."""
    paths = folder_paths(library)
    want = spec.strip().strip("/")
    if not want:
        raise AdminError("folder is empty.")
    if want.lower() in paths:
        return want.lower(), paths[want.lower()]
    by_path = [(fid, p) for fid, p in paths.items() if p.lower() == want.lower()]
    if len(by_path) == 1:
        return by_path[0]
    by_title = [(fid, p) for fid, p in paths.items() if p.split("/")[-1].lower() == want.lower()]
    if len(by_title) == 1:
        return by_title[0]
    if by_path or by_title:
        options = ", ".join(sorted(p for _, p in by_path or by_title))
        raise AdminError(f"{spec!r} matches several folders ({options}); give the full path.")
    raise AdminError(f"No folder {spec!r}. Folders are listed by notability_list_notes.")


def describe(library: dict, note: dict) -> dict[str, Any]:
    folder = note.get("folderId")
    return {
        "note_id": str(note.get("id", "")).lower(),
        "title": note.get("title") or "Untitled",
        "folder": folder_paths(library).get(folder) if folder else None,
        "trashed": is_trashed(note),
    }


# --- the op log: renaming --------------------------------------------------------------------


def rename_event(site: int, timestamp: int, title: str, now_ms: int) -> bytes:
    """An AppendOpsEvent{ops: [Op{SetMetadata{title: SetString{value}}}]} with id (site,
    timestamp): the op the app writes when a note is renamed. The event has no schema version
    (the web app sends none either) and SetMetadata.title is the same in every one seen (9 to
    27), so renaming needs no check like draw's."""
    b = flatbuffers.Builder(256)
    text = b.CreateString(title)
    b.StartObject(1)  # SetString
    b.PrependUOffsetTRelativeSlot(0, text, 0)
    set_string = b.EndObject()
    b.StartObject(11)  # SetMetadata
    b.PrependUOffsetTRelativeSlot(0, set_string, 0)
    meta = b.EndObject()
    b.StartObject(7)  # Op
    b.PrependUint64Slot(1, now_ms, 0)
    b.Prep(4, 8)  # Id struct {site: u16, (pad 2), timestamp: u32}, inline in the table
    b.PrependUint32(timestamp)
    b.Pad(2)
    b.PrependUint16(site)
    b.PrependStructSlot(0, b.Offset(), 0)
    b.PrependUint8Slot(4, SET_METADATA, 0)
    b.PrependUOffsetTRelativeSlot(5, meta, 0)
    op = b.EndObject()
    b.StartVector(4, 1, 4)
    b.PrependUOffsetTRelative(op)
    ops = b.EndVector()
    b.StartObject(1)  # AppendOpsEvent
    b.PrependUOffsetTRelativeSlot(0, ops, 0)
    b.Finish(b.EndObject())
    return bytes(b.Output())


def bundle_clock(bundle: bytes) -> tuple[int, int]:
    """(editorSite, newest Lamport timestamp) of a NoteBundle. Site 0 (the device that made the
    note) is the field's default, so the server leaves it out."""
    root = _Table(bundle, struct.unpack_from("<I", bundle, 0)[0])
    site = root.scalar(2, "<H", 0)
    newest = max((oid[1] for oid, _, _ in read_ops(bundle, 6)), default=0)
    return site, newest


def local_clock(note_id: str) -> int:
    """The newest timestamp in the Mac app's change log for the note (it may hold ops the
    server hasn't seen yet); 0 if it has none."""
    try:
        log = local.change_log(note_id.upper())
        return max((oid[1] for oid, _, _ in read_ops(log, 0)), default=0) if log else 0
    except (OSError, struct.error, IndexError):
        return 0


@dataclass
class Ack:
    id: tuple[int, int] | None
    nak: str | None
    duplicate: bool


def parse_acks(response: bytes) -> list[Ack]:
    """The acks in a NoteMutationResponse{noteId, acks: [OpAck{id, op, nakError, duplicate}]}."""
    root = _Table(response, struct.unpack_from("<I", response, 0)[0])
    return [Ack(a.id(0), a.string(2), bool(a.scalar(3, "<?", False))) for a in root.tables(1)]


def check_title(title: str) -> str:
    clean = " ".join(title.split())
    if not clean:
        raise AdminError("title is empty.")
    if len(clean) > MAX_TITLE:
        raise AdminError(f"title is longer than {MAX_TITLE} characters.")
    return clean


# --- backups ---------------------------------------------------------------------------------


def device_id() -> str:
    """A stable random id for this install's admin requests (the server gives each device its
    own editor site per note)."""
    path = local.cache_dir() / "admin-device-id"
    try:
        return str(uuid.UUID(path.read_text().strip()))
    except (OSError, ValueError):
        new = str(uuid.uuid4())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new)
        return new


def backup(action: str, note: dict, bundle: bytes | None = None) -> Path:
    """Save what an action changes before it's sent: the note's library entry, its op log
    from the server if fetched, and the Mac app's change log for it if there is one."""
    note_id = str(note.get("id", "")).lower()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = local.cache_dir() / "backups" / f"{stamp}-{action}-{note_id[:8]}"
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "library-entry.json").write_text(json.dumps(note, indent=2, sort_keys=True))
    if bundle:
        (dst / "server-bundle.bin").write_bytes(bundle)
    try:
        if log := local.change_log(note_id.upper()):
            (dst / "local-change-log.bin").write_bytes(log)
    except OSError:
        pass
    return dst


# --- actions ---------------------------------------------------------------------------------


@dataclass
class Result:
    action: str
    note_id: str
    title: str
    folder: str | None
    dry_run: bool
    done: bool
    verified: bool | None
    detail: str
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    backup: str | None = None
    undo: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _verify(token: str, note_id: str, ok, timeout: float = VERIFY_TIMEOUT) -> tuple[bool, dict]:
    """Re-read the library until `ok(entry)` holds or `timeout` passes."""
    deadline = time.monotonic() + timeout
    while True:
        library = api.fetch_library(token)
        note = find_note(library, note_id)
        if ok(note) or time.monotonic() > deadline:
            return ok(note), describe(library, note)
        time.sleep(2.0)


def _session(token: str) -> api.MetadataSession:
    return api.MetadataSession(token, timeout=60)


def trash(note_id: str, dry_run: bool = False, token: str | None = None) -> Result:
    """Move a note to Recently Deleted (`deleteNote`); never purges."""
    token = token or session_token()
    with _session(token) as s:
        note = find_note(s.library, note_id)
        before = describe(s.library, note)
        nid = before["note_id"]
        base = dict(note_id=nid, title=before["title"], folder=before["folder"], before=before)
        undo = f"notability_restore_note(note_id='{nid}'), or in the app: Recently Deleted"
        if is_trashed(note):
            raise AdminError(f"{before['title']!r} is already in Recently Deleted.")
        if dry_run:
            return Result(
                "delete", dry_run=True, done=False, verified=None, undo=undo,
                detail=f"would move {before['title']!r} ({before['folder']}) to Recently "
                "Deleted", **base,
            )  # fmt: skip
        saved = backup("delete", note)
        s.mutate([api.mutation("deleteNote", {"noteId": nid})])
    verified, after = _verify(token, nid, is_trashed)
    return Result(
        "delete", dry_run=False, done=True, verified=verified, after=after, backup=str(saved),
        undo=undo + " > select the note > Recover",
        detail=f"moved {before['title']!r} to Recently Deleted (recoverable; not purged)",
        **base,
    )  # fmt: skip


def restore(note_id: str, dry_run: bool = False, token: str | None = None) -> Result:
    """Bring a note back from Recently Deleted (`undeleteNote`)."""
    token = token or session_token()
    with _session(token) as s:
        note = find_note(s.library, note_id)
        before = describe(s.library, note)
        nid = before["note_id"]
        base = dict(note_id=nid, title=before["title"], folder=before["folder"], before=before)
        if not is_trashed(note):
            raise AdminError(f"{before['title']!r} isn't in Recently Deleted.")
        if dry_run:
            return Result(
                "restore", dry_run=True, done=False, verified=None,
                detail=f"would restore {before['title']!r} from Recently Deleted", **base,
            )  # fmt: skip
        saved = backup("restore", note)
        s.mutate([api.mutation("undeleteNote", {"noteId": nid})])
    verified, after = _verify(token, nid, lambda n: not is_trashed(n))
    return Result(
        "restore", dry_run=False, done=True, verified=verified, after=after,
        backup=str(saved), undo=f"notability_delete_note(note_id='{nid}')",
        detail=f"restored {before['title']!r} from Recently Deleted", **base,
    )  # fmt: skip


def move(note_id: str, folder: str, dry_run: bool = False, token: str | None = None) -> Result:
    """Move a note into another of the user's folders (`modifyNote.moveToFolder`)."""
    token = token or session_token()
    with _session(token) as s:
        note = find_note(s.library, note_id)
        before = describe(s.library, note)
        nid = before["note_id"]
        base = dict(note_id=nid, title=before["title"], folder=before["folder"], before=before)
        if is_trashed(note):
            raise AdminError(f"{before['title']!r} is in Recently Deleted; restore it first.")
        target, path = resolve_folder(s.library, folder)
        if note.get("folderId") == target:
            raise AdminError(f"{before['title']!r} is already in {path}.")
        undo = (
            f"notability_move_note(note_id='{nid}', folder='{before['folder']}')"
            if before["folder"]
            else None
        )
        if dry_run:
            return Result(
                "move", dry_run=True, done=False, verified=None, undo=undo,
                detail=f"would move {before['title']!r} from {before['folder']} to {path}",
                **base,
            )  # fmt: skip
        saved = backup("move", note)
        workspace = _space(s.library).get("id")
        s.mutate([api.mutation(
            "modifyNote",
            {"noteId": nid, "moveToFolder": {"parentId": target, "workspaceId": workspace}},
        )])  # fmt: skip
    verified, after = _verify(token, nid, lambda n: n.get("folderId") == target)
    return Result(
        "move", dry_run=False, done=True, verified=verified, after=after, backup=str(saved),
        undo=undo, detail=f"moved {before['title']!r} from {before['folder']} to {path}",
        **base,
    )  # fmt: skip


def rename(note_id: str, title: str, dry_run: bool = False, token: str | None = None) -> Result:
    """Retitle a note: a `SetMetadata{title}` op appended to its op log."""
    new = check_title(title)
    token = token or session_token()
    library = api.fetch_library(token)
    note = find_note(library, note_id)
    before = describe(library, note)
    nid = before["note_id"]
    base = dict(note_id=nid, title=before["title"], folder=before["folder"], before=before)
    undo = f"notability_rename_note(note_id='{nid}', title={before['title']!r})"
    if is_trashed(note):
        raise AdminError(f"{before['title']!r} is in Recently Deleted; restore it first.")
    if before["title"] == new:
        raise AdminError(f"The note is already titled {new!r}.")
    if dry_run:
        return Result(
            "rename", dry_run=True, done=False, verified=None, undo=undo,
            detail=f"would rename {before['title']!r} to {new!r}", **base,
        )  # fmt: skip
    bundle = api.fetch_bundle(token, nid, device_id())
    if not bundle:
        raise AdminError("The note has no op log on the server yet; open it in the app once.")
    site, newest = bundle_clock(bundle)
    saved = backup("rename", note, bundle)
    now = int(time.time() * 1000)
    timestamp = max(newest, local_clock(nid)) + 1
    acks = parse_acks(api.append_ops(token, nid, site, rename_event(site, timestamp, new, now)))
    if not acks or any(a.nak for a in acks):
        raise AdminError(f"Notability refused the rename: {[a.nak for a in acks]}")
    verified, after = _verify(token, nid, lambda n: n.get("title") == new)
    return Result(
        "rename", dry_run=False, done=True, verified=verified, after=after, backup=str(saved),
        undo=undo, detail=f"renamed {before['title']!r} to {new!r} (op {site}:{timestamp})",
        **base,
    )  # fmt: skip
