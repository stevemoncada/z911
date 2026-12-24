# Solo clue ratings + taste profile — design

Status: draft for Steve's approval (brainstormed 2026-12-24).
Builds on Solitaire (`2026-12-23-mad-xix-solitaire-design.md`, Z91-1052).

## Intent

Steve writes MAD XIX games with a Claude.ai skill, **jeopardy-clue-set** (uploaded by Steve; it builds
62-clue games through the MAD XIX Clue Editor connector). He wants those games to get truer to
his taste over time. While playing **solo**, he rates the clues that strike him on a few sliders
plus a note. Over time those ratings become a **taste profile**: a short written statement of his
preferences plus curated example clues, good and bad, with why. The skill reads the profile before
writing any game.

Steve alone decides what a good clue is. There are no other raters and no averaging across people.

## Goals

- Rate a clue right after it's revealed in solo, or later from the results screen, with no friction
  for the clues he doesn't care about.
- Keep a durable record: each rating stores a copy of the clue as he saw it, plus what actually
  happened (his grade and how fast he buzzed).
- Rating dimensions can be changed over time, through Claude, not on the phone.
- A taste profile stored on the server. Claude refreshes it from new ratings when Steve asks, shows
  him the changes and saves them only after he approves. The skill reads it at the start of every
  build.
- The skill changes once (new steps), not on every refresh.

## Non-goals

- Rating in party mode (host, board, phones).
- Per-user taste. Ratings, dimensions and the profile are **global**: one taste, Steve's. `clue_ratings.user_id` is recorded for the record only. The connector returns every rating, and the solo page only shows a run's own ratings (runs are per user already).
- Automatic profile updates. A refresh is always requested and approved.
- Server-side AI. All the thinking happens in Claude, through the connector.
- A web page for the profile or the ratings. Maybe later.

## Anti-goals (failure even if it works)

- Rating gets in the way of play. Rating is optional and every slider starts neutral.
- A neutral slider is read as an opinion ("average"). Untouched means nothing is saved.
- The skill has to be re-uploaded to Claude.ai to pick up new taste.
- The profile changes without Steve seeing what changed.
- An edit to a game silently changes what an old rating refers to.

## Approaches considered

- **A. Everything in the clue editor (chosen).** Ratings, dimensions and the taste profile are stored
  in the game database, with new connector tools. The skill reads the profile through the connector
  it already uses. One place, one connector, works from any Claude chat. Cost: the profile is only
  visible through Claude.
- B. Ratings on the server, profile written into the skill's SKILL.md. Rejected: every refresh would
  mean re-uploading the skill to Claude.ai.
- C. Ratings on the server, profile in a Claude Doc or Google Doc. Rejected: the skill would need a
  second connector, and the profile could drift from its ratings or be broken by a stray hand edit.

Dimension management: **through the connector (chosen)**, not a settings editor on the phone.
Dimensions change rarely, the ratings flow through Claude anyway, and a list editor on a 390px
screen isn't worth it.

## What Steve sees (solo page)

### Revealed screen (regular clue, Daily Double, Final)

Under the Right/Wrong grade, above Back to board:

```
  Rate this clue (optional)                    Reset
  Difficulty   too easy ──●── too hard for $600
  Obscurity    common   ──●── obscure
  Category fit loose    ──●── spot on
  Fairness     unfair   ──●── fair
  Fun          meh      ──●── loved it
  Note  [ one line…                    ]
```

- One slider per active dimension, in dimension order, labelled with the dimension name and its two
  end labels. Every slider starts at the center, which means "no opinion".
- The difficulty dimension's right label names the clue's value ("too hard for $600"; a Daily
  Double or the Final says "for this clue", or "for Final"). Difficulty is judged **relative to the
  clue's value**: center = right for its row. That matches the skill's row-based difficulty rule.
- **Only sliders he moves away from center are saved.** Moving a slider back to center un-sets that
  dimension. A clue with no moved slider and an empty note saves nothing, and deletes an earlier
  rating of that clue in this run.
- Saved when he leaves the clue: Back to board (or the next step after a Final grade), and also
  when the page is hidden (`visibilitychange`) or he quits to the games list. No Save button.
- **Reset** puts every slider back to center and clears the note.
- Sliders appear once the response is revealed (`revealed`, `final_revealed`), whether or not he
  has graded yet. They don't appear before the reveal.
- Coming back to a clue he already rated in this run (undo, reload) shows the saved values.

### Results screen

Under the score and counts: "Rate clues" lists every clue played in that run, by round and
category, with value, outcome and a dot when it's rated. Tapping one opens a sheet with the clue,
the response and the same sliders. It saves when the sheet closes. Finished runs listed on the games
list can be opened the same way, so he can rate later.

## Data

All new tables are additive, created by `_SCHEMA` with `IF NOT EXISTS`. There's **no
`user_version` bump**, following the solo rule in `store.py`. This is still a schema change: the
ticket that adds them is a **migration stop-gate** for the drive-tickets loop.

### `rating_dimensions` (global, edited only through the connector)

| column | notes |
|---|---|
| `key` | stable slug, primary key (`difficulty`, `obscurity`, ...). Never reused once created. |
| `label` | shown name ("Category fit") |
| `low_label`, `high_label` | end labels ("loose", "spot on") |
| `position` | display order |
| `relative_to_value` | bool; true only for difficulty-style dimensions: the page appends "for $N" to `high_label` |
| `hidden_at` | null = shown. Hiding only takes it off the phone: its ratings stay, `get_clue_ratings` still returns them (marked hidden), and `set_rating_dimension` on the key shows it again |

Seeded on first open, only when the table is empty:
- difficulty: "too easy" → "too hard", relative to value
- obscurity: "common" → "obscure"
- category_fit (Category fit): "loose" → "spot on"
- fairness: "unfair" → "fair"
- fun: "meh" → "loved it"

### `clue_ratings`

One row per (run, clue). Re-rating the same clue in the same run replaces the row.

| column | notes |
|---|---|
| `id` | |
| `user_id` | Clerk `sub`, like solo runs |
| `run_id` | FK to `solo_runs`, `ON DELETE SET NULL`, so a rating outlives its run |
| `game_id` | FK to `games`, `ON DELETE SET NULL`, so a rating outlives a deleted game. The snapshot keeps the text |
| `round`, `cat`, `row` | `final` round for the Final, with cat/row 0 |
| `snapshot` | JSON copy of the clue **as it was revealed in the run** (see "Solo engine change"): `game_name, round, category_title, category_intro, value, daily_double, wager, clue, response, note`. A re-save keeps the run's copy, so a later edit to the game never changes what a rating refers to |
| `outcome` | `right`, `wrong` or `unanswered`, from the run; null if ungraded |
| `buzz_ms` | ms from buzzers opening to his winning buzz. Null for no buzz, DD and Final |
| `scores` | JSON `{dimension_key: int}`; only moved dimensions; each −3..+3, never 0 |
| `note` | free text, ≤ 500 chars, trimmed; empty = none |
| `created_at`, `updated_at` | epoch seconds |

Unique on `(run_id, round, cat, row)`.

Slider scale: 7 stops, −3..+3, center 0 = not set. The low label is −3, the high label +3.

### `taste_profile`

Append-only versions; the latest row is current.

| column | notes |
|---|---|
| `id` | version |
| `body` | Markdown, ≤ 40 KB |
| `refreshed_through` | the highest `clue_ratings.updated_at` the refresh covered |
| `created_at` | |

### Solo engine change: revealed-clue copy

`SoloRun` reads game content live, so the run has to keep its own copy. When a clue's response is revealed (`reveal`, a no-buzz/skip ending, Final reveal), the run copies `category_title, category_intro, clue, response, note` into that cell's record in the snapshot. It's already revealed, so this doesn't break the privacy rule. The rating snapshot is built from that copy. Old snapshots without it fall back to live game content (tolerant load). The sweep and privacy tests cover the new fields.

### Solo engine change: buzz timing

`SoloRun` records the buzz time relative to the buzz window's start when a buzz wins (`open` →
`answering`). It's stored on the current clue and carried into the cell's record, so ratings made
later (from results) still have it. Old snapshots without it load as null (the tolerant-load rule).

### Export

`mad_xix.export` adds `rating_dimensions`, `clue_ratings` and `taste_profile` (all versions). This
is Steve's taste history, and `destroy-game` must not lose it. Exports stay local-only and gitignored.

**Restore:** `python -m mad_xix.import_ratings <export.json>` (plus `make import-ratings FILE=...`, run on the box through SSM like `export-game`) loads those three tables into a DB. Dimensions are merged by key, ratings are inserted with `run_id`/`game_id` = null (their snapshots carry the text), and profile versions are appended in order. Running it twice doesn't duplicate rows: ratings are deduped on `(created_at, round, cat, row, snapshot.clue)`, and a profile version already present is skipped.

## Solo API

Under `/mad-xix/solo/api`, with the same auth, same-origin, size-cap and no-store rules as the rest:

- `GET /rating-dimensions` → active dimensions in order.
- `GET /runs/{id}/ratings` → this run's ratings plus its played clues (round, cat, row, category
  title, value, outcome, rated?) for the results list. The clue and response come back only for
  clues already revealed in the run. A finished run's are all revealed.
- `PUT /runs/{id}/ratings` `{round, cat, row, scores: {key: int}, note}` → upsert, or delete when
  empty.
  - Refused (400) for a clue not yet revealed in this run, an unknown or hidden key, or a value
    outside −3..+3.
  - Scores already saved for a hidden dimension are kept on a re-save (the page never sends them), so hiding a dimension never deletes data.
  - Works on active and finished runs. Abandoned runs are read-only (409), like their state.
  - The server builds the snapshot, outcome and `buzz_ms`; the page sends only scores and note.
- The run `view` doesn't carry ratings. The page fetches them for the current clue when it enters
  revealed.

## Connector tools (`mad_xix/editor.py`)

- `list_rating_dimensions(include_hidden=false)`.
- `set_rating_dimension(key, label?, low_label?, high_label?, position?, relative_to_value?)`:
  creates the dimension if the key is new, else changes only the fields passed. Shows a hidden key again.
- `hide_rating_dimension(key)`.
- `get_clue_ratings(since?, game?, dimension?, min?, max?, has_note?, limit=100, cursor?)`:
  - Each item: snapshot, outcome, buzz_ms, scores keyed by dimension label (hidden ones marked),
    note, dates.
  - `since` accepts the literal `"last_refresh"`, meaning the current profile's
    `refreshed_through`.
  - Newest first, with a cursor for paging.
  - Includes a `summary`: count, per-dimension averages and the most extreme ratings.
- `get_taste_profile()` → `{body, version, refreshed_through, created_at, ratings_since_refresh}`
  (a count). Empty body before the first save.
- `save_taste_profile(body, refreshed_through)` → new version. Description: "Show Steve the
  changes and get his OK before calling."
- `get_taste_profile_history(limit=5)`: past versions, for comparing or rolling back. Rolling back
  = save an old body again.

Descriptions spell out the slider scale, that 0 never appears (unset), and that difficulty is
relative to the clue's value.

## Taste profile shape (convention, enforced only by the skill)

```
# Steve's clue taste (vN, through <date>, from N ratings)
## Principles          (short bullets, strongest first)
## Calibration         (per dimension: what "right" means for him, with clue examples)
## Loved               (5-10 exemplar clues: category, value, clue, response, why)
## Avoid               (5-10 counter-examples: same fields, why)
## Open questions      (patterns not yet clear)
```

Keep it under about 15 KB, so it's cheap to read on every build.

## Skill changes (jeopardy-clue-set)

Delivered as an updated SKILL.md for Steve to upload once. Builder's call where the file lives in
the repo or scratch: it holds no taste data, so committing it is fine.

1. Section 1: before anything else, call `get_taste_profile` and treat it as Steve's standing
   preferences. It's above the skill's general style advice where they conflict, but below the hard
   rules (no answer words, lengths, accuracy). If `ratings_since_refresh` is large (≥ 25), mention
   that a refresh is due.
2. Section 5, step 6 (Audit): check the draft against the profile's Avoid examples.
3. New section, "Refreshing the taste profile" (triggered by "update my clue taste" or similar):
   - Read the current profile.
   - Read `get_clue_ratings(since="last_refresh")`, paging through all of it.
   - Revise the profile, keeping what still holds and promoting strong new examples. Notes outrank
     slider numbers.
   - Show Steve a short diff summary plus the full new text, save only after he approves, and pass
     `refreshed_through` = the newest rating's `updated_at`.

## Testing

- Store: upsert/replace/delete-on-empty, unique key, FK `SET NULL` on run and game delete, hidden
  dimensions, the seed runs only on an empty table, export includes the tables.
- Engine: `buzz_ms` set on a winning buzz, null for DD/Final/no buzz, survives snapshot round-trip,
  old snapshot loads.
- API: auth/same-origin/size, refuses unrevealed clues and bad keys/values, abandoned 409, another
  user's run 404, the snapshot is built server-side from game content.
- Connector tools: filters, `since="last_refresh"`, paging, summary, profile versions.
- Page: Playwright check of the sliders on revealed/DD/Final, save-on-leave, results list rating,
  ES2018 (`es-check`), theme guard (sliders use theme tokens).

## Decided by Steve

- Rate only clues that strike him; sliders default to neutral.
- Dimensions managed through Claude (connector), not on the phone. Adding one later must be a one-sentence request ("add a 'wordplay' dimension, flat to clever"): `set_rating_dimension` with a new key, shown on the phone from the next reveal, no deploy. Hiding a dimension only removes it from the phone UI; its data stays and stays readable.
- Everything lives in the clue editor (approach A).
- He alone judges clue quality.

## Calls made in this design (Steve can override)

- Starting dimensions: difficulty (relative to value), obscurity, category fit, fairness, fun, plus
  a note.
- 7-stop scale, −3..+3; moving back to center un-sets.
- Auto-save on leaving the clue; rating from the results screen and from past finished runs.
- Snapshot taken when the rating is saved. Ratings survive run and game deletion.
- Ratings and profile included in `export-game`, with a restore command.
- Ratings, dimensions and profile are global (not per user).
- The rating snapshot comes from a copy of the clue the run keeps at reveal.
- The profile is append-only, with history.
- Refresh threshold hint at 25 new ratings.

## Left to the builder

- Slider widget details (native `input type=range` styled to the theme is fine), the exact
  layout, and the empty and loading states.
- How `buzz_ms` rides from current clue to cell record.
- The summary's exact shape in `get_clue_ratings`.
- Ticket split for the drive-tickets loop.
