# MAD XIX — mechanics delta (pass 2)

**Source:** Steve's Claude Doc "MAD XIX Jeopardy: game mechanics spec"
(https://claude.ai/artifact/6xrmk4kurQfynvyRgy2Hej), a pressure test of edge cases written
after the first build (Z91-995). This document lists only where the build differs from that doc,
plus Steve's answers to its open questions (2026-12-16). Where this doc and
`2026-12-16-z911empire-and-mad-xix-jeopardy-design.md` disagree, **this doc wins**.

## Intent

Game night is Sat Dec 19. The first build plays a full game, and Steve then walked the rules and
edge cases looking for gaps. This pass closes those gaps before the Friday rehearsal. The goal is
that nothing on the night forces Steve to improvise around the software.

## Goals

- Every rule in the mechanics doc that the build doesn't yet follow is implemented (list below).
- Timers can be tuned from the host phone during the rehearsal, with no redeploy.
- Every new rule is covered by engine tests (`ManualScheduler`, no real sleeps). The production
  smoke test and the Rehearsal game exercise the new flow.

## Non-goals

- **Don't remove anything the mechanics doc doesn't mention.** The doc isn't a full definition
  of the game. Keep the 3 s lead-in after a buzz, the "Picks next" tag, Kill clue, the DD
  "True Daily Double" button, End round, Reset, the existing Undo chip, and so on.
- No change to rules the build already matches. For the record, these already match: teams and
  values, DD placement, response/note privacy, manual buzzer open, the 0.25 s per-device
  early-buzz lockout, first buzz wins, the buzzers-open lights, buzzer hardening, auto-reopen on
  wrong, control rules, lowest score picks first in Double, the host-only DD wager and its max,
  Final submitted from phones, manual adjust, and reconnect.
- **The answer timer running out does not auto-judge** (Steve, 2026-12-16). It stays a signal
  only (`times_up`) and Steve taps right or wrong. This overrides the doc's "Proposed" line.

## Anti-goals

- An in-progress game (the live snapshot on prod) must not break or blank its board when this
  deploys. Old snapshots load with sensible defaults.
- No fiddly host steps. Every new host action is one tap from the bar or a sheet.
- Responses and notes still never reach a public projection before the reveal. Extend the
  `SECRET` fixture tests to every new field (tiebreaker included).

## Approaches

There's one sensible way: extend the existing engine, projections and views in place.
- A separate tiebreaker "mini-game" would duplicate the buzz/judge machinery. Rejected.
- Timers in env/`Config`, or a per-game MCP tool, were offered. Steve picked the host Settings
  sheet so he can tune timers mid-rehearsal from his phone.

## Changes

Names in `code` are suggestions; the builder may choose others.

### D1. Host Settings sheet and configurable timers

- Three timers become live settings: **buzz window** (default **10 s**, was 5), **answer**
  (default **10 s**, was 15) and **Final** (default **60 s**, was 30). The 3 s lead-in and the
  0.25 s early-buzz lockout stay constants. They aren't in Steve's doc.
- Store the settings in live state (`LiveState.settings`) so they survive restarts. A missing
  value falls back to the default. Settings are never reverted by undo: restoring a
  `Judgment.before` snapshot keeps the current settings.
- **Settings carry into the real game.** They are kept across `reset_game`. `active.switch`
  (MCP `set_active_game`, `make activate-game`) copies the outgoing game's settings into the
  incoming game's live state. That way Friday's tuning on "Rehearsal" is what "MAD XIX" plays
  with on Saturday. No SQL change is needed.
- Host command `set_setting {key, seconds}` (host only). Allowed ranges: buzz window 3–30 s,
  answer 5–60 s, Final 15–180 s, whole seconds. A change applies to the next timer started; a
  running timer keeps its duration.
- Host UI: a "Settings" sheet beside the Scores sheet, with − / + steppers (1 s steps; 5 s for
  Final) and a "Defaults" reset.
- Restore policy is unchanged: in-flight timers restart from their full (current-setting)
  duration.
- Update the stale durations in: the `engine.py` docstring, CLAUDE.md "Restore policy", the
  original spec's Game flow section, and `docs/game-night.md`.

### D2. Category reveal

- At the start of Single and of Double, all six category titles are hidden on the TV.
  Live state tracks `categories_revealed` (0–6) for the current round. The count resets to 0 when
  a round starts, including after `reset_game`.
- Host command `reveal_category` reveals the next title, left to right. `reveal_all_categories`
  is a small escape button that reveals the rest in one tap.
- `pick_clue` is refused ("reveal the categories first") until all 6 are revealed. Setting who
  picks is still allowed during the reveal.
- Public projection: hidden titles are `null`. Value tiles may show as usual. Host projection:
  all titles, plus which index is next.
- TV: hidden categories show as blank category tiles. Each reveal flips or fades the title in
  (the builder picks the animation; under 1 s, no sound needed).
- Host view during the reveal: a big "Reveal next" button in the bottom bar, the title that will
  appear next, and the **category intro line**: the category's own optional `intro` field, set
  via MCP `set_category` (`intro`, omitted keeps it) or `set_category_intro` (blank clears). It
  shows for the most recently revealed category, so Steve reads the title and then the
  instruction. Host-only; never in the public projection.
  Changed 2026-12-17 (Z91-1018): was the row-1 note.
- Back-compat: a snapshot without `categories_revealed` loads as 6 (fully revealed), so a game
  already in progress is not blanked.

### D3. Player names

- The player pick screen asks for **team and name**. The name is required: 1–20 characters
  after trimming, **plain ASCII letters and digits only, plus single spaces between words**
  (`^[A-Za-z0-9]+( [A-Za-z0-9]+)*$`; Steve, 2026-12-16: no Unicode or emoji). The input rejects
  anything else inline. The name is saved in localStorage (`madxix.name`). Returning phones skip
  straight back in, with a way to change name and team.
- The player `hello` carries `name`. The server validates it with the same rule, after trimming
  and collapsing runs of spaces. The hub keeps it on the `Connection`. A hello without a valid
  name is an `error`. Update the protocol doc in `hub.py` and CLAUDE.md.
- `buzz()` takes the buzzing player's name. `CurrentClue` stores `buzzed_player` next to
  `buzzed_team`, and it clears whenever `buzzed_team` clears.
- Public and host projections carry `buzzed_player`. The TV shows the name with the team on the
  answering display and podium. The host shows it in the answering headline. Other phones may
  show "<Name> (Center) buzzed".
- Host `devices` may list names per team. Nice to have, not required.
- Smoke test and demo clients send names.

### D4. TV: control glow and wrong-answer sound

- The podium of the team with control glows whenever `control` is set in Single and Double
  (board, reading, open, answering, revealed). The glow is styled clearly differently from the
  existing "answering" `lit` highlight, for example a steady soft outline versus the bright
  answering fill. Keep the "Picks next" tag.
- New synthesized sound `S.wrong()` (short low buzz, nothing from the show). It plays on the
  board when a regular-clue judgment is Wrong (`locked_teams` grows) and when a DD is judged
  wrong. It never plays on the first state after load or reconnect. Add it to `web/SOUNDS.md`.

### D5. Rule fixes: DD minimum and everyone plays Final

- **Daily Double minimum wager is $5.** Engine `set_wager` rejects amounts under 5 with a
  user-safe message. The host keypad blocks sending under $5. The max is unchanged.
- **All three teams play Final**, whatever their score. `eligible` is always all teams. Each
  team's wager range is `$0..max(0, score)`, so a team at ≤ $0 can only wager $0. Live
  re-clamping while wagers are open or locked still follows score adjustments; the eligibility
  churn in `_refresh_final_eligibility` goes. Never skip straight to standings.
- Remove the "sits this one out" text on phones, the "Sitting out" text and dimming on the TV,
  and its host equivalents.
- The reveal order is unchanged: lowest score first, across all three teams.

### D6. Final: one shared live box per team

- During `final_wagers` each phone shows the team's **one** wager box. During `final_answering`
  each phone shows the team's **one** answer box. Typing on any teammate's phone updates the
  team's saved value; the client sends it debounced (about 250 ms) on input, and again on blur.
  Every teammate's phone shows the current team value live.
- Conflicts: last write wins on the server. A phone that is actively typing (input within the
  last ~1.5 s, or the field focused and dirty) keeps its local text instead of being overwritten
  mid-keystroke, and shows "Teammate edited" with the team's value. Once it stops typing, it
  adopts the team value. The builder decides the exact UX, within these rules.
- **Whatever is saved when the Final clock runs out is the team's answer.** No Submit is needed.
  A "Done" or "Lock it in" button is optional and only cosmetic. A phone sends any unsent text
  when ~1 s remains. Phones lock (inputs disabled) at time-out.
- The wager box works the same way. Its value is validated against `$0..max(0, score)`.
  Out-of-range input shows inline on the phone and isn't saved. Lock wagers still defaults
  missing wagers to $0.
- Privacy is unchanged: a team sees only its own wager and answer. The TV and other teams see
  only "wager in" / "answer in" status.
- **Team switching is blocked during Final** (`final_wagers`, `final_locked`,
  `final_answering`; Steve, 2026-12-16). A player `hello` naming a different team than that
  connection or device last used gets an `error` ("teams are locked during Final"), and the
  phone hides its "switch team" link in those phases. A phone that reconnects to the same team,
  or a brand-new device joining a team, is allowed. Switching works again from `final_reveal`
  on.

### D7. Final reveal in three steps

For each team, lowest score first, Steve taps:
1. **Show response**: the response appears on the TV (exists).
2. **Right / Wrong**: the TV shows the ruling. The wager stays hidden and the podium score
   doesn't change yet.
3. **Show wager**: the TV shows the wager, and the podium score updates (+ or −). Then on to the
   next team.

Undo works at each step: undoing step 3 hides the wager and restores the score; undoing step 2
clears the ruling. Whether the score delta is applied at step 2 (and hidden by the projection) or
at step 3 is left to the builder, as long as the TV shows the old score until step 3. After the
last team, "Show standings" works as today.

### D8. Undo reopens the buzzers, and Throw out

**Undo, on a regular clue that is still the current clue**:
- **Undoing a Correct** (Steve misjudged a wrong answer as right): take back the points, put
  control back to what it was before that judgment, add that team to `locked_teams`, and reopen
  the buzzers (`open`, fresh buzz window) for the teams that haven't answered. If every team is
  now locked, the clue ends dead (response revealed). No penalty is deducted by the undo itself;
  Steve can adjust if he wants one.
- **Undoing a Wrong**: give the points back and return to that team answering, with a fresh
  answer clock (today's behaviour). This also discards anything that happened on the clue after
  that Wrong, such as another team's buzz.
- On a Daily Double, in Final, or once the board has moved on to another clue, undo behaves as
  today: it restores the pre-judgment state on the same clue, or reverses only the score and
  control once moved on.
- Manual adjustments are still carried forward.

**Throw out** (new, a small host button next to Kill clue; Kill clue stays as is):
- Allowed while a clue is live (`dd_wager`, `reading`, `open`, `answering`) or just revealed
  (`revealed`, same clue).
- Reverses every score change judged on that clue (regular or DD), restores control to what it
  was when the clue was picked, marks the cell played, removes those judgments from the undo
  stack, and ends the clue with outcome `thrown_out`.
- TV: "Clue thrown out". The response is **not** shown. The host still sees it.
- Uses the in-page confirm, because it's destructive.
- Throw out is itself undoable: Undo right after a Throw out restores the clue as it was. If
  this is costly, the builder may skip it and document the omission.

### D9. Tiebreaker: content slot and MCP tool

- `Game` gets an optional `tiebreaker: {category, clue, response, note}`, the same shape as
  `FinalClue` plus `note`. Old games load with an empty tiebreaker.
- MCP: a new `set_tiebreaker` tool (game defaults to active; same clue/response wording as the
  other tools). `get_game` includes it. `validate_game` reports a missing tiebreaker as a
  problem labelled as a warning ("tiebreaker: missing (only needed if Final ends in a tie)"); it
  doesn't fail other checks. `copy_game` and export carry it. Update the MCP server
  instructions text.
- Edits to the active game call `active.reload_content()` as usual.

### D10. Tiebreaker play

- **The tiebreaker never changes scores**, right or wrong. Its judgments still go on the undo
  stack, with a zero delta.
- A tie for the top score counts even if the tied teams are at $0 or below.
- In `final_standings`, if two or more teams share the top score and the tiebreaker clue has
  content, the host gets **"Play tiebreaker"**. Without content, it's disabled with "add one in
  the Clue Editor".
- Flow, reusing the regular clue machinery where practical:
  1. "Play tiebreaker" shows the tiebreaker category on the TV.
  2. "Show clue" puts the clue up (`reading`).
  3. "Open buzzers". Only the tied teams can buzz. Other teams' phones show "Tiebreaker:
     <teams> only", and their buzzes get `team_locked`.
  4. Buzz, 3 s lead-in, answer clock, Right/Wrong, exactly like a regular clue. Names show
     (D3).
  5. **Right**: that team wins. TV shows "<Team> wins!" and the response. No points change.
  6. **Wrong**: the team is locked and the buzzers reopen for the remaining tied teams. If none
     remain, or the buzz window runs out, the TV shows the response and **"Still tied"**. Steve
     settles it by hand (score adjust, or calling co-champions).
- Undo works like a regular clue (D8 rules).
- The final standings screen shows the tiebreaker winner when there is one.
- There is one tiebreaker clue per game. There is no second clue.

## Left to the builder

- Command, field and class names; whether the tiebreaker reuses `Phase` values with a
  `round = "tiebreaker"` or adds phases.
- Animations, glow styling, sound design (synthesized only), and exact copy.
- How the Final score delta is staged (D7), as long as the TV behaves as written.
- Throw out internals (D8): for example storing control-at-pick on `CurrentClue`. Manual score
  adjustments made during the clue are kept, not reversed.
- Whether "Show response" in the Final reveal is undoable, whether Kill/Throw out apply inside
  the tiebreaker, and any small server grace window for late Final writes.
- How the smoke test forces a tie for the tiebreaker (score adjustments are fine).
- The exact typing and conflict UX for the shared Final box (D6), within its rules.
- No SQL schema change is expected (`PRAGMA user_version` stays 1). Snapshot and content JSON
  gain optional fields with defaults. If a builder finds a real SQL migration is needed, that's
  the migration gate: stop and ask.
