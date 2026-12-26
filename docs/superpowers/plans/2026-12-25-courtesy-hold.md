# Courtesy Hold Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Optional host setting that delays the buzzers for a team leading by a set margin, shown as "Courtesy Hold" on that team's phones, the TV podium and the host phone.

**Architecture:** `GameEngine` decides the held team each time regular-clue buzzers open, stores it on `CurrentClue`, and refuses that team's buzzes (`BuzzResult.HELD`, no lockout) until `hold_seconds` into the buzz window. Projections expose `hold`; the hub stamps `remaining` at send time; the pages render from it.

**Tech Stack:** Python 3.12 (Starlette hub, pytest with `ManualScheduler`), vanilla JS (ES2018 for play/board), Tailwind.

**Spec:** `docs/superpowers/specs/2026-12-25-courtesy-hold-design.md`

**Branch:** `z91-1065-courtesy-hold` (create the Linear ticket first; commit the spec + this plan as the first commit).

## Global Constraints

- `level_delay`: 0–2 s, step 0.25, default 0 (= off). `level_lead`: $500–$10,000, step $500, default $3,000; the same threshold in Single and Double (no round scaling).
- Held = sole first place AND (first − second) ≥ threshold, measured at each regular-clue buzzer open. Tie for first → nobody held. No hold if the leader is the only team not in `locked_teams`.
- Regular clues only: never Daily Doubles, Final, or tiebreaker phases.
- Taps during the hold: `BuzzResult.HELD`, no device lockout, no state change. Reading-phase early buzz is unchanged (normal lockout, leader included).
- Copy: exactly "Courtesy Hold" (phone buzzer + TV podium tag). Host note: "<Team name> on courtesy hold (<n> s)".
- Settings follow existing rules: undo never reverts, `reset_game` keeps, game switches carry, invalid/missing → default. A change applies at the next buzzer open.
- `play.js` / `board.js` stay ES2018 (`npx -y es-check@7 es2018 <file>`); colors via theme tokens only (`tests/test_theme_guard.py`).
- No sound for the hold.

## Review Focus

1. Wrong → reopen with the leader still ahead: the hold re-applies to the reopened window (fresh hold from the new window start).
2. Undo of a Correct that reopens the buzzers (`_reopen_after_undone_correct`): the hold is re-evaluated against the restored scores.
3. Server restart mid-hold: `_rearm_timer` restarts the buzz window, so the hold restarts in full (`held_team`/`hold_seconds` persisted on `CurrentClue`).
4. Scores at $0/negative: a team at $0 leading two negative teams by ≥ threshold is held (sole first, margin counts, not absolute score).
5. The hub's cached projection after the hold ends: `hold` is still in the view until the next transition, with `remaining` stamped 0; clients must treat `remaining <= 0` as no hold.

---

### Task 1: Engine — settings and hold enforcement

**Files:**
- Modify: `mad_xix/engine.py` (`SETTING_LIMITS` ~L219, `BuzzResult` ~L242, `CurrentClue` ~L296 incl. `to_dict`/`from_dict`, `open_buzzers` ~L943, `buzz` ~L964, wrong-reopen ~L1070, `_reopen_after_undone_correct` ~L1463, `set_setting` ~L1485, `apply` `set_setting` case ~L833, module docstring)
- Create: `tests/test_courtesy_hold.py`
- Modify: `tests/test_settings.py`

**Interfaces:**
- Produces:
  - Constants `LEVEL_DELAY = "level_delay"`, `LEVEL_LEAD = "level_lead"`; `SETTING_LIMITS[LEVEL_DELAY] = SettingLimit(default=0, min=0, max=2.0, step=0.25, whole=False)`, `SETTING_LIMITS[LEVEL_LEAD] = SettingLimit(default=3000, min=500, max=10000, step=500, snap=True)`. New `SettingLimit.snap: bool = False`: when True, a whole value must also be a multiple of `step` (only `level_lead` sets it, so `final` keeps accepting any whole second). The `set_setting` error for it reads "level lead must be $500-$10,000 in $500 steps".
  - `BuzzResult.HELD = "held"`.
  - `CurrentClue.held_team: TeamId | None = None`, `CurrentClue.hold_seconds: float = 0.0`; serialized as `held_team` / `hold_seconds`; old snapshots load None / 0.0.
  - `GameEngine.held_team() -> TeamId | None` (who qualifies right now from scores + settings + round + `cur.locked_teams`).
  - `GameEngine.hold_deadline() -> float | None`: `timer.started_at + cur.hold_seconds` when phase is `OPEN`, timer kind `BUZZ_WINDOW`, `cur.held_team` set and `hold_seconds > 0`; else None.
  - `GameEngine.set_setting(key: str, value: Seconds)` (param renamed); `apply` accepts `{"key", "value"}` or `{"key", "seconds"}` (`value` wins).
- Implementation note: add `_open_regular_window(cur: CurrentClue) -> None` that sets `cur.held_team` / `cur.hold_seconds` (from `held_team()` and the `level_delay` setting, 0 when no one qualifies) then `_start_timer(BUZZ_WINDOW)`; call it from the three regular-clue sites (L961, L1070, L1475), not the tiebreaker sites (L949, L1330). Clear `held_team`/`hold_seconds` when the clue goes to answering (winning buzz) or finishes.
- `buzz()`: after the `OPEN` phase check and before the device-lockout check: `if team == cur.held_team and (d := self.hold_deadline()) is not None and now < d: return BuzzResult.HELD` (no `_device_lockouts` write, no commit).

- [ ] **Step 1: Write the failing tests** in `tests/test_courtesy_hold.py` (use `conftest` `engine`/`sched`, `helpers.open_clue`; set scores with `engine.adjust_score`; turn the feature on with `engine.set_setting("level_delay", 1.0)`):
  - `test_off_by_default`: left +$5,000, open → left buzz `WON`.
  - `test_leader_held_then_wins_after_delay`: left +$3,000, delay 1.0 → open; `buzz("left","d1")` == `HELD`; `engine.device_locked_until("d1") == 0.0`; phase still `OPEN`; `sched.advance(1.0)`; `buzz("left","d1")` == `WON`.
  - `test_others_buzz_during_hold`: same setup; `buzz("center","d2")` == `WON` at t=0.
  - `test_threshold_edges`: lead $2,999 → not held; exactly $3,000 → held.
  - `test_tie_for_first_not_held`: left $4,000, center $4,000, right $0 → `held_team() is None`.
  - `test_double_round_same_threshold`: in Double (`helpers.clear_round` then reveal), lead $2,999 → not held; $3,000 → held.
  - `test_margin_not_absolute`: left $0, center −$3,000, right −$4,000 → left held.
  - `test_reopen_after_wrong_rehold`: left leads; center buzzes, judged wrong → reopened; `buzz("left")` == `HELD` at reopen time, `WON` after 1.0 s.
  - `test_only_unlocked_team_not_held`: left leads; center and right both judged wrong → after reopen left is the only unlocked team → `held_team() is None`, left buzz `WON`.
  - `test_undo_correct_reopen_reevaluates`: center buzzes + Correct puts center in the lead by ≥ threshold; undo → reopen; held team computed from restored scores (left held if it leads, center locked).
  - `test_not_on_daily_double_or_tiebreaker`: DD open → no `held_team` on `cur`; tiebreaker buzz path unaffected.
  - `test_restore_restarts_hold`: mid-hold snapshot (`engine.state.to_dict()`), restore into a new engine on the same scheduler (as other restore tests do) → `hold_deadline() == sched.now() + 1.0`.
  - `test_reading_early_buzz_still_locks_leader`: leader buzz in `READING` → `EARLY`, lockout set.
- [ ] **Step 2:** Add to `tests/test_settings.py`: defaults include `level_delay == 0` and `level_lead == 3000`; `set_setting("level_lead", 750)` raises `GameError`; `apply({"type":"set_setting","key":"level_lead","value":4000})` works; `apply(... "seconds": 1.5)` for `level_delay` still works; `reset_game` keeps both.
- [ ] **Step 3: Run** `uv run pytest tests/test_courtesy_hold.py tests/test_settings.py -v` → FAIL.
- [ ] **Step 4: Implement** per Interfaces above.
- [ ] **Step 5: Run** `make check` → all pass (existing restore/settings/snapshot tests included).
- [ ] **Step 6: Commit** `Z91-1065: engine courtesy hold + leveling settings`.

### Task 2: Projection + hub

**Files:**
- Modify: `mad_xix/projections.py` (new `_hold(engine)`, added to both public and host views next to `"timer"`), `mad_xix/hub.py` (send-time stamping ~L225, `_buzz_result` ~L407, protocol docstring)
- Test: `tests/test_courtesy_hold.py` (projection cases), `tests/test_server.py` (one WS case)

**Interfaces:**
- Consumes: `GameEngine.hold_deadline()`, `CurrentClue.held_team`, `CurrentClue.hold_seconds`, `BuzzResult.HELD`.
- Produces: projection key `hold: {team, duration, deadline, remaining} | null` (both roles), non-null whenever `hold_deadline()` is not None (not time-gated, so it's stable per `seq`); hub re-stamps `hold.remaining = max(0.0, deadline - now)` on every send, like `timer`. `buzz_result {result: "held", locked_until: null}`.

- [ ] **Step 1: Failing tests:** `test_projection_hold_public_and_host` (both views carry `hold.team == "left"`, `duration == 1.0`; `null` when off, in `READING`, after the winning buzz); WS test in `tests/test_server.py` following the existing buzz test pattern: leader phone buzz → `buzz_result` `result == "held"`, `locked_until is None`.
- [ ] **Step 2: Run** `uv run pytest tests/test_courtesy_hold.py tests/test_server.py -v` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `make check` → pass (incl. projection privacy tests).
- [ ] **Step 5: Commit** `Z91-1065: project courtesy hold; held buzz result`.

### Task 3: Host phone

**Files:**
- Modify: `mad_xix/web/static/host.js` (`SETTINGS` L12, `stepSetting` ~L855, `renderSettingsSheet` ~L867, live-clue rendering where `withHint` secondary actions are built)

**Interfaces:**
- Consumes: `s.settings.level_delay|level_lead`, `s.setting_limits`, `s.hold`.
- Produces: none.

- [ ] **Step 1:** Add `SETTINGS` entries `{ key: "level_delay", label: "Courtesy hold", hint: "Delay for a runaway leader · 0 = off", fmt: "s" }` and `{ key: "level_lead", label: "Hold when ahead by", hint: "Lead over 2nd place", fmt: "$" }`. Format with `fmtSeconds` or `money` per `fmt` (existing entries default to `"s"`); the range hint uses the same formatter. `stepSetting` sends `{ key, value: next }`.
- [ ] **Step 2:** On a live regular clue in `open`, when `s.hold` and its local countdown (`s.hold.remaining` since receipt) > 0, show a muted line "<Team name> on courtesy hold (<duration> s)" in the clue card; it disappears when the countdown hits 0 or `s.hold` is null.
- [ ] **Step 3: Verify:** `make check` passes (theme guard baseline unchanged); `make dev`, mint a host cookie per CLAUDE.md "Local visual checks", Playwright at 390px: steppers show "$3,000" / "0 s", step correctly, persist across reload; with delay 1 s and a leader, the note shows when buzzers open and clears after ~1 s.
- [ ] **Step 4: Commit** `Z91-1065: host settings + courtesy hold note`.

### Task 4: Phone + TV

**Files:**
- Modify: `mad_xix/web/static/play.js` (`open`-phase buzzer render, `buzz_result` switch ~L530), `mad_xix/web/static/board.js` (`podiumTag` ~L497), `mad_xix/web/src/game.css` only if a new buzzer state class is needed

**Interfaces:**
- Consumes: `s.hold {team, duration, remaining}`, `buzz_result` `"held"`.
- Produces: none.

- [ ] **Step 1: play.js:** in `open`, if `s.hold && s.hold.team === myTeam` and the local countdown (from `remaining` at receipt) > 0, render the buzzer as `buzzer("penalty", "Courtesy Hold")` with the existing draining bar sized to `duration` (reuse the early-lockout bar mechanics), no sound; re-render to BUZZ when it reaches 0 (schedule a render at expiry). On `buzz_result` `"held"`: no sound, no lockout, at most re-render (no "Too early!" flash).
- [ ] **Step 2: board.js:** `podiumTag` returns `"Courtesy Hold"` for `s.hold.team` while `s.phase === "open"` and the hold's local countdown > 0, checked before the "Locked out" line; ensure the per-frame loop (or a timeout at expiry) clears the tag when it ends.
- [ ] **Step 3: Verify:** `npx -y es-check@7 es2018 mad_xix/web/static/play.js mad_xix/web/static/board.js` passes; `make check` passes; local run with a board tab, two WS/Playwright phones (leader + other) and the host: leader phone shows "Courtesy Hold" then BUZZ after the delay, taps during it do nothing and don't lock; TV podium pill shows and clears; with `prefers-reduced-motion` nothing breaks.
- [ ] **Step 4: Commit** `Z91-1065: Courtesy Hold on phones and TV`.

### Task 5: Docs + smoke

**Files:**
- Modify: `CLAUDE.md` (Game engine: a "Courtesy Hold" bullet; Timer settings bullet: new keys; WS protocol: `set_setting {key, value|seconds}`, `buzz_result` `held`, projection `hold`; Board/Host sections: the pill and the note), `docs/game-night.md` (one line: how to turn it on), `scripts/smoke_prod.py` (optional: set `level_delay` 0.5, adjust a score to create a leader, assert `held` then `won`, then restore settings and scores via the existing settings-restore path)

- [ ] **Step 1:** Edit docs as listed.
- [ ] **Step 2:** If the smoke step is added, run it against a local one-off server per CLAUDE.md's `make smoke-prod` notes → passes.
- [ ] **Step 3: Commit** `Z91-1065: document courtesy hold`.
