# The image viewer

How pictures in a conversation and in a prompt box open, take marks and are
kept.

## The viewer

Sent and staged images open in one viewer. `attachmentChipNode` makes every
image chip's thumbnail its own `button.attach-view` (beside, never around, a
prompt box's remove control) and `openImageViewerFrom` opens `ImageViewer` (its
own section after the attachment helpers in `app.js`) on the images of that
`.attach-strip`: one message's attachments, or one prompt box's. It is one
`modal()` layer whose box is the window (`image-viewer`, `iv-backdrop`, its own
`.iv-scrim`): the picture is one `translate3d`+`scale` transform from the
stage's top-left (`s`, `x`, `y`), fitted by `imageViewerFit` inside the frame
the chrome leaves - symmetric, so fitted and zoomed share one centre - and never
past its own pixels; `imageViewerRange` keeps it centred while it fits and
gap-free when it does not, zooms keep the point under the pointer
(`imageViewerAround`) up to `IMAGE_VIEWER_MAX_SCALE` (8), with square pixels
from `IMAGE_VIEWER_CRISP` (4).

### The picture's box

A browser draws a moving picture at the size of its box on the page, whatever
scale it is shown at, and draws it again when its clip changes. So `lay` gives
the picture, its marks and its original a box of the fitted size in whole
pixels, and `transform` scales that box to exactly `s` of the picture's own
pixels. A box of the photo's own size would be hundreds of tiles drawn several
times during one flight, which a phone shows as flashes. The first zoom past the
fit takes a box of the picture's own pixels instead (`unfold`, in place, before
the zoom moves), so nothing is rounded away under a mark or at an edge; the next
picture, a refit and the flight home take the fitted one again.

### Input

Input: the wheel (ctrl steps finer, sideways strokes pan), drags with a
reluctant edge and a release glide, pinches, double click or tap, + - 0 1, the
arrow keys (paging at the fit, panning when zoomed), PageUp/PageDown, the bar's
buttons and its download link (`download` = the item's name).

### Copying a picture

Its Copy button (`iv-copy`, before the download) and Ctrl/Cmd+C (never over a
text selection) write the shown picture as `image/png` at its natural size
(`imagePngBlob`: the decoded `<img>` drawn once to a canvas) through
`navigator.clipboard.write`, started inside the press with the blob as a promise
and retried with the finished blob where a browser refuses the promise; it
exists only where `imageClipboardAvailable()` says a page may write images (a
secure context: HTTPS or localhost) and is removed otherwise - never a fallback
that pastes as anything but the picture.

Success is the shared copy buttons' moment of check and "Copied"; a refusal
resets the button and is one `bad` toast.

### Touch, opening and closing

At the fit a finger swipes between pictures or pulls the viewer away; one tap on
the picture hides the chrome (`iv-bare`), one beside it closes, and a mouse
press beside it closes at once. Opening flies from the thumbnail
(`imageViewerCover`: the chip's cover crop as a `clip-path` inset, one corner
radius for the whole flight; `crop` leaves the inset out where the thumbnail
hides less than `IMAGE_VIEWER_CROP` of an edge). The page already holds the
picture behind a thumbnail, so `show` takes a `complete` picture at once, never
through `decode()` or the loading state, and `open` lets the page dim
(`iv-enter`) only after `show` has set the picture out: both begin in one frame,
and the thumbnail never goes dark before its picture is there. Keep that order.
Closing is synchronous - Back must release the
layer in the same moment - so `dismiss` hands the viewer's own decoded `<img>`
to an `.iv-ghost` that flies home or fades, then removes itself.

Reduced motion skips every flight, slide and glide. The reopen factory opens a
fresh viewer on the picture last shown; nothing about it reaches history state.
Touch screens hide the arrows (`hover:none` and `pointer:coarse`), giving their
width to the picture.

### Marking a waiting picture

A picture in a prompt box takes marks as soon as the viewer loads its local
preview, even while the original or a marked copy is uploading.
`Composer.renderAttachments` gives a `markable` chip's thumbnail a `_marking`
hook (`{composer, attachment, marks, source, name}`), so the viewer's bar leads
with box, arrow, line and undo (`markToolIcon`, `toolButtons`, in
`.iv-toolset`); with a tool on a press on the picture draws (`imageMarkBox`: the
rectangle between press and release with corners of `imageMarkSizes`' radius,
Shift square, a click a square of the picture's size, drawn through
`imageBoxShape` as an SVG `rect` and the canvas's `arcTo` corners alike;
`imageMarkArrow` pointing at the press with its tail toward the release at one
length; `imageMarkLine` from the press to the release, Shift holding it to the
nearest eighth of a turn at the drag's length, a click `null` so it draws
nothing), a second finger is a pinch, Ctrl/Cmd+Z undoes.

Every mark carries its own `color` (the standard set, `IMAGE_MARK_COLORS` - red,
orange, yellow, green, blue, purple, black, white as fixed hex, since they are
burned into the picture; a mark without one is red), set by `draftMark` from the
viewer's `markColor`; the bar's `iv-color` button (`markColorIcon`, labelled
`Mark color: <name>`, between line and undo) opens the shared `openChoiceMenu`,
whose option rows take an optional `swatch` colour (`.choice-swatch`, ringed in
`--line2`), and the pick is remembered per browser as the exact name
`puppy.markColor` (anything else reads as red).

On a waiting picture (`iv-markable`) at 440px and below the zoom −/+ buttons are
hidden so the tools fit; at 380px and below the bar's icon buttons are 30px wide
(`image_mark_checks` holds the bar inside a 360px screen, opens the menu over
the viewer, closes it alone with Escape, picks Blue by real clicks and reads the
copy's pixels). Marks live in the picture's own pixels, sized by
`imageMarkSizes` rather than the zoom, drawn on the `.iv-marks` SVG that follows
the picture's transform (`followPicture`) and through `imageArrowShape` on both
it and the canvas, so the copy matches the screen.

`teardown` hands changed marks to `Composer.applyMarks`, which puts a marked
copy in the picture's place at once. Sending stays blocked throughout. The
browser draws the PNG (`imageWithMarks`, named by `markedImageName`) while the
original uploads, waiting for AVIF conversion if needed. The copy's POST waits
for the original's upload id. Only the marked copy enters the draft.

Reopening uses the unmarked `original` and the editable marks. A new edit
supersedes an unfinished copy and keeps the last stored copy (`previous`)
until its replacement lands. Undoing all marks restores the original, even
mid-upload. A failed drawing or copy upload restores the last version. If the
original upload fails, both go. Removal and destruction release the kept
picture too (`releaseUnder` discards every copy before its picture because
the node keeps a picture while a copy of it is stored). Sending leaves it on
the node (`discard: false`).

### The picture under a marked copy

The original of a marked picture (to view and revert to while editing, and to
see in the chat history) is the node's to keep, behind the additive
`upload-originals` capability: a marked copy's upload names the upload it was
drawn on in `X-Puppy-Original` (same session only), `uploads._remember_original`
writes the note `o<copy id>` beside it - a 0600 file holding exactly one upload
id, written through a partial and refused, never repaired, when it is anything
else; marks on a copy that was marked already note the picture under both - and
`GET sessions/{sid}/upload/{id}/original` answers `{original: {upload_id, path,
name, size, content_type}|null}` for the ordinary preview route to serve.

An upload is never refused for the picture under it. While a copy is stored its
original is neither discarded (`_is_original`) nor swept; `_touch_original`
keeps one from the sweep its own marking starts; the note goes with the copy and
the session; `adopt_attachments` takes originals along best-effort.
`sweep_orphans` reads a session's prompts ONCE (`_mentioned_uploads`, the queue
record included, so a prompt queued or held for a day keeps its files); never go
back to one query per upload.

In the console every chip's thumbnail carries `_stored` (`{bid, path}` of the
picture the viewer opens) and `storedOriginal` asks once per upload and page (a
failure is asked again). The viewer's head has `button.iv-switch` "Original"
beside the close button (`margin-left:0` on that one, so no name's width moves
it): always there for a waiting picture, for a sent one only once the node named
an original, `disabled` unless `altered()`.

`showOriginal` (the switch, or O) hides `.iv-marks` where the marks are this
page's own and otherwise draws `.iv-original` - a second `.iv-img` on the same
box and transform (`followPicture`, `iv-swapped` once `loadOriginal` has it) -
so nothing moves; name, download and copy follow (`shownMarks`/`shownPicture`;
`saveMarked` saves a waiting picture with the marks in view). While it is shown
`.iv-revert` takes the tools' one grid cell (`.iv-tools`), `revert()` clears the
marks and sets `onOriginal` where the node's picture is the base from then on,
`item.reverted` is what undo brings back, and `commitMarks` hands `applyMarks`
the original the marks are now on.

### Pictures from tools

A tool's pictures open in the same viewer: every driver hands them over as the
`tool_result`'s transient `images` through the one reader
`drivers.base.tool_images` (Claude Code's `{type: image, source: {type: base64,
media_type, data}}` - probe-pinned on claude 2.1.287 - the MCP/ACP `{type:
image, data, mimeType}` and ACP's `content` wrapper, bounded by
`TOOL_IMAGE_LIMIT`/`TOOL_IMAGE_MAX_BYTES`, the text keeping its `[image]` line;
codex's MCP result then reads as that text instead of its JSON), and the runner,
off the loop, stores them with `uploads.store_tool_images` before the event is
written, so the persisted and broadcast event names them as `images: [{id, type,
size}]` and never carries bytes.

Their ids are `TOOL_IMAGE_ID` (a `t` and an upload id), a private one-file
directory in the session's upload storage typed by its own bytes: the preview
route serves them, the discard route and the orphan sweep never take them, the
session's deletion and its backups do. In `app.js` `fillToolResultInto` gets the
view's tab as its source and `toolImageItems`/`toolImagesInto` (the tool images
section after it) give the card's head a lazy `t-thumb` before its state - 24px
in the 18px line without growing it, a `+N` past one, its press stopping before
the card's fold - and the result the sent image's lazy chips after its text, the
`[image]` lines dropped; both open `openImageViewer` on the card's pictures,
named for the file the call read or `image[-N].<ext>`.

Native `imageView`/`image_view`/`view_image` calls without image bytes use
GET/HEAD `sessions/{sid}/tool-image/{result_seq}`, behind
`session-tool-image-files`: uploads resolves the successful result's matching
call, never a client-supplied path, and reads a bounded regular non-symlink
raster through `places` (503 from a drive that does not answer, which the
console takes for no proof that it is gone). This also serves old history while
its original path exists, without copying it or changing event storage.

### Missing pictures

Both preview routes use `private, no-store`; the `?preview=1` upload URL
bypasses the former immutable browser cache. `bindImagePreview` owns failed
thumbnail cleanup; `checkImagePreviews` checks visible cards and attachments
every 30 seconds (including a blob's stored upload), coalescing by URL with four
workers, and the viewer rechecks on opening. Missing pictures lose all entry
points together; a multi-image head promotes the next picture and updates its
count, an open viewer disables the picture and download, and Forward filters
missing items.

Failed transport/availability probes alone never prove deletion. See
`tests/image_viewer_ui_test.js`, `tests/tool_images_test.py` and the console
browser suite's `--image-viewer-only` lane, whose `image_mark_checks` also hold
the bar's ends to one even ring: `--iv-bar-pad` around every control, and the
controls' corners the bar's radius less its border and padding.

## Attachment previews

Attachment previews are served by the node that stored the file: `GET
/api/sessions/{sid}/upload/{upload_id}` behind the additive `upload-preview`
capability, registered in `register_execution_api` so both runtimes serve it.
Keep it narrow - PNG/JPEG/WebP/GIF only (never SVG), explicit content type with
`nosniff`, no caller-supplied filename, and the same
ownership/symlink/single-file validation the discard route uses. The WebUI
prefers a live blob URL and falls back to this, then to a named card.

The same route serves a tool's pictures under their `t`-prefixed ids (see
"Pictures from tools" above); the discard route's pattern never matches them.
