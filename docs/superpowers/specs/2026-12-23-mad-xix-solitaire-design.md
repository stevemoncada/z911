# MAD XIX Solitaire mode — design

Status: draft for Steve's approval (2026-12-23).

## Intent

Steve wants to play a full MAD XIX game alone on his phone: today mostly the Ayla-seeded "Daily Challenge" sets, which he deliberately has not seen. It is self-graded: he says his response out loud, reveals the real one, and taps Right or Wrong. He wants it to keep the party game's flow (incremental category reveal, buzzers, Daily Doubles, Final), even though some of it is a little silly alone.

For now it is Steve only, nothing shared. He has bigger plans (sharing, other players, daily sets for friends), so the build should be a foundation those can grow from, not a throwaway.

## Goals

- Play any stored game solo, start to finish, from the phone, with progress saved server-side after every action (survives refresh, phone swap, server restart).
- Same feel as party mode: hidden categories revealed one at a time with intros, buzzers that open after a reading time, early-buzz lockout, buzz window, answer clock, Daily Double wagers, Final wager + clock, the board's sounds and the game's color theme.
- Self-grading with honest scoring: Right +value, Wrong −value, not buzzing = no change.
- Solo play never touches the party game: not its live state, the TV, phones, hub or settings.

## Non-goals (for now)

- Other players, sharing, leaderboards, public daily links. (Data model keys runs by user so these can come later.)
- Typed responses / automatic grading.
- Tiebreaker (no one to tie with).
- An MCP tool for solo runs.

## Anti-goals

- Bending `GameEngine` (three teams, host, hub) to fit one player. Solo gets its own small engine.
- Sending a response to the browser before it is revealed in that run (keeps the door open for sharing; and Steve does not want spoilers).
- Any change in party behavior, party tests or prod party data.

## Approaches considered

- **A. All client-side** (page loads the whole game incl. responses, logic + progress in localStorage). Smallest, but progress is stuck in one browser, responses ship before reveal, and sharing later means a rewrite.
- **B. Server-side solo engine + saved-runs table — chosen** (Steve, 2026-12-23). Python engine tested like the rest, server holds the run, page fetches each response only at reveal. Costs a schema migration (approved by Steve).
- **C. Reuse the party engine with one team.** Collides with the party game's saved state and drags in teams/hub/host steps. Dropped.

## How a run plays

1. **Pick a game.** `/mad-xix/solo` lists every stored game. Only games whose `validate()` is ready can start a run; others are listed disabled with "not ready" (so no blank clue can come up). Warnings don't block. Each shows **Resume** (if Steve has an unfinished run of it) and **New run**, plus past finished runs (date, final score). New run while one is unfinished asks to confirm and marks the old one abandoned.
2. **Tap to start** (one-time per page load): unlocks audio, requests a Screen Wake Lock.
3. **Category reveal.** Each round (Single, then Double) opens with all six titles hidden. **Reveal next** flips the next title in (left to right) with the category whoosh and shows its `intro` line if it has one; **Reveal all** shows the rest. Clues can't be picked until all six are shown. The last revealed title + intro stays visible until the round's first pick.
4. **Board.** 6×5 grid, played cells blank, score at the top. Pick any unplayed clue.
5. **Regular clue:**
   - **Reading:** clue text shows, buzzer dim. Reading time = `max(2, 1 + len(clue) / reading_speed)` seconds (`reading_speed` chars/s, setting).
   - **Early buzz:** buzzing during reading locks the buzzer for `early_lockout` seconds (phones' "early" feedback + sound). Buzzers still open on schedule; a lockout that runs past the opening just delays when he can buzz.
   - **Open:** side lights on, buzz-window bar drains over `buzz_window` seconds, buzzers-open sound.
   - **Buzz in time:** buzz-in sound, answering state with the answer clock (`answer` seconds from the buzz, i.e. deadline = buzz time + `answer`; red pulse ≤3 s; time's-up sound at 0). **Reveal** is available at any time while answering (and after the clock runs out: the clock never grades). Reveal shows the response and the host note, then **✓ Right** (+value) / **✗ Wrong** (−value) with the right/wrong sounds.
   - Every action settles first, so a buzz that arrives after the window's deadline (page hadn't re-fetched yet) is refused and the clue is already `unanswered`.
   - **No buzz:** window runs out → time's-up sound, response + note shown, no score change, outcome `unanswered`. **Back to board**.
   - After grading: **Back to board**.
6. **Daily Double** (placement: party mode's rule and helper reused as-is: authored flags, topped up randomly to 1 in Single / 2 in Double; resolved once at the round's first pick and stored in the run, so resuming never re-rolls). Splash + sound, then a wager keypad: $5 up to `max(score, round's top value)` ($1,000 Single / $2,000 Double); "True Daily Double" = the max. Then the clue (no reading/buzzer), answer clock starts at once, Reveal, Right (+wager) / Wrong (−wager).
7. **Round end** when every cell is played, or **End round** (confirm) at any time on the board. Single → Double (fresh hidden categories) → Final.
8. **Final.** Always played (as party mode: at ≤ $0 the only wager is $0). No buzzer. Category shown, based on the score after Double, wager $0..`max(0, score)` (so ≤ $0 can only wager $0), then the clue with the `final` clock (think music cue), Reveal (response + Final note), Right/Wrong ±wager. Then **Results**.
9. **Results.** Final score; counts of right / wrong / unanswered (DDs and Final counted in right/wrong); past runs of this game. Run marked finished.

**Undo last** (header chip whenever available): reverses the most recent grade (regular, DD or Final). If still on that clue, back to "revealed, ungraded"; if already back on the board, only the score and the cell's outcome revert (cell stays played). Repeated undo walks further back. Undo from Results reverts the Final grade and sets the run back to `active` (results screen goes back to the Final reveal). No undo for picks, reveals, wagers or End round (as party mode, those aren't undoable steps).

**Quit run.** From the header, "Abandon run" (confirm) marks it `abandoned` at any point, so a run can never get stuck (e.g. a Final he never grades just stays resumable at the Final reveal until graded or abandoned).

**Pause safety.** Leaving mid-clue and coming back: timers are deadlines on the server; on resume, anything past its deadline has already resolved (reading → open; open → unanswered; answer clock → time's up, still gradeable). No timer restarts.

## Settings (solo only)

A Settings sheet on the solo page; values saved per user (not per run), shared by all his solo runs, never by party mode. Defaults and ranges follow party mode where they exist:

| key | default | range | step |
|---|---|---|---|
| `reading_speed` (chars/s) | 15 | 8–30 | 1 |
| `buzz_window` (s) | 10 | 3–30 | 1 |
| `answer` (s) | 10 | 5–60 | 1 |
| `early_lockout` (s) | 1.0 | 0.25–3 | 0.25 |
| `final` (s) | 60 | 15–180 | 1 |

A change applies to the next timer started. Reuse `SettingLimit` style validation; missing/invalid stored values fall back to defaults.

## Architecture

### Engine: `mad_xix/solo.py`

`SoloRun` — a pure state machine over a `Game` (content read live, so mid-run edits change only text) plus a run state dataclass, with an injected clock (`now: Callable[[], float]`, monotonic-free wall time as epoch seconds so deadlines persist). No `Scheduler`, no asyncio: **timers are stored deadlines**, and every call first runs `settle(now)`, which applies any expired deadline transitions in order (reading→open, open→unanswered, answering clock→time's up). Illegal actions raise `GameError` (user-safe message) and change nothing.

Phases: `reveal` (categories hidden/partly shown) → `board` → `reading` → `open` → `answering` → `revealed` → `board`…; `dd_wager` → `dd_answering` → `revealed`; `final_category` (wager) → `final_answering` → `final_revealed` → `finished`. Exact phase names are the builder's call.

Actions: `reveal_category`, `reveal_all_categories`, `pick {round,category,row}`, `buzz`, `reveal`, `grade {correct}`, `back_to_board`, `set_wager {amount}`, `end_round`, `undo`. (`settle` is implicit.)

Run state (JSON snapshot, versioned with a `v` field): round, categories_revealed, daily_doubles (per round, once resolved), played cells `{key: {outcome, delta}}`, score, current clue (key, phase, deadlines, buzz lockout_until, wager, revealed flag, graded outcome), undo stack of grade records, Final wager/outcome, counters. Snapshot/restore must round-trip; unknown/missing fields load with safe defaults.

Projection (`SoloRun.view()`): what the page renders — phase, round, score, board (titles `null` while hidden; per-cell played/outcome), reveal card (last title + intro, next), current clue text, timer `{kind, deadline, duration}` with server time, wager limits, results. **`response` and `note` appear only once revealed in this run** (and the Final's only at Final reveal). Tests enforce with the fixtures' `SECRET` markers, as `test_projections.py` does.

### Storage: additive tables (no `user_version` bump)

```
solo_runs(
  id          INTEGER PRIMARY KEY,
  user_id     TEXT NOT NULL,                       -- Clerk user id (sub)
  game_id     INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
  status      TEXT NOT NULL,                       -- 'active' | 'finished' | 'abandoned'
  state       TEXT NOT NULL,                       -- SoloRun snapshot JSON
  score       INTEGER NOT NULL DEFAULT 0,          -- denormalized for listings
  created_at, updated_at, finished_at TEXT
)
-- at most one active run per (user_id, game_id): partial unique index
CREATE UNIQUE INDEX solo_runs_active ON solo_runs(user_id, game_id) WHERE status = 'active';
solo_settings(user_id TEXT PRIMARY KEY, settings TEXT NOT NULL, updated_at TEXT)
```

The new tables and index are created with `CREATE ... IF NOT EXISTS` on every open (added to `_SCHEMA` and also run for existing v1 DBs), and `SCHEMA_VERSION` stays 1. Reason (my call, from the builder check): today's `_migrate` refuses a DB whose `user_version` is newer than the code, and `install.sh` rolls back to the previous release when a deploy fails; with a bump to 2, that rollback would boot old code against a v2 DB and the game would stay down. Additive tables keep rollback safe (old code ignores them). Rule going forward, documented in the store docstring: purely additive tables don't bump the version. Existing games, live state and scores untouched. Test: open a v1 DB file with data, open with the new code, data intact and solo tables present; reopening is idempotent. `delete_game` cascades its solo runs (state that). Export (`mad_xix.export`) is unchanged for now (solo runs not exported; builder may add them if trivial).

Deploy note: the tables are created on prod at service start. Back up with `make export-game` first (already part of the deploy routine).

### Server: HTTP JSON API

Solo is request/response, not broadcast, so plain HTTP (no hub, no WebSocket):

- `GET /mad-xix/solo` — page shell (themed like other pages; theme = the run's game when one is open, applied client-side from the view's `theme`).
- `GET /mad-xix/solo/api/games` — games + this user's active run id + finished runs per game.
- `POST /mad-xix/solo/api/runs {game_id, replace?: bool}` — new run (409-style error if an active one exists and `replace` is not set).
- `GET /mad-xix/solo/api/runs/{id}` — settle + view.
- `POST /mad-xix/solo/api/runs/{id}/action {type, ...}` — settle, apply, persist, return the view (or `{error}`).
- `GET/PUT /mad-xix/solo/api/settings`.

Every view carries `server_time`; the page counts down locally from deadlines (as `MadXix.timeLeft` does) and, when a local timer hits zero, re-GETs the run so the server settles it. Auth: the host session cookie; only `MAD_XIX_HOST_USERS` ids (same check as the host page), else 401/403. This allowlist gate is deliberately temporary (Steve only, for now); keying runs and settings by Clerk `sub` is what lets a later "any signed-in player" change swap the gate without touching the data. Prod is one uvicorn process, so the per-run lock is in-process (`threading.Lock` per run id). A run is only reachable by its own `user_id`. POSTs refuse cross-site requests (same `Origin`/`Sec-Fetch-Site` check as logout). Persist after every successful action and after any settle that changed state. Concurrency: one lock around load-settle-apply-save per run.

### Page: `web/pages/solo.html` + `web/static/solo.js`

- Phone-first (~390 px, one-handed), works on desktop. Same visual language as host/phones; colors via theme tokens (theme guard applies); ES2018 like the player/board JS (old-device rule is cheap to keep and the page may be shared later).
- Screens: game list → (Tap to start) → reveal/board → clue (reading/open/answering/revealed, side-light-style draining bar, big BUZZ button, Reveal, ✓/✗) → DD wager keypad → Final (wager, clue + clock) → results. Header: score, Undo chip, Settings, Quit to list.
- Sounds: reuse `sounds.js` board cues (whoosh, dailyDouble, buzzersOpen, buzz, right, wrong, timesUp, think, fanfare on results) and `audio-files.js` custom files, plus the phone early-buzz cue; fire on transitions, never on first load/resume.
- Auth gate like host.js: signed out → Sign in; not allowlisted → Not authorized.
- Chooser `/mad-xix` gets a "Solo" link.

## Tests (pytest, `make check` green)

- `tests/test_solo.py`: full run end to end with a fake clock (reveal gating, reading time formula incl. 2 s floor, early-buzz lockout, buzz window expiry → unanswered, answer clock expiry still gradeable, Right/Wrong scoring, DD wager bounds and resolution, End round, Final wager bounds incl. ≤ $0, results counts, undo cases, settle-on-resume after long gaps, snapshot round-trip, mid-run content edit).
- Projection privacy: no `SECRET` response/note marker in any view before its reveal, across every phase.
- Store: v1 → v2 migration with existing data; one active run per user+game; cascade on game delete; settings round-trip + invalid fallback.
- Server: auth (signed out 401, not allowlisted 403, other user's run 404), cross-site POST refused, API happy path, errors leave state unchanged.
- Party suite unchanged.

## Left to the builder

Exact phase names, view field names, module split, CSS details, how the reveal card and buzz bar look on the phone (consistent with existing phone/host styling), whether to include solo runs in export.

## Delivery

One Linear parent under Z91-1020 with child tickets (engine + storage → API → page), `blocks` relations in that order. Migration gate is pre-approved by Steve (2026-12-23). Ship via the usual branch → PR → squash → `make deploy-game` (export first), then a quick prod check by playing a few clues of a scratch copy.
