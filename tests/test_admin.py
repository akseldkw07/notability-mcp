"""The opt-in note admin tools (rename, delete to Recently Deleted, restore, move). Nothing here
talks to Notability: the library feed and the op-log endpoints are replaced by a fake server
that applies what it's sent the way the real one does."""

import copy
import json
import struct
import uuid
from pathlib import Path

import flatbuffers
import pytest
from mcp import Client
from mcp.server import MCPServer

from notability_mcp import admin, api, server
from notability_mcp.bundle import build_note, read_ops

NOTE = "0961b96f-1e7f-455e-9c73-a42d9c79d0ac"
KEEP = "5cf5d858-932a-4b15-a462-2d40dce9a1aa"
GONE = "11111111-2222-4333-8444-555555555555"
SHARED = "99999999-2222-4333-8444-555555555555"


def library() -> dict:
    return {
        "sequenceId": 3,
        "privateSpace": {
            "id": "ws-1",
            "folders": [
                {"id": "f-sleep", "title": "Sleep", "parentId": None},
                {"id": "f-2025", "title": "2025", "parentId": "f-sleep"},
                {"id": "f-work", "title": "Work", "parentId": None},
                {"id": "f-work-2025", "title": "2025", "parentId": "f-work"},
            ],
            "notes": [
                {"id": NOTE, "title": "Sleep log 8 weeks", "folderId": "f-sleep"},
                {"id": KEEP, "title": "CBT-I Sleep Log", "folderId": "f-sleep"},
                {"id": GONE, "title": "Old", "folderId": "f-sleep", "deletedAt": 1797000000000},
            ],
        },
        "sharedSpaces": [],
        "sharedNotes": [{"id": SHARED, "title": "Theirs"}],
        "permanentlyDeletedNotes": [],
    }


def _id(b: flatbuffers.Builder, site: int, ts: int) -> int:
    b.Prep(4, 8)
    b.PrependUint32(ts)
    b.Pad(2)
    b.PrependUint16(site)
    return b.Offset()


def note_bundle(site: int, ops: list[tuple[int, int, str]]) -> bytes:
    """A NoteBundle {2: editorSite, 6: ops} whose ops each set the title. Like the server's, it
    leaves out site 0, the field's default."""
    b = flatbuffers.Builder(512)
    offs = []
    for s, ts, title in ops:
        text = b.CreateString(title)
        b.StartObject(1)
        b.PrependUOffsetTRelativeSlot(0, text, 0)
        set_string = b.EndObject()
        b.StartObject(11)
        b.PrependUOffsetTRelativeSlot(0, set_string, 0)
        meta = b.EndObject()
        b.StartObject(7)
        b.PrependStructSlot(0, _id(b, s, ts), 0)
        b.PrependUint8Slot(4, admin.SET_METADATA, 0)
        b.PrependUOffsetTRelativeSlot(5, meta, 0)
        offs.append(b.EndObject())
    b.StartVector(4, len(offs), 4)
    for o in reversed(offs):
        b.PrependUOffsetTRelative(o)
    vec = b.EndVector()
    b.StartObject(8)
    b.PrependUint16Slot(2, site, 0)
    b.PrependUOffsetTRelativeSlot(6, vec, 0)
    b.Finish(b.EndObject())
    return bytes(b.Output())


def mutation_response(acks: list[tuple[tuple[int, int], str | None]]) -> bytes:
    """A NoteMutationResponse {1: [OpAck {0: id, 2: nakError}]}."""
    b = flatbuffers.Builder(256)
    offs = []
    for (site, ts), nak in acks:
        nak_off = b.CreateString(nak) if nak else None
        b.StartObject(5)
        b.PrependStructSlot(0, _id(b, site, ts), 0)
        if nak_off is not None:
            b.PrependUOffsetTRelativeSlot(2, nak_off, 0)
        offs.append(b.EndObject())
    b.StartVector(4, len(offs), 4)
    for o in reversed(offs):
        b.PrependUOffsetTRelative(o)
    vec = b.EndVector()
    b.StartObject(2)
    b.PrependUOffsetTRelativeSlot(1, vec, 0)
    b.Finish(b.EndObject())
    return bytes(b.Output())


class FakeNotability:
    """The library feed and op-log endpoints, applying changes as the server does."""

    def __init__(self) -> None:
        self.library = library()
        self.mutations: list[dict] = []
        self.appended: list[tuple[str, int, bytes]] = []
        self.ops = {NOTE: [(3, 10, "Sleep log 8 weeks")], KEEP: [(0, 5, "CBT-I Sleep Log")]}
        self.reject: str | None = None

    def note(self, note_id: str) -> dict:
        return next(n for n in self.library["privateSpace"]["notes"] if n["id"] == note_id)

    def apply(self, m: dict) -> None:
        self.mutations.append(m)
        if "deleteNote" in m:
            self.note(m["deleteNote"]["noteId"])["deletedAt"] = m["timestamp"]
        elif "undeleteNote" in m:
            self.note(m["undeleteNote"]["noteId"]).pop("deletedAt", None)
        elif "modifyNote" in m:
            p = m["modifyNote"]
            self.note(p["noteId"])["folderId"] = p["moveToFolder"]["parentId"]
        else:
            raise AssertionError(f"unexpected mutation {m}")

    def install(self, monkeypatch) -> None:
        fake = self

        class Session:
            def __init__(self, token: str, timeout: float = 60) -> None:
                assert token == "tok"

            def __enter__(self):
                self.library = copy.deepcopy(fake.library)
                return self

            def __exit__(self, *exc):
                return None

            def mutate(self, mutations):
                if fake.reject:
                    raise api.ApiError(fake.reject)
                for m in mutations:
                    fake.apply(m)
                return [m["idempotencyKey"] for m in mutations]

        def append_ops(token, note_id, site, body):
            fake.appended.append((note_id, site, body))
            got = read_ops(body, 0)
            if not fake.reject:
                title = build_note(note_id, got).title
                fake.ops[note_id].append((got[0][0][0], got[0][0][1], title or ""))
                fake.note(note_id)["title"] = title
            return mutation_response([(oid, fake.reject) for oid, _, _ in got])

        monkeypatch.setattr(api, "MetadataSession", Session)
        monkeypatch.setattr(
            api, "fetch_library", lambda token, timeout=60: copy.deepcopy(fake.library)
        )
        monkeypatch.setattr(
            api, "fetch_bundle", lambda token, nid, dev: note_bundle(7, fake.ops[nid])
        )
        monkeypatch.setattr(api, "append_ops", append_ops)
        monkeypatch.setattr(admin, "VERIFY_TIMEOUT", 0.0)


@pytest.fixture
def fake(monkeypatch, tmp_path) -> FakeNotability:
    monkeypatch.setenv("NOTABILITY_TOKEN", "tok")
    monkeypatch.setenv("NOTABILITY_MCP_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("NOTABILITY_LIBRARY_DIR", str(tmp_path / "Library"))
    f = FakeNotability()
    f.install(monkeypatch)
    return f


# --- the pieces ------------------------------------------------------------------------------


def test_rename_event_is_a_set_metadata_title_op():
    ops = read_ops(admin.rename_event(9, 1234, "New title", 5), 0)
    assert [(oid, tag) for oid, tag, _ in ops] == [((9, 1234), admin.SET_METADATA)]
    assert build_note("n", ops).title == "New title"


def test_bundle_clock_reads_the_editor_site_and_newest_op():
    assert admin.bundle_clock(note_bundle(7, [(0, 4, "a"), (3, 11, "b")])) == (7, 11)
    assert admin.bundle_clock(note_bundle(0, [(0, 4, "a")])) == (0, 4)  # the note's creator


def test_acks_and_naks_are_read():
    acks = admin.parse_acks(mutation_response([((7, 12), None), ((7, 13), "stale")]))
    assert [(a.id, a.nak) for a in acks] == [((7, 12), None), ((7, 13), "stale")]


def _cookie(name: str, value: str, expires: float) -> bytes:
    """One record of a binarycookies page: header (56 bytes) then its strings."""
    domain = b"notability.com\0"
    strings = domain + name.encode() + b"\0" + b"/\0" + value.encode() + b"\0"
    base = 56
    offs = [base, base + len(domain), base + len(domain) + len(name) + 1]
    offs.append(offs[2] + 2)
    size = base + len(strings)
    head = struct.pack("<IIII", size, 0, 0, 0) + struct.pack("<4I", *offs) + b"\0" * 8
    head += struct.pack("<dd", expires - admin.MAC_EPOCH, 0.0)
    return head + strings


def _cookie_file(*records: bytes) -> bytes:
    at = 8 + 4 * len(records) + 4
    offsets = []
    for r in records:
        offsets.append(at)
        at += len(r)
    page = struct.pack(">I", 0x100) + struct.pack("<I", len(records))
    page += struct.pack(f"<{len(records)}I", *offsets) + b"\0" * 4 + b"".join(records)
    return b"cook" + struct.pack(">I", 1) + struct.pack(">I", len(page)) + page


def test_the_apps_session_cookie_is_found_unless_expired(tmp_path):
    path = tmp_path / "Cookies.binarycookies"
    path.write_bytes(_cookie_file(_cookie("other", "x", 4e9), _cookie("nb-auth-token", "jwt", 4e9)))
    assert admin.app_session_token(path) == "jwt"
    path.write_bytes(_cookie_file(_cookie("nb-auth-token", "jwt", 1e9)))
    assert admin.app_session_token(path) is None
    assert admin.app_session_token(tmp_path / "missing") is None
    path.write_bytes(b"garbage")
    assert admin.app_session_token(path) is None


def test_token_order_env_then_keychain_then_app_only_if_opted_in(monkeypatch, tmp_path):
    import keyring

    monkeypatch.setattr(admin, "app_session_token", lambda: "from-app")
    monkeypatch.setattr(keyring, "get_password", lambda s, u: None)
    monkeypatch.delenv("NOTABILITY_MCP_TOKEN_FROM_APP", raising=False)
    monkeypatch.setenv("NOTABILITY_TOKEN", "from-env")
    assert admin.session_token() == "from-env"
    monkeypatch.delenv("NOTABILITY_TOKEN")
    # the app's cookie is off by default
    with pytest.raises(admin.AdminError, match="No Notability session"):
        admin.session_token()
    monkeypatch.setattr(keyring, "get_password", lambda s, u: "from-keychain")
    assert admin.session_token() == "from-keychain"
    monkeypatch.setattr(keyring, "get_password", lambda s, u: None)
    monkeypatch.setenv("NOTABILITY_MCP_TOKEN_FROM_APP", "1")
    assert admin.session_token() == "from-app"
    monkeypatch.setenv("NOTABILITY_MCP_TOKEN_FROM_APP", "0")
    with pytest.raises(admin.AdminError, match="No Notability session"):
        admin.session_token()


def test_folders_resolve_by_title_path_or_id():
    lib = library()
    assert admin.resolve_folder(lib, "sleep") == ("f-sleep", "Sleep")
    assert admin.resolve_folder(lib, "Work/2025") == ("f-work-2025", "Work/2025")
    assert admin.resolve_folder(lib, "F-2025") == ("f-2025", "Sleep/2025")
    with pytest.raises(admin.AdminError, match="several folders"):
        admin.resolve_folder(lib, "2025")
    with pytest.raises(admin.AdminError, match="No folder"):
        admin.resolve_folder(lib, "Nope")


def test_unknown_shared_and_malformed_notes_are_refused():
    lib = library()
    with pytest.raises(admin.AdminError, match="No note"):
        admin.find_note(lib, str(uuid.uuid4()))
    with pytest.raises(admin.AdminError, match="shared with you"):
        admin.find_note(lib, SHARED)
    with pytest.raises(admin.AdminError, match="note id"):
        admin.find_note(lib, "Sleep log 8 weeks")


def test_mutation_envelope():
    m = api.mutation("deleteNote", {"noteId": NOTE}, now_ms=5)
    assert m["timestamp"] == 5 and m["deleteNote"] == {"noteId": NOTE}
    assert uuid.UUID(m["idempotencyKey"])


def test_socket_events_parse_with_and_without_an_ack_id():
    assert api.parse_event('42/metadata,17["change-ack",{"a":1}]') == ("change-ack", [{"a": 1}])
    assert api.parse_event('42/metadata,["partial-update",{}]') == ("partial-update", [{}])
    assert api.parse_event("40/metadata,{}") is None


# --- the actions -----------------------------------------------------------------------------


def test_delete_moves_to_recently_deleted_and_restore_brings_it_back(fake):
    dry = admin.trash(NOTE, dry_run=True)
    assert dry.title == "Sleep log 8 weeks" and dry.folder == "Sleep" and not dry.done
    assert fake.mutations == []

    done = admin.trash(NOTE)
    assert [k for m in fake.mutations for k in m if k.endswith("Note")] == ["deleteNote"]
    assert done.verified and done.after["trashed"] and "restore" in (done.undo or "")
    saved = json.loads((Path(done.backup or "") / "library-entry.json").read_text())
    assert saved["title"] == "Sleep log 8 weeks"

    with pytest.raises(admin.AdminError, match="already in Recently Deleted"):
        admin.trash(NOTE)
    back = admin.restore(NOTE)
    assert back.verified and not back.after["trashed"]
    with pytest.raises(admin.AdminError, match="isn't in Recently Deleted"):
        admin.restore(NOTE)
    assert not any("permanentlyDeleteNote" in m for m in fake.mutations)
    assert "deletedAt" not in fake.note(KEEP)


def test_move_sends_move_to_folder_in_the_users_workspace(fake):
    out = admin.move(NOTE, "Work/2025")
    [m] = fake.mutations
    assert m["modifyNote"] == {
        "noteId": NOTE,
        "moveToFolder": {"parentId": "f-work-2025", "workspaceId": "ws-1"},
    }
    assert out.verified and out.after["folder"] == "Work/2025"
    assert out.undo == f"notability_move_note(note_id='{NOTE}', folder='Sleep')"
    with pytest.raises(admin.AdminError, match="already in"):
        admin.move(NOTE, "Work/2025")


def test_rename_appends_a_title_op_after_the_newest(fake):
    assert admin.rename(NOTE, "  Old   duplicate ", dry_run=True).done is False
    assert fake.appended == []
    out = admin.rename(NOTE, "  Old   duplicate ")
    [(nid, site, body)] = fake.appended
    [(oid, _, _)] = read_ops(body, 0)
    assert nid == NOTE and site == 7 and oid == (7, 11)
    assert out.verified and out.after["title"] == "Old duplicate"
    assert (Path(out.backup or "") / "server-bundle.bin").exists()
    assert fake.note(KEEP)["title"] == "CBT-I Sleep Log"


def test_rename_refusals(fake):
    with pytest.raises(admin.AdminError, match="empty"):
        admin.rename(NOTE, "   ")
    with pytest.raises(admin.AdminError, match="already titled"):
        admin.rename(NOTE, "Sleep log 8 weeks")
    with pytest.raises(admin.AdminError, match="Recently Deleted"):
        admin.rename(GONE, "x")
    fake.reject = "nope"
    with pytest.raises(admin.AdminError, match="refused"):
        admin.rename(NOTE, "x")


def test_a_rejected_mutation_is_an_error_not_a_success(fake):
    fake.reject = "server said no"
    with pytest.raises(api.ApiError, match="server said no"):
        admin.trash(NOTE)


# --- the MCP tools ---------------------------------------------------------------------------


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _app() -> MCPServer:
    app = MCPServer("test")
    server.add_note_admin(app)
    return app


@pytest.mark.anyio
async def test_tools_are_registered_and_report_the_change(fake):
    async with Client(_app(), raise_exceptions=True) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {
            "notability_rename_note",
            "notability_delete_note",
            "notability_restore_note",
            "notability_move_note",
        }
        dry = await client.call_tool("notability_delete_note", {"note_id": NOTE, "dry_run": True})
        out = dry.structured_content or {}
        assert out["title"] == "Sleep log 8 weeks" and out["dry_run"] and not out["done"]
        done = await client.call_tool("notability_delete_note", {"note_id": NOTE})
        assert (done.structured_content or {})["after"]["trashed"] is True


@pytest.mark.anyio
async def test_tool_errors_name_the_problem(fake):
    async with Client(_app()) as client:
        result = await client.call_tool("notability_delete_note", {"note_id": str(uuid.uuid4())})
    assert result.is_error
    assert "No note" in result.content[0].text  # type: ignore[union-attr]
