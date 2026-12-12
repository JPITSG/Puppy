# Engine defaults

Each backend stores an independent set of starting permissions, model and effort
for Claude, Codex and OpenCode. Open **Engine defaults** from any of the desktop
composer's three dropdowns, or from the session menu (also available on phones).
The editor uses saved values initially; **Use this conversation’s choices** copies
the choices shown for the next prompt, including queued changes. Reset fills the
engine's original choices. Cancel discards edits; Save defaults persists them.

The same three dropdowns also set one default at a time. Each row has a star
at its left edge: the saved default's star is filled, and pressing another
row's star (or Shift+Enter on that row) saves it as the default. The dropdown
stays open, and the conversation keeps its own choice. The star belongs to the
engine the dropdowns are showing, which is a queued switch's target engine
while one is waiting. A model row is starred when it names the saved model
under any of its spellings. Custom… and a model the catalog has not described
yet take no star. A new default model that lacks the saved effort level resets
the effort to the engine's own, as the dialog does, and the effort dropdown
offers stars only on the levels the default model has. Each star sends the
complete row through the same `PUT` as the dialog. Phones use the system's
own pickers, so there they keep the dialog alone.

New sessions and tasks prefill from these values. Switching or reseeding an engine
captures the destination engine's defaults when the request is made, even if the switch
must wait in the queue. Existing sessions, tasks and queued switches keep their
own choices. A new task initially selects Main's engine and loads that backend's
saved model, effort and permissions; changing engines loads its saved defaults.
The prepared task's choices survive catalog/default refreshes. Engine-native
defaults remain a separate choice: an empty model or effort lets the engine decide.
Defaults do not alter the engines' config files or spawned jobs.

Claude's catalog rows carry driver-owned `aliases`, including their resolved
model IDs and the CLI's [documented `[1m]` request spellings](https://code.claude.com/docs/en/model-config#extended-context). Every model picker
uses those rows' names and effort levels while keeping the selected request
unchanged: a saved `fable[1m]` remains that request when the CLI lists `fable` as
Fable. Exact catalog values take precedence over aliases, and engine default
stays separate from an explicit model. The CLI's picker spells the current
model as it was requested and Fable from its persisted cache, so its spelling
of a model changes from one read to the next; a row's identity is its resolved
model, every spelling the CLI has shown for that model stays its alias across
discoveries, a running turn's picker adds spellings and new rows to the list
instead of replacing it, and the node asks the CLI (an `initialize` probe
started with `--model <spelling>`) what the saved default or a session's model
names when the list does not, keeping the answer only when it resolves to a
listed model. Unknown custom models still use the
custom input. `model_catalog_loaded` means at least one successful discovery;
a failed first attempt leaves the provisional list pending, and a later failure
retains the last successful catalog. These are wire fields, not persisted state.

`engine-defaults` is an additive capability on both runtimes. Authenticated
`GET /api/engines/{key}/defaults` returns an `engine` object with picker catalogs,
`session_defaults`, and `factory_defaults`. `PUT` replaces that engine's complete
`{permission_mode, model, effort}` row and returns the same response. It validates
against the backend's driver catalog and publishes through the engine state topic.
The ordinary engines payload carries both defaults objects; the console requires
`session_defaults` when preparing a new session, task or engine switch.

On session or task creation, omitted choice fields use saved defaults; explicit
empty model and effort fields still mean engine default. Unavailable choices are refused, including
a retired saved model or unsupported model/effort combination. They remain visible
in the editor until the user repairs them. Backup import validates exact shape and
text independently of live catalogs so an offline engine does not prevent restore.

## Persisted shape

`engines.defaults` contains exactly these rows in `data/config.json`:

```json
"defaults": {
  "claude": {"permission_mode": "", "model": "", "effort": ""},
  "codex": {"permission_mode": "", "model": "", "effort": ""},
  "opencode": {"permission_mode": "", "model": "", "effort": ""}
}
```

Empty permission delegates to the driver's original permission default. Fresh
installations initialize this shape. Existing config and backup archives must
already contain the complete current shape; runtime conversion is not supported.

## Model catalogs, pickers and stars

Per-engine starting choices live in the exact `engines.defaults` config map,
exposed by `engine_defaults.py` and the additive `engine-defaults` GET/PUT API
on both runtimes. They initialize new sessions and are captured into requested
switches; never retrofit an existing session or queued switch. Tasks initially
select Main's engine and use that backend's saved model, effort and permission
defaults. Keep engine-native empty model/effort choices distinct, validate
against the selected model's catalog, and preserve snapshot coverage.

### Pickers

Every picker asks one question through `engineOffersModel`/`isCustomModel`/
`pendingModelRows` in `app.js`: "Custom…" is a model the engine does not offer,
and a dynamic catalog that has not answered (`model_catalog_loaded !== true`) is
serving its driver's provisional fallback list, which proves nothing - such a
model is shown by name and its effort levels stay offered until the real list
arrives, and a refresh that finally names it closes the custom box instead of
keeping a catalogued model dressed up as hand-typed text.

### Model spellings

Driver-owned model-row `aliases` cover alternate request spellings (Claude's
resolved IDs and `[1m]` selectors); exact values win, and pickers retain the
saved request while using the matching label and per-model effort levels. A
row's identity is its `resolved_model`, never the picker's spelling: Claude
Code's `initialize` picker spells the current model as it was requested and
spells an org-gated row (Fable) from its persisted
`additionalModelOptionsCache`, written by whichever request last refreshed it,
so one read says `fable[1m]` and a turn on another model says
`claude-fable-5-1[1m]`.

`ModelCatalog` (drivers/base.py) therefore carries every spelling the engine has
shown for a resolved model forward as an alias across discoveries
(`inherit_spellings`), a running turn's picker (`ingest`) adds spellings and
never-named rows to the probe's list instead of replacing it, and
`cover_model_spellings` - `web._engines_payload` hands every dynamic driver the
saved default and each session's model (`_model_spellings`) after the refresh -
asks the CLI itself what an unlisted spelling names (a `--model <spelling>`
initialize probe, at most `MODEL_RESOLVE_LIMIT` per read and once per catalog)
and keeps the answer only when it resolves to a listed model (`learn_spelling`);
a spelling the CLI resolves to itself stays hand-typed.

Never derive a family from the text of a spelling. See
`tests/model_catalog_test.py`. `model_catalog_loaded` requires a successful
catalog, never merely a failed attempt's check timestamp.

### Stars

The composer's three desktop lists also SET those defaults one field at a time:
`openChoiceMenu`'s `stars` option (`{value, offered, title, pick}`, read again
from a `live` spec) puts a `.choice-star` column at every row's left edge, the
glyph's ink where the text would start and a footer row indented to the labels
(`choice-indent`). The starred row is filled in the accent, the lit row shows an
outline, and under `(hover:hover)` every offered row shows a faint one.

A press on a star (or Shift+Enter on its row) is `pick`, shown at once
(`starPending`, one at a time), with the list kept open and never the row's own
pick. `SessionView.choiceStars(kind)` says what a list stars for the engine the
pickers speak for: a model row by its catalog row (aliases included), no star on
Custom… or pending rows, and effort only where the default model has the level.
`saveEngineDefault` sends the full row to the defaults `PUT`, resets the effort
when the new model lacks it, lands the answer through `rememberEngineDefaults`
(shared with the dialog) and is one toast either way.

Native selects (touch) carry no star. See the star section of
`tests/live_controls_ui_test.js` and the console browser suite's
`--engine-stars-only` lane.
