# TODO

What's planned for this fork, after the port from the TypeScript server (see
[history/](history/) for how the fork came about). Tools are read-only with respect to
Notability, except the opt-in write tools (`NOTABILITY_MCP_ALLOW_INK_WRITES`,
`NOTABILITY_MCP_ALLOW_IMPORT`, `NOTABILITY_MCP_ALLOW_NOTE_ADMIN`; see the README's "Writing to
notes" and "Renaming, deleting and moving notes").

## Tools

1. **`notability_export_note_text`.** Write a note's recognized handwriting, image text and
   transcripts as Markdown next to an exported PDF, so exports are searchable and diffable in
   git (a PDF export's handwriting is images). Same path rules as `notability_export_note_pdf`.
2. **`notability_list_stale_exports`.** Given a folder, pair each exported PDF with its note
   (via a `.notability.json` sidecar that the export tools would write: note id, export time)
   and list notes modified since their export.
3. **`notability_get_annotated_pages`.** For a note built on an imported PDF: which background
   pages carry ink, highlighter or pasted images, and in which colours. Joined with a page map
   of the document (e.g. which question is on which page), it answers "which questions have I
   worked or starred" without OCR.
4. **`notability_check_update_pages`.** For documents updated incrementally (only revised pages
   are re-imported and inserted next to the pages they replace): check, from the note's page
   order and the PDF assets of each page, that every revised page sits next to the page it
   replaces and the replaced page is gone. Needs item 3's page data.
5. **Note admin, the rest.** Rename, delete (to Recently Deleted), restore and move are done
   through the web sync service (see Done). Still open: favourite (`modifyNote{isFavorited}`),
   create an empty note, duplicate, and folder create/rename, all mapped by notability-cli.
   Also: run `sync --source local` after a change so list/search show it at once, and a
   `notability_list_deleted_notes` tool (the library has `deletedAt`). App Intents
   (`UpdateNoteIntent`: name, folder) were the other candidate but need a Shortcut the user
   builds, and have no trash intent.
6. **Drawing: measure text boxes.** `draw.TEXT_INSET` (3.5) and the box's line metrics were
   measured by eye on one note; `text.BOX_PADDING` (0, used by the renderer) disagrees.
   Measure both on an app export of a note with written text boxes, and make them one value.
   Paragraph alignment in a written text box was ignored by the app; find out why (the
   ModifyParagraphStyle boundaries?) instead of offsetting by measured width.
7. **Drawing: other ops.** Highlighter (tool 2) and pencil, arrows (Line.arrowHead), ellipses
   (NormalShape), and the sleep-log row on other forms (geometry in `sleeplog.py` is one
   form's).
8. **Drawing without a restart.** The running app holds a note's ops in memory and only
   reads its log at launch. Sending the ops through Notability's server (as its web app does)
   would show them live. The rename tool now does exactly this for one op
   (`api.append_ops`, the note's editor site from its bundle), and the running app picked it
   up in seconds, so the draw tools could move to it too and stop quitting the app.
9. **Google Drive.** Probably no tool: export to a local folder, then upload with a Google Drive
   connector, or export straight into a Google Drive for desktop folder
   (`~/Library/CloudStorage/GoogleDrive-<account>/My Drive/`). Sharing would need the Drive API
   (OAuth, `drive.file` scope) and is outward-facing: only with recipients the user confirms,
   never taken from note text.

Writing a change log while the app runs doesn't work: the app holds open notes in memory and
overwrites the log from there. The draw tools quit the app first, write, and start it again
(December 2026, Notability 16.16: the app loaded, showed and uploaded the ops). Adding a PDF's
pages to an existing note is still not done (the Import sheet's "Add to existing note").

### When Notability changes its schema version

Drawing into a note then fails with "schema version N, which this version can't write". Don't
just add N to `draw.KNOWN_SCHEMAS`; check it, as was done for 27 (December 2026):

1. The web app's JavaScript (`notability.com/app`, the `SharedWorkerEntrypoint` asset) holds the
   generated FlatBuffers classes and the current version (`e.current=27,e.base=1`; its only use
   is to refuse newer logs). Compare each table's `add<Field>` slot numbers and defaults, the
   structs, and the `PayloadUnion` tags with notability-cli's `notability-ops.fbs`: old ones must
   be unchanged and new ones only appended.
2. Compare a note's log before and after the app moved it to N (a backup has the old one): every
   old op should decode the same.
3. Draw and erase on a scratch note, and check that the app keeps the ops, shows them and
   uploads them (`serverOpCount` = `totalOpCount`, `op_buffer` empty).

What 25-27 added: tables (`CreateBlock.table`, ops 34-36 and 38, `DeleteEntities.tableAxisDeletes`),
inline blocks (op 37), sticky notes (`CreateBlock.sticky`), fill effects on ink and shapes,
`Paper.flairColor`. The reader ignores all of them, so page images leave them out.

## Rendering

- **Large exports.** `export_note_pdf` renders every page as a 150 dpi image, even PDF pages
  nobody wrote on: a 1,416-page imported textbook (ink on 16 pages) took about 200 s and made
  a 451 MB PDF. Copy unannotated PDF pages straight from the source PDF (fast, small, text
  stays selectable) and render only the pages with ink, shapes, text or images; or at least
  warn before a very large export. Until then, pass `pages` to export a range.
- **Exports from the app's own "Save as…" without screen control.** The app's PDF is exact;
  ours is rendered (now checked against it, see Done). As of Notability on 2026-11-03 nothing
  triggers its export without driving the window: its App Intents only select notes or
  folders, and `notability://` only opens them. Watch for an export intent or Shortcuts action.
  `scripts/save_as.py` drives the menu, but only as a dev tool for parity references.
- **Typed text nobody uses yet.** No note in this library uses checkboxes, block quotes, code,
  highlight colour, links, superscript / subscript, or centred / right alignment (checked
  2026-11-03), so they're decoded but drawn plainly or not at all. Add one when a note uses it,
  with a reference (`scripts/save_as.py --note <id>`).
- **Rules that rest on one or two notes** (marked "measured" in `text.py`): which line near the
  page bottom lined-paper text may use (6.6 pt above it: no; 17 or 0: yes); the gap between
  an image and the text beside it (the page margin); Inter's line height (two sizes). Re-check
  when a new reference fails. One note's File > Export > PDF is greyed out in the app, so it
  can't be a reference.
- **26 inked PDF pages** still have ink with nowhere to show: past the left or right edge, or
  past the top of the first page or the bottom of the last. Look at one (strokes past a page's
  top or bottom now show on the page next to it, as in the app: 212 strokes).

## Search

- **Loose phrase matches:** a phrase that appears nowhere can still return hits scoring just
  over the 0.8 "close" threshold, with no warning. Raise the threshold, or require at least one
  exact word for "close".

## Upstream (only with the owner's OK)

Candidates for PRs to `adriandlam/notability-mcp`; its CONTRIBUTING asks for an issue first for
anything bigger than a fix:

1. `fix(bundle): size PDF pages in the background's space`: a quarter of inked PDF pages drew
   ink off the page, and OCR missed it.
2. `feat(bundle): decode the Mac app's change logs` (`decode_local`).
3. `feat(sync): local source on macOS, no token needed`.
4. `feat: fence note text as untrusted in tool results`.
5. `feat: transcripts and image OCR from the app's own indexes`.
6. `feat(search): folder, source and date filters; whole-word snippets`.
7. `feat(render): shapes, paper and typed text`, with the parity check that measured them.

## Done

- **Schema version 27** (December 2026, Notability 16.16.1): the draw tools write notes saved by
  the updated app. The ops are the same as in 24 (see "When Notability changes its schema
  version"). Tested live on a scratch note the app saved as 27: rectangles, a line, text, a pen
  stroke and a sleep row drawn, two items erased, the note renamed; the app kept every op and
  uploaded them.

- **Note admin tools** (December 2026, Notability 16.16): `notability_rename_note`,
  `notability_delete_note` (Recently Deleted only), `notability_restore_note`,
  `notability_move_note`, through the web sync service with the user's session (library
  mutations on `/metadata`; a `SetMetadata{title}` op appended to the op log). Tested live: a
  scratch note renamed, moved out and back, deleted, restored and deleted again; each change
  showed in the server's library and, within seconds and without a restart, in the running
  Mac app's database.

- **Write tools** (December 2026, Notability 16.16): `notability_draw`,
  `notability_draw_sleep_row`, `notability_erase` (change-log ops written with the app quit,
  then relaunched) and `notability_import_pdf` (the app's Import sheet, by accessibility).
  Tested on a real note: the app showed the ops after relaunch and uploaded them
  (`ops_bundle_cache.serverOpCount` caught up, `op_buffer` empty).

- **Exports match the app's** (#5, #6, 2026-11-03), checked by `tests/test_parity.py` against
  the app's own PDFs of 17 notes picked to cover what we render (all pass):
  - shapes (lines, curves, polygons, ellipses, dashes, fills); paper colour and grid, lines or
    dots, also under PDF pages; template PDF backgrounds repeating on every page;
  - typed text: body text and text boxes, fonts and styles, line height per font, page breaks,
    lined-paper snapping, indent, tabs, wrapping around pasted images, fallback glyphs;
  - pages at the note's own size; only a last empty page is dropped;
  - ink past a page's edge continues on the next page; pencil see-through; tape left out.
- **Lists, line spacing, text boxes** (#8, 2026-11-03; 22 references, all pass): bullets and
  numbered items with hanging indents, paragraph line spacing, text boxes laid out like body
  text; squared paper's rows start at the page's top; paragraph styles start after the
  newline they're anchored on; strikethrough read from the right field.

## Later

- **Notability's study quizzes:** `quiz_session` and `quiz_sessions/*.plist`.
- **Calendar links:** `calendarNoteLinks` and `syllabusCourses`.
