"""Notability's private web API: the library over Socket.IO, note bundles and files over HTTP.

Unofficial and undocumented; mapped by notability-cli (docs/PROTOCOL.md at d49dc45). Requests
carry the web app's client-* headers, since the server forces updates on old client versions.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from importlib.metadata import version

from websockets.sync.client import connect

BASE = "https://notability.com"
SOCKET = "wss://notability.com/collab-api/socket.io/?EIO=4&transport=websocket"
NAMESPACE = "/metadata"
CLIENT_HEADERS = {
    "client-platform": "WEB",
    "client-version": os.environ.get("NOTABILITY_CLIENT_VERSION", "26.43.7"),
    "client-git-hash": "87273d83f7c62268c52d63d2ce48f16a4572e590",
    "client-build-time": "1792773738731",
}
USER_AGENT = f"notability-mcp/{version('notability-mcp')}"
MIN_INTERVAL = 0.25  # seconds between HTTP requests
RETRIES = 4


class ApiError(RuntimeError):
    pass


class AuthError(ApiError):
    pass


def fetch_library(token: str, timeout: float = 60) -> dict:
    """The whole library (folders, organizers, notes), as the web app receives it on connect."""
    with MetadataSession(token, timeout) as session:
        return session.library


def parse_event(message: str) -> tuple[str, list] | None:
    """(event, args) of a `42/metadata,[ackId]["event", ...]` packet; None for anything else."""
    prefix = f"42{NAMESPACE},"
    if not message.startswith(prefix):
        return None
    try:
        event, *args = json.loads(message.removeprefix(prefix).lstrip("0123456789"))
    except (ValueError, TypeError):
        return None
    return str(event), args


def mutation(kind: str, payload: dict, now_ms: int | None = None) -> dict:
    """A library mutation in the envelope the web app's metadata manager sends."""
    stamp = int(time.time() * 1000) if now_ms is None else now_ms
    return {"idempotencyKey": str(uuid.uuid4()), "timestamp": stamp, kind: payload}


class MetadataSession:
    """One connection to the library feed (Socket.IO namespace /metadata): `library` is the
    library the server sends on connect; `mutate` sends library changes (trash, restore, move)
    the way the web app does and waits for the server to acknowledge each one."""

    def __init__(self, token: str, timeout: float = 60) -> None:
        self.token, self.timeout = token, timeout
        self.library: dict = {}

    def __enter__(self) -> "MetadataSession":
        headers = {
            "Origin": BASE,
            "Cookie": f"nb-auth-token={self.token}",
            "User-Agent": USER_AGENT,
        }
        self._cm = connect(
            SOCKET, additional_headers=headers, max_size=2**28, open_timeout=self.timeout
        )
        self.ws = self._cm.__enter__()
        try:
            if not str(self.ws.recv(self.timeout)).startswith("0"):
                raise ApiError("Unexpected Socket.IO handshake from Notability.")
            hello = {"token": self.token, "query": CLIENT_HEADERS}
            self.ws.send(f"40{NAMESPACE}," + json.dumps(hello))
            self.library = self._wait({"partial-update"})[0]
        except BaseException:
            self._cm.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._cm.__exit__(*exc)  # type: ignore[arg-type]

    def _wait(self, events: set[str]) -> list:
        """The args of the next event named in `events`, answering pings meanwhile."""
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    raise TimeoutError
                message = str(self.ws.recv(remaining))
            except TimeoutError as e:
                raise ApiError(f"Timed out waiting for Notability ({sorted(events)}).") from e
            if message == "2":  # engine.io ping
                self.ws.send("3")
            elif message.startswith(f"44{NAMESPACE},"):
                raise AuthError("Notability rejected the token. Run `notability-mcp login` again.")
            elif parsed := parse_event(message):
                event, args = parsed
                if event == "error":
                    raise ApiError(f"Notability library error: {args}")
                if event in events:
                    return args

    def mutate(self, mutations: list[dict]) -> list[str]:
        """Send library mutations and wait until the server has acknowledged every one; raises
        ApiError if it rejected any. Returns the acknowledged idempotency keys."""
        keys = {m["idempotencyKey"] for m in mutations}
        self.ws.send(f"42{NAMESPACE}," + json.dumps(["change", {"mutations": mutations}]))
        ok: set[str] = set()
        failed: list[dict] = []
        while not keys <= ok | {f.get("idempotencyKey") for f in failed}:
            args = self._wait({"change-ack"})
            ack = args[0] if args and isinstance(args[0], dict) else {}
            ok |= keys & set(ack.get("successfulMutations") or [])
            failed += [
                f
                for f in ack.get("failedMutations") or []
                if isinstance(f, dict) and f.get("idempotencyKey") in keys
            ]
        if failed:
            raise ApiError(f"Notability rejected the change: {json.dumps(failed)[:500]}")
        return sorted(ok)


def _auth(token: str) -> dict[str, str]:
    return {
        "Cookie": f"nb-auth-token={token}",
        "nb-auth-token": token,
        "User-Agent": USER_AGENT,
        **CLIENT_HEADERS,
    }


def fetch_bundle(token: str, note_id: str, device_id: str) -> bytes:
    """A note's full op log (FlatBuffers NoteBundle); empty for notes that have no ops yet."""
    uuid.UUID(note_id)  # ids come from the server; never put anything else in the URL
    request = urllib.request.Request(
        f"{BASE}/collab-api/note/{note_id}/bundle?deviceId={uuid.UUID(device_id)}",
        data=b"",
        method="POST",
        headers={**_auth(token), "Content-Type": "application/octet-stream"},
    )
    body = _send(request)
    return b"" if body.startswith(b"No ops found") else body


def append_ops(token: str, note_id: str, site: int, body: bytes) -> bytes:
    """Append ops (a FlatBuffers AppendOpsEvent) to a note's op log as `site`, the editor site
    the server gave this device for the note; returns the NoteMutationResponse (one ack per
    op). Ops carry their own ids, so a retried request is acknowledged as a duplicate."""
    uuid.UUID(note_id)
    if not 0 <= site <= 0xFFFF:
        raise ValueError(f"site out of range: {site}")
    request = urllib.request.Request(
        f"{BASE}/collab-api/note/{note_id}/append?siteId={site}",
        data=body,
        method="PUT",
        headers={**_auth(token), "Content-Type": "application/octet-stream"},
    )
    return _send(request)


def fetch_asset(token: str, note_id: str, sha512: str) -> bytes:
    """A file a note uses (PDF, image, audio), by SHA-512, via a short-lived signed URL."""
    uuid.UUID(note_id)
    if not re.fullmatch(r"[0-9a-f]{128}", sha512):
        raise ValueError(f"Not a SHA-512 hex digest: {sha512[:20]!r}")
    signed = _send(
        urllib.request.Request(f"{BASE}/media/{sha512}?noteId={note_id}", headers=_auth(token))
    )
    url = json.loads(signed) if signed.startswith(b'"') else signed.decode().strip()
    if not url.startswith("https://"):
        raise ApiError("Notability returned an unexpected download link for a PDF.")
    try:  # the signed URL is the credential; the token must not go to the storage host
        return _send(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}))
    except AuthError as e:  # a refused link is this file's problem, not a bad token
        raise ApiError("Storage refused the download link for a PDF.") from e


def _send(request: urllib.request.Request) -> bytes:
    for attempt in range(RETRIES + 1):
        time.sleep(MIN_INTERVAL)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthError("Notability rejected the token. Run `notability-mcp login`.") from e
            if (e.code != 429 and e.code < 500) or attempt == RETRIES:
                raise ApiError(f"Notability returned HTTP {e.code} for {request.full_url}") from e
            time.sleep(float(e.headers.get("Retry-After") or 2**attempt))
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == RETRIES:
                raise ApiError(f"Could not reach Notability: {e}") from e
            time.sleep(2**attempt)
    raise AssertionError("unreachable")
