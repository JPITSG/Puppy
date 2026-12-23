# The prompt box

One class holds every place to type at an agent. Spell checking inside it is
described in [spell check](spellcheck.md).

## The shared class

Every place to type at an agent is the shared `Composer` class in `app.js`
(`composerBoxHtml` builds its markup, `.composer-box` keys its CSS): the chat
composer and the New task dialog's task box are HOSTS that say what sending,
Escape and a height change mean, never a second textarea with its own copy of
the "@" mention list, attachment handling (paste, drop, +, previews, marker
lines), sent-message recall, spelling or the key contract. Change the class (and
`tests/composer_ui_test.js`), not one host, so every box picks it up.

### Uploads

An upload goes over `postUpload`, an XMLHttpRequest because fetch cannot report
what it has sent: `showUploadProgress` writes the whole percent over the chip's
own `.attach-percent` - never a `renderAttachments`, which persists the draft -
and keeps it on the attachment for a strip rebuilt meanwhile; 99 is the most it
says, the node's answer is the rest. `.attach-state` is a layer sized to the
chip so its container query can drop the word on a picture too narrow for both;
nothing moves while it counts.

The [drawing tools](image-viewer.md#marking-a-waiting-picture) work during
upload. If the viewer closes with marks before the original reaches the node,
the same chip shows the original's progress and then the marked copy's.
`sendBlocker()` covers both uploads without a gap.

Loopback sockets hold ~6 MB, so a test that wants a real climb reads slowly (the
console browser suite's `--upload-progress-only` lane, `UPLOAD_SHOT=<dir>`).

### The folder list

A word opening with `./` or `../` (`composerFolderContext`) opens the folder
list in the "@" list's place: `showFolders` lists the subfolders of that path
relative to `folderRoot()` - the host's optional `directory()` (the schedule
editor's folder), else the session's cwd, a linked workspace's root on its
`ws_backend` - through the existing `/api/fs` (`folderListing`, one shared
short-lived cache, `hidden=1`, an answer the route had to filter read as "not a
folder"); `..` steps up the way a person writes it (`folderParentPath`), hidden
folders wait for a typed dot, and the list opens with nothing lit so Enter still
sends until the arrows light a row (`folderKeydown`; Tab completes a typed
name).

### Tools and task attachments

The box owns its own tools button and opens it through the shared
`openChoiceMenu`. A host contributes rows through `tools()` and `runTool()`.
The chat adds the engine's session tools and Fast mode. `pendingTools()`
supplies a disabled [context window](engines.md#context-windows) row while
`readTools()` checks the current options on each opening. Other rows stay
usable. Only the fresh result reaches `runTool()`, and only in the same
open menu.

The session view remembers one result in memory for the same backend,
session, engine version and model. The row shows the saved or queued
override, the last verified default, or **Checking…** on first use.
An unavailable result suppresses the row until a later check succeeds.
Replies from superseded checks cannot update the cache. The dialog's
**Engine default** option shows the fresh default even when a different
size is selected. Reset still sends zero.

Every box adds the spelling switches. A task prompt carries attachment
marker lines like any message. `uploads.adopt_attachments` copies the files staged under Main
into the new task's own storage behind the additive `session-task-attachments`
capability.

### AVIF pictures

An AVIF (`ATTACHMENT_CONVERT_TYPES`, or an untyped `.avif` name through
`attachmentConverts`) is a picture no engine reads - every model API takes PNG,
JPEG, GIF and WebP alone, and Claude Code's Read refuses it as binary - so
`Composer.convertForEngines` draws it in the browser (`imageForEngines`) while
its chip shows it uploading and sends the node a PNG at its own size under its
own name (`convertedImageName`), a JPEG on white where the PNG would pass the
upload limit; from then on its chip, viewer, marks and marker are an image's.

One the browser cannot draw or that fits neither way goes as the file it is with
one `warn` toast; one let go mid-draw sends nothing. The conversion is the
console's alone: no image library, host tool or route change on the node. See
the AVIF section of `tests/composer_ui_test.js` and the console browser suite's
`--avif-only` lane (a 358-byte fixture kept as bytes, picked through the box's
own file input).

### The size grip

A host's `sizeRoom()` (the chat's: the transcript's height plus the textarea's,
less `CHAT_KEEP_HEIGHT` 120) gives its box the size grip (`wireSizeGrip`): a
`.composer-grip` strip as the box's first child, its 1px line on the top border
pixel and off the rounded corners, lit by the hover and `active` rules it SHARES
with `.side-resize` (one rule each, never a copy: each grip draws its own lit
line at `opacity:0` and those rules only show it); the composer's line fades in
from both ends over two corner radii (a gradient, its glow a `drop-shadow` of it
so the glow fades too), a pointer drag that sets `setSize` between one line
(`sizeFloor`) and that room - `sized` and `--composer-h` make both of the
textarea's bounds the drawn height, capped at 70vh, desktop only like the
sidebar's grip - and a double click for the box's own size.

The size belongs to the message being written: `take()`, which every send
reaches (Enter and Queue directly, Steer and Ask through `clearSentMessage`, the
shared draft's acknowledgement), hands back the condensed box; nothing is
stored. See the size section of `tests/composer_ui_test.js` and the console
browser suite's `--composer-resize-only` lane.

### Steer and Ask

Steer sends the same `Composer.message()` and completed attachment markers as an
ordinary message, including files without prose; `sendBlocker()` keeps it
unavailable while an upload is unfinished. `clearSentMessage()` clears only the
exact draft handed over, with no pending upload or IME composition; changes made
during the handoff survive. Ask keeps its text-only contract through
`clearSentText()`. File bytes stay in the session's existing upload storage and
the steering user event owns them for retention and recall.

## New loop

`@Loop` in a session chat offers New loop through `Composer.host.loop`.
`modalNewLoop` uses the same Composer and a 1–100 iteration field (default 3),
and `POST /api/sessions/{sid}/loop`, on both runtimes behind `session-loops`,
accepts the batch through `SessionHub.send_loop`. Iterations are ordinary prompt
strings: one starts in an idle empty session, the rest queue; existing work
stays ahead. Never add a second scheduler or a new queue-record shape.

The dialog owns its uploads until submitted; an uncertain answer keeps them and
disables blind retry. Only a successful send consumes the original @ shortcut,
and only if that draft has not changed. Opening the dialog dismisses that
token's mention list until the caret leaves it, so restoring focus on close
cannot reopen the floater. Back cleans up an unsent form, Forward opens a fresh
one, and a submitted form never reopens or sends again.

`session-loop-config` adds the optional `configurations` list, one exact
`{engine, model, effort}` row per iteration. The default-on shared checkbox uses
one picker; unchecking shows numbered rows, preserving edits across toggles and
count changes within the dialog. Pickers use the shared model/effort catalog
helpers, including aliases and pending/custom models. Refresh catalogs before
the synchronous batch acceptance; validate every iteration and target upgrade
guard before touching the queue.

Settings compile into ordinary config/engine rows before prompts, with the
existing handoff, permission defaults and Fast reset contract; final settings
stay selected. Never create a new durable loop format. See
`tests/session_loop_test.py`, the composer/history UI suites and the console
browser suite's `--loop-only` lane.
