# MAD XIX — playtest fixes (pass 3)

**Source:** the Dec 17 playtest with Kate and Livvy (Granola "Jeopardy Trial") and Steve's
follow-up decisions the same evening. Where this doc and the earlier specs
(`2026-12-16-z911empire-and-mad-xix-jeopardy-design.md`,
`2026-12-16-mad-xix-mechanics-delta-design.md`) disagree, **this doc wins**. In particular it
reverses the pass-2 non-goal "keep the 3 s lead-in".

Game night is Sat Dec 19. Everything here ships and is smoke-tested on prod before then.

## What we saw

- The 3 s lead-in after a buzz ("pre-countdown") distracted the host and caused a mis-judge
  (Emu marked correct for Ostrich while the host was reading the countdown).
- Players won buzzes by slamming the button: the 0.25 s early-buzz lockout is no deterrent.
- Phones gave weak feedback: nobody noticed "too early", and the winning phone says "You're in"
  instead of showing the clock.
- The TV didn't make it obvious who had buzzed in, or how much time they had.
- Team names can only be changed through the MCP clue editor.
- "Kill clue" vs "Throw out" didn't make sense to the host in the moment.

## Decisions

### D1. No lead-in: a buzz goes straight to the answer clock

- Remove `TimerKind.LEAD_IN` / `LEAD_IN_SECONDS`. A winning buzz (regular clue and tiebreaker)
  enters `answering` and starts the answer timer (the `answer` setting, default 10 s) at once.
- Restore: a snapshot whose timer kind is `lead_in` restores as a fresh answer timer.
- Undo of a Wrong ("that team answering, fresh answer clock") is unchanged in meaning.
- Host, board and phones drop every lead-in branch ("Lead-in" label, "get ready to answer").

### D2. Early-buzz lockout: 1 s default, host setting in 0.25 s steps

- New setting `early_lockout` in `SETTING_LIMITS`: default **1.0 s**, min 0.25, max 3.0,
  step 0.25. It is the first non-integer setting: settings values become numbers (int or float
  seconds); `set_setting {key, seconds}` accepts a number for this key and refuses values that
  are not a multiple of the step; the timer settings stay whole seconds.
- Same lifecycle as the other settings (Settings sheet stepper, `reset_settings`, kept by
  `reset_game`, copied on game switch, never reverted by undo, missing → default).
- `buzz_result` for an early buzz already carries `locked_until`; phones use it (D3).
- Lockouts stay unpersisted. The `EARLY` docs/comments that say 0.25 s are updated.

### D3. Phone buzz feedback: sound + visual; "You're on the clock"

- Every `buzz_result` gets a distinct full-screen flash + a short synthesized sound
  (`sounds.js`-style, WebAudio, unlocked by the buzz tap itself; provenance in `web/SOUNDS.md`):
  - **won** → team-colour flash, bright "ding", headline **"You're on the clock!"**
  - **early** → red flash, harsh buzz, "Too early!" plus a bar draining over the lockout
    (`locked_until`); the buzzer is visibly disabled until it ends.
  - **lost / team_locked / closed** → grey flash, soft thud, short reason ("Beaten to it",
    "Your team is locked out", …).
- `navigator.vibrate` where supported (no-op on iOS).
- While the phone's team is answering, the buzzer phone shows **"You're on the clock"** with a
  big live countdown (seconds left on the answer timer, `MadXix.timeLeft`), for the buzzing
  player and their teammates (teammates: "<Name> is on the clock"). At 0: "Time's up!".
- Tiebreaker uses the same flow.

### D4. Host sets team names

- The host Settings sheet gets a "Team names" section: three text inputs (Left / Center /
  Right) with a Save button.
- New host command `set_team_names {names: {left?, center?, right?}}`, handled by the hub (not
  the engine): trims, blank → default name, max 24 chars, then
  `store.update_game(active.game_id, …)` + `active.reload_content()` — the same path as the MCP
  `set_team_names` tool (share the helper). Live state untouched; everyone gets the new names on
  the next broadcast; `/mad-xix/teams` reflects it.
- Host-only (`HOST_COMMANDS` enforcement), errors back as `error`.

### D5. "Kill clue" / "Throw out" → "End clue" / "Void clue", with a one-line hint

Behaviour is unchanged; only labels and the explanation change:

- **Kill clue → "End clue"**, hint under it: *"Nobody gets it — shows the response, back to
  the board."* Tiebreaker: "End clue (still tied)".
- **Throw out… → "Void clue…"**, hint: *"Bad or misread clue — takes back its points, never
  shows the response."* The confirm sheet uses the same words. TV / phones / host headline
  "Clue thrown out" → "Clue voided".
- Wire command names (`kill_clue`, `throw_out`) and the `thrown_out` outcome stay as they are.
- CLAUDE.md, `docs/game-night.md` and the host-facing text are updated to the new names.

### D6. TV: flashy buzz-in wash; unmistakable "who's answering + time left"

- When a team wins a buzz (public `current.buzzed_team` goes from null to a team, regular clue
  or tiebreaker; not on first render/reconnect), the board plays a **full-screen wash** in that
  team's colour sweeping left → right, with the team name (and the player's name under it)
  sliding in from the right in big block letters (Impact-style condensed display face: self-host
  **Anton** (OFL) under `web/static/fonts/`, stack `Anton, Impact, sans-serif`), then clears just
  as fast. Total ≈ 0.9 s; it must not hide the clue for longer than that.
- After the wash, the clue screen shows a bold answering band: team colour, team name + player
  name, and a large countdown (number + draining bar) of the answer timer.
- When the answer clock hits 0 (`times_up`), the band switches to a big **"TIME'S UP"**
  (the existing time's-up sound stays).
- Respects the `--u` sizing and `fit()` for long names.

## Out of scope

- Undo already covers mis-judges; no change.
- The host "find the response" nav concern from the playtest was dropped by Steve.

## Testing

- Engine: no lead-in (buzz → answering + answer timer, incl. tiebreaker and restore of an old
  `lead_in` snapshot), `early_lockout` setting (default, steps, bounds, lockout duration used by
  `buzz`), all with `ManualScheduler`.
- Hub/server: `set_team_names` host-only, persistence, broadcast.
- Visual checks with Playwright (board wash + band, phone feedback, host Settings sheet, new
  labels); `make check` green; `make smoke-prod` updated for the no-lead-in flow and passing on
  prod after deploy.
