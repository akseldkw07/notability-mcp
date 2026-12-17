"""Import a PDF into Notability as a new note, through the app's own importer.

`open -a Notability <file>` brings up the app's Import sheet (Notability 16.16): import options
(add to the open note / create a new note / add to an existing note), "Add space", the note's
title (from the file name) and its folder (the one open in the sidebar). This drives the sheet
through the accessibility API (System Events): title, folder, "Create new note", Import. The app
does the import; nothing is written into its container here. The new note is then found in the
app's database by the PDF's SHA-512 (the app stores attachments by content hash).

Needs Accessibility permission for the process running it (macOS asks once).
"""

import hashlib
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from notability_mcp import local

MAX_BYTES = 500 * 1024 * 1024

# argv: title ("" keeps the file name), folder ("" keeps the sheet's), timeout seconds
_SHEET = r"""
on findByDesc(els, r, prefix)
  tell application "System Events"
    repeat with i from 1 to count of els
      set e to item i of els
      try
        if (role of e) is r and (description of e) starts with prefix then return e
      end try
    end repeat
  end tell
  return missing value
end findByDesc

on findRole(els, r)
  tell application "System Events"
    repeat with i from 1 to count of els
      set e to item i of els
      try
        if (role of e) is r then return e
      end try
    end repeat
  end tell
  return missing value
end findRole

on findExact(els, r, d)
  tell application "System Events"
    repeat with i from 1 to count of els
      set e to item i of els
      try
        if (role of e) is r and (description of e) is d then return e
      end try
    end repeat
  end tell
  return missing value
end findExact

on run argv
  set newTitle to item 1 of argv
  set folderName to item 2 of argv
  set deadline to (current date) + (item 3 of argv as integer)
  tell application "System Events" to tell process "Notability"
    set s to missing value
    repeat until s is not missing value
      repeat with i from 1 to count of windows
        if (count of sheets of window i) > 0 then
          set s to sheet 1 of window i
          exit repeat
        end if
      end repeat
      if s is missing value then
        if (current date) > deadline then error "Notability's Import sheet didn't appear"
        delay 0.25
      end if
    end repeat
    repeat
      set els to entire contents of s
      if my findExact(els, "AXButton", "Import") is not missing value then exit repeat
      if (current date) > deadline then error "the sheet isn't Notability's Import sheet"
      delay 0.25
    end repeat
    delay 0.3
    set createBtn to my findByDesc(els, "AXButton", "Create new note")
    if createBtn is missing value then error "no 'Create new note' option"
    click createBtn
    delay 0.5
    if newTitle is not "" then
      set tf to missing value
      repeat until tf is not missing value
        set els to entire contents of s
        set tf to my findRole(els, "AXTextField")
        if tf is missing value then
          if (current date) > deadline then error "no title field"
          delay 0.25
        end if
      end repeat
      set focused of tf to true
      set value of tf to newTitle
    end if
    if folderName is not "" then
      click my findByDesc(els, "AXButton", "subject-icon")
      delay 1.0
      set pels to entire contents of s
      set f to my findExact(pels, "AXStaticText", folderName)
      if f is missing value then
        click my findExact(pels, "AXButton", "Back")
        delay 0.5
        click my findExact(entire contents of s, "AXButton", "Cancel")
        error "no folder named " & folderName & " in the folder picker's visible list"
      end if
      click f
      delay 0.5
      click my findExact(pels, "AXButton", "Done")
      delay 0.8
      set els to entire contents of s
    end if
    click my findExact(els, "AXButton", "Import")
  end tell
  return "ok"
end run
"""


_CANCEL = """
tell application "System Events" to tell process "Notability"
  repeat with i from 1 to count of windows
    if (count of sheets of window i) > 0 then
      set els to entire contents of sheet 1 of window i
      repeat with j from 1 to count of els
        set e to item j of els
        try
          if (role of e) is "AXButton" and (description of e) is "Cancel" then
            click e
            return "cancelled"
          end if
        end try
      end repeat
    end if
  end repeat
end tell
"""


class ImportError_(RuntimeError):
    pass


@dataclass
class Imported:
    note_id: str
    title: str | None
    folder: str | None
    sha512: str


def _sha512(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def holders(sha512: str) -> dict[str, tuple[str | None, str | None]]:
    """Notes (not trashed) holding the asset: id -> (title, folder title)."""
    with local.snapshot() as con:
        rows = con.execute(
            "SELECT n.id, n.title, o.title FROM asset_note_associations a"
            " JOIN note_metadata n ON n.id = a.noteId AND n.deleted IS NULL"
            " LEFT JOIN organizer_note_membership m ON m.noteId = n.id"
            " LEFT JOIN organizers o ON o.id = m.organizerId"
            " WHERE lower(a.assetHash) = ?",
            (sha512,),
        ).fetchall()
    return {
        str(uuid.UUID(bytes=blob)): (title, folder)
        for blob, title, folder in rows
        if isinstance(blob, bytes) and len(blob) == 16
    }


def _safe_name(title: str) -> str:
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f]', " ", title)
    return " ".join(name.split()).strip(". ")[:120] or "Untitled"


def import_pdf(
    path: Path, title: str | None = None, folder: str | None = None, timeout: float = 60.0
) -> Imported:
    path = path.expanduser().resolve()
    if not path.is_file():
        raise ImportError_(f"no such file: {path}")
    if path.stat().st_size > MAX_BYTES:
        raise ImportError_("PDF too large (over 500 MB)")
    with path.open("rb") as f:
        if not f.read(5).startswith(b"%PDF-"):
            raise ImportError_("not a PDF")
    sha = _sha512(path)
    before = set(holders(sha))
    # a copy named after the title: the sheet's title field starts from the file name
    stage = local.cache_dir() / "import" / uuid.uuid4().hex
    stage.mkdir(parents=True)
    staged = stage / f"{_safe_name(title or path.stem)}.pdf"
    shutil.copyfile(path, staged)
    try:
        subprocess.run(["/usr/bin/open", "-a", "Notability", str(staged)], check=True, timeout=30)
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", _SHEET, title or "", folder or "", str(int(timeout))],
            capture_output=True,
            text=True,
            timeout=timeout + 30,
        )
        if result.returncode != 0:
            subprocess.run(["/usr/bin/osascript", "-e", _CANCEL], capture_output=True, timeout=30)
            raise ImportError_(f"couldn't complete the Import sheet: {result.stderr.strip()}")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            new = {k: v for k, v in holders(sha).items() if k not in before}
            if new:
                note_id = next(iter(new))
                got_title, got_folder = new[note_id]
                for _ in range(10):  # its folder membership is recorded a moment later
                    got_title, got_folder = holders(sha).get(note_id, (None, None))
                    if got_folder:
                        break
                    time.sleep(0.5)
                return Imported(note_id, got_title, got_folder, sha)
            time.sleep(1.0)
        raise ImportError_("the app didn't record a new note holding this PDF in time")
    finally:
        time.sleep(1.0)  # the app may still be reading the file
        shutil.rmtree(stage, ignore_errors=True)
