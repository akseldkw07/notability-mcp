"""Quit and relaunch the Notability Mac app around a write to a note's change log.

While it runs, the app keeps each opened note's ops in memory (its sync daemon holds a live
connection per note) and only writes the change log; it reads the log when it starts. So a
write lands like this: quit the app (as Notability > Quit does, so it saves and keeps its
windows), write the log while it's closed, start it again. On launch it loads the new ops as
its own unsent ones, shows them and uploads them.
"""

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

BUNDLE_ID = "com.gingerlabs.Notability"
PROCESS = "Notability"


class AppError(RuntimeError):
    pass


def _run(args: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def running() -> bool:
    return _run(["/usr/bin/pgrep", "-x", PROCESS]).returncode == 0


def wait_quiet(path: Path, quiet: float = 2.0, timeout: float = 20.0) -> None:
    """Wait until `path` hasn't changed for `quiet` seconds (the app writes a note's log as
    strokes are made)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        age = time.time() - path.stat().st_mtime if path.exists() else quiet
        if age >= quiet:
            return
        time.sleep(min(quiet - age, 0.5) + 0.05)
    raise AppError(f"{path.name} kept changing for {timeout:.0f} s; is the note being edited?")


def quit_app(timeout: float = 30.0) -> bool:
    """Quit Notability the way its Quit menu item does; True if it was running. Needs the
    caller to be allowed to send Apple events to Notability (macOS asks once)."""
    if not running():
        return False
    result = _run(["/usr/bin/osascript", "-e", f'tell application id "{BUNDLE_ID}" to quit'])
    if result.returncode != 0:
        raise AppError(f"couldn't ask Notability to quit: {result.stderr.strip()}")
    deadline = time.monotonic() + timeout
    while running():
        if time.monotonic() > deadline:
            raise AppError("Notability didn't quit (an open dialog or unsaved recording?)")
        time.sleep(0.25)
    time.sleep(0.5)  # let its last file writes settle
    return True


def launch(note_id: str | None = None, timeout: float = 30.0) -> None:
    """Start Notability without taking focus, and open the note if given."""
    result = _run(["/usr/bin/open", "-g", "-b", BUNDLE_ID])
    if result.returncode != 0:
        raise AppError(f"couldn't start Notability: {result.stderr.strip()}")
    deadline = time.monotonic() + timeout
    while not running():
        if time.monotonic() > deadline:
            raise AppError("Notability didn't start")
        time.sleep(0.25)
    if note_id:
        time.sleep(2.0)  # the URL handler isn't ready the moment the process is
        _run(["/usr/bin/open", "-g", f"notability://note/{note_id.upper()}"])


def with_app_closed[T](
    note_log: Path, write: Callable[[], T], relaunch: bool = True, note_id: str | None = None
) -> tuple[T, bool]:
    """Run `write` with Notability quit (waiting for the note's log to settle first), then start
    the app again if it was running or `relaunch` asks. Returns (write's result, relaunched)."""
    was_running = running()
    if was_running:
        wait_quiet(note_log)
        quit_app()
    try:
        out = write()
    finally:
        if was_running or relaunch:
            launch(note_id)
    return out, was_running or relaunch
