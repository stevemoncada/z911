# Courtesy Hold (auto leveling) — design

Date: 2026-12-25 · Status: approved in conversation (pending doc review)

## Intent

At party games a team can run away with it, and the rest of the room checks out. Courtesy Hold
is an optional host setting: once a team's lead is big enough, that team's buzzers open a little
later than everyone else's on regular clues, which gives the trailing teams a fair shot at the
buzz. It's meant to be gentle, visible and easy to tune during the game.

- **Goals:** keep the trailing teams in it; let the host tune the strength live; make it obvious
  to the room what's happening.
- **Non-goals:** changing scoring, wagers, Daily Doubles, Final or the tiebreaker; any
  handicap in Solitaire.
- **Anti-goals:** a hidden handicap that makes the leaders think their phones are broken; any
  extra penalty for the leaders beyond the delay itself.

## Behavior (decided)

- **Two new host settings** in the Settings sheet, stored in `LiveState.settings` and treated
  like the others (undo never reverts them, `reset_game` keeps them, they carry across game
  switches, missing/invalid values fall back to the default):
  - `level_delay` ("Courtesy hold"): 0–2 s in 0.25 s steps, **default 0 = off**.
  - `level_lead` ("Hold when ahead by"): $500–$10,000 in $500 steps, default $3,000. The
    threshold is **the same in Single and Double Jeopardy** (Steve, 2026-12-25).
- **Who is held:** the team in **sole first place** whose lead over 2nd place is at least the
  round's threshold. If first place is tied, nobody is held. The check runs when the buzzers
  open (`open_buzzers`, and again on the reopen after a Wrong), so the scores at that moment
  decide it.
- **Scope:** regular clues only. Not Daily Doubles (no buzzing), not Final, not the tiebreaker.
- **During reading:** no change. An early tap by anyone (the leaders included) gets the normal
  early-buzz lockout.
- **During the hold:** the held team's buzzes are refused with a new `BuzzResult.HELD`. **No
  lockout, no penalty, nothing changes.** When the hold ends, they buzz normally. If someone
  has already buzzed in, they get the usual `too_late`.
- **Phones (held team):** when the buzzers open, the buzzer shows **"Courtesy Hold"** with a
  bar that drains over the hold, then flips to BUZZ. Taps during the hold do nothing visible
  beyond the message.
- **TV:** the held team's podium shows a "Courtesy Hold" pill (the existing `.podium-tag`
  style) for the length of the hold. No sound.
- **Host phone:** a short note on the live clue, e.g. "Center on courtesy hold (1.0 s)".

## Approaches

1. **The engine owns the hold (chosen).** `GameEngine` decides the held team when the buzzers
   open, records it on the current clue, enforces it in `buzz()`, and projects it to everyone.
   This keeps the engine as the single authority, and TV, phones and host all render from the
   projection.
2. **Filter in the hub.** Drop the leader's buzzes before they reach the engine. The engine
   stays untouched, but the hold would need a side channel to reach the TV, phones and host.
   Rejected.
3. **Phone-side only.** The leader's phone just won't send buzzes. Trivial to build, but it
   trusts the client: a stale or reloaded phone would skip the hold and the TV couldn't show
   it. Rejected.

## Design notes

- `CurrentClue` gets `held_team: TeamId | None` and `hold_seconds: float` (0 = no hold), set at
  each buzzer open and cleared when the clue moves to answering or ends. Old snapshots without
  them load as no hold.
- The hold is measured from the start of the current `buzz_window` timer: the team is held
  while `elapsed < hold_seconds`. Because restore restarts the buzz window from full duration,
  **a restart also restarts the hold** (same policy as the timers).
- Projections (public and host): `hold: {team, duration, deadline} | null`, present only in
  `open` while the hold is still running. The hub stamps `remaining` at send time, like
  `timer`. Nothing secret is involved.
- `set_setting` accepts `value` as well as `seconds` (the lead is in dollars). `seconds` keeps
  working for the existing keys. Host steppers use each limit's `step`; the lead shows as
  dollars.
- Hub: `buzz_result` carries `held` to that phone. The phone already gets `hold` from state, so
  the result is only a fallback for showing the message.

## Calls I made (Claude), flagged for review

- No hold when the held team is the only team left unlocked (after Wrongs). Nobody is left to
  level against.
- A settings change applies at the next buzzer open, not to a hold already running (same as the
  timers).
- Holds aren't undo state. Undo rules stay as they are; a reopen after an undo re-checks the
  scores like any other open.
- Defaults (off, $3,000) are a starting point to tune at the table.

## Left to the builder

- Exact phone/TV/host copy placement and styling. Use theme tokens only (theme guard) and keep
  the phone/board JS ES2018.
- Tests: `tests/test_courtesy_hold.py` with the manual scheduler (threshold edges, ties,
  the same threshold in Double, reopen after a Wrong, `held` has no lockout, restore, projection), plus the
  settings round-trip. Add a step to `scripts/smoke_prod.py` if it's cheap.
- CLAUDE.md: add a short "Courtesy Hold" bullet under Game engine and the WS protocol
  (`held`, `hold`, the new setting keys, `set_setting` `value`).
