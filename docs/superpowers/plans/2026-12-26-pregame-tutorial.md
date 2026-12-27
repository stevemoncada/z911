# Pregame Tutorial Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A host-toggled, self-running 4-slide tutorial on the board (with a corner join QR), plus a PG popover on the host replacing the QR chip; a category reveal clears both the tutorial and the join QR.

**Architecture:** Hub-memory flag like `join_qr` (`Hub.tutorial`), stamped into every `state` frame as `tutorial: null | {early_lockout}`. `board.js` owns the deck and its timer; art is optional per slide via `art.gen.css`. Host gets a popover with two toggles.

**Tech Stack:** Python 3.12 / Starlette hub (pytest), vanilla ES2018 JS, Tailwind v4 CSS, Pillow art build.

**Spec:** `docs/superpowers/specs/2026-12-26-pregame-tutorial-design.md` (Linear Z91-1068, branch `z91-1068-pregame-tutorial`).

## Global Constraints

- `board.js`, `client.js` stay ES2018: `npx -y es-check@7 es2018 mad_xix/web/static/board.js`.
- Themed colours only inside `@supports (color: color-mix(in srgb, red, red))` with literal fallbacks; non-grey literal needs an override or `/* theme: fixed — why */`; `tests/test_theme_guard.py` + `tests/test_game_css.py` pass. No new Tailwind palette classes / quoted hex in pages/JS.
- Tutorial is pregame only: allowed in `JOIN_QR_PHASES` and `not engine.started`.
- Copy never mentions the Courtesy Hold. Slide copy exactly per spec table (builder may tighten wording, not facts).
- Commits: no push until the final task; commit messages end with the session's attribution lines.
- `make check` green at the end of every task.

## Review Focus

1. Tutorial on, host taps **Reveal next** → board must leave the tutorial *before* the reveal camera runs (test: reveal clears `tutorial`; Playwright: grid visible on reveal).
2. Board reconnect / reload while the tutorial is on → deck restarts at slide 1, no stuck timer (board JS: start on null→object incl. first render; clear interval on off).
3. `set_setting early_lockout 1.5` while on → slide 3 reads "1.5 seconds" without restarting the deck (test: stamped value updates; Playwright check).
4. Join QR shown, then tutorial turned on (and vice versa) → only one overlay ever visible (test: mutual exclusion).
5. `reset_game` after a clue was picked → tutorial allowed again (test: after reset, `show_tutorial` succeeds).

---

### Task 1: Hub — `show_tutorial`, reveal clears overlays

**Files:**
- Modify: `mad_xix/hub.py` (protocol docstring near line 21, `HUB_HOST_COMMANDS` line 139, `__init__` ~195, `broadcast_state` ~203, `_view` ~228, command dispatch ~315, new `_show_tutorial` beside `_show_join_qr` ~353)
- Modify: `tests/test_server.py` (`_join_qr` ~756: the "Category reveals keep it up" block now asserts the reveal clears it; new `_tutorial` test after it)
- Modify: `CLAUDE.md` (WS protocol `show_join_qr` paragraph; add `show_tutorial`; Board/Host bullets added in Tasks 2–3)

**Interfaces:**
- Produces: WS host command `{"type": "show_tutorial", "show": bool}`; every `state.state` has `tutorial: null | {"early_lockout": float}` (plus existing `join_qr`). Errors: `"show must be true or false"`, `"the tutorial plays before the game starts"`.

- [ ] **Step 1: Update `_join_qr` test**: replace the "Category reveals keep it up" block: after `reveal_all_categories`, `await board.state(lambda s: s["join_qr"] is False and s["board"]["categories"][5]["title"] is not None)`; then re-show (`show_join_qr True` succeeds in board phase), `set_control`, assert `hub.join_qr is True`, pick → `join_qr False` as before.
- [ ] **Step 2: Write `test_host_toggles_tutorial`** (`_tutorial`, same fixtures as `_join_qr`, demo game starts with titles hidden — check `game_server` fixture; if it starts revealed, `reset_game` first). Assertions:
  - off by default: `(await board.state())["tutorial"] is None`.
  - anon → `"sign in as the host first"`; player/board → `"that's a host action"`; `show` in `("yes", 1, None)` → `"show must be true or false"`.
  - on: board/host/left states have `tutorial == {"early_lockout": 1.0}`; `engine.state.seq` unchanged; `"tutorial" not in json.dumps(engine.snapshot())`.
  - `set_setting {"key": "early_lockout", "value": 1.5}` → board state `tutorial == {"early_lockout": 1.5}`.
  - exclusivity: `show_join_qr True` → state `join_qr True, tutorial None`; `show_tutorial True` → `join_qr False, tutorial` set.
  - `reveal_category` → `tutorial None` (and `join_qr` False); show again (still before pick) works; `reveal_all_categories` → cleared again.
  - show again, `set_control left`, `pick_clue 0 0` → `tutorial None`; `show_tutorial True` while reading → `"the tutorial plays before the game starts"`; `cancel_clue` → board phase, but a cell is played? (cancel of the very first pick un-starts the game per CLAUDE.md: then show succeeds). Then pick + judge/`kill_clue` + `back_to_board` so `engine.started` stays true → `show_tutorial True` errors with the pregame message; `reset_game` → `show_tutorial True` succeeds.
  - `show False` → `tutorial None`; `await host.alive()`.
- [ ] **Step 3: Run** `uv run pytest tests/test_server.py -k "join_qr or tutorial" -v` → both FAIL.
- [ ] **Step 4: Implement in `hub.py`:**
  - `"show_tutorial"` in `HUB_HOST_COMMANDS`; `self.tutorial = False`; `self._revealed_seen: int | None = None`.
  - `_show_tutorial(msg)`: bool check; `show and (phase not in JOIN_QR_PHASES or engine.started)` → `GameError("the tutorial plays before the game starts")`; on → also `join_qr = False`; re-send state like `_show_join_qr` when anything changed. `_show_join_qr` on → `tutorial = False`.
  - `broadcast_state`: clear `tutorial` when phase ∉ `JOIN_QR_PHASES` or `engine.started`; read `n = engine.state.categories_revealed`; if `self._revealed_seen is not None and n > self._revealed_seen`: clear both; then `self._revealed_seen = n`.
  - `_view`: `"tutorial": {"early_lockout": engine.state.settings["early_lockout"]} if self.tutorial else None` (settings dict key name per `engine.state.settings`; float).
  - Docstring: add the `show_tutorial` entry and amend `show_join_qr` ("a category reveal also clears it").
- [ ] **Step 5: Run** the two tests → PASS; then `make check` → green.
- [ ] **Step 6: CLAUDE.md**: in WS protocol, amend `show_join_qr` (reveal clears it) and add `show_tutorial` (pregame only, exclusive with QR, `tutorial` stamp).
- [ ] **Step 7: Commit** `Z91-1068: hub show_tutorial; a category reveal clears the join QR + tutorial`.

### Task 2: Board — tutorial deck + art slots

**Files:**
- Modify: `mad_xix/web/pages/board.html` (new `#tutorial` overlay beside `#join-qr` ~115)
- Modify: `mad_xix/web/static/board.js` (`renderTutorial(s)` called next to `renderJoinQr(s)` ~173)
- Modify: `mad_xix/web/src/game.css` (new block after the join QR block ~1440)
- Modify: `scripts/build_art.py` (tutorial slots after splashes ~210; add to `found` list)
- Modify: `docs/assets.md` (new "Tutorial slides" section: 5 slots, 16:9 note, style preamble, mascot, prompts from the spec), `CLAUDE.md` (Board bullet)

**Interfaces:**
- Consumes: `state.tutorial` (Task 1).
- Produces: DOM `#tutorial` (`.tut` overlay, `.on` when shown) containing one `.tut-slide[data-slide=<id>]` per slide, ids `no-question`, `daily-double`, `wait`, `anyone`; art rules target `html #tutorial .tut-slide[data-slide="<id>"]` and `html #tutorial .tut-slide` (stage default).

- [ ] **Step 1: Markup**: `#tutorial.tut` (`aria-hidden`), four `.tut-slide` with `.tut-head` (Anton) / `.tut-sub` (clue font; slide 3 has `<span class="tut-lockout">`), a `.tut-dots` row, and a corner `.tut-qr` card: `<img src="/mad-xix/join.svg">`, "Scan to join", `<span class="tut-url">` (filled with `location.host + "/mad-xix/play"`). Copy from the spec table verbatim.
- [ ] **Step 2: JS** `renderTutorial(s)`: `on = !!s.tutorial`; null→on starts at slide 0 with `setInterval`-free chained `setTimeout` per `TUT_SLIDES = [{id, ms: 9000}, ...]`; on→off clears the timer, hides; while on only updates `.tut-lockout` text (`formatSeconds(x)`: `1 → "1 second"`, else `"1.5 seconds"`). Active slide gets `.active`; dots mirror it; run `fit()` on the active slide's head/sub if they overflow (reuse the existing helper's signature).
- [ ] **Step 3: CSS**: `.tut` same layering/fade as `.join-qr` (z 35, opacity/visibility transition); slide background default = the join sunburst (reuse the `.join-qr::before` look via its own rule; don't change `.join-qr`); text panel on the left ~45% with a dark scrim; headline pop-in; slide crossfade 0.6 s; `.tut-qr` white card bottom-right, height ≈ 18% of stage (`calc(var(--u) * 10)`-ish, keep scannable), `/* theme: fixed — QR needs white */`; `prefers-reduced-motion`: no spin/pop, instant cuts.
- [ ] **Step 4: Art build**: for `id in ("no-question","daily-double","wait","anyone")` source `tut-<id>` → `save_jpg(cover(load(src), (1920,1080)), GAME_ART / "tut-<id>.jpg")` + CSS rule `html #tutorial .tut-slide[data-slide="<id>"] { background: url(...) center / cover no-repeat; }`; `tut-stage` → `html #tutorial .tut-slide { background: ... }` emitted *before* the per-slide rules. Add all five to `found`. Run `uv run python scripts/build_art.py game` → logs "- (CSS/text fallbacks)" or existing art, no errors.
- [ ] **Step 5: Verify** `make game-css && make check`; es-check on `board.js`.
- [ ] **Step 6: Visual check (Playwright, local)**: `make dev` in background (if not already running); board at 1600×900, tap start; turn tutorial on from a WS host (minted `madxix_host` cookie in the scratchpad per CLAUDE.md, or a Python websocket client with that cookie); screenshot each slide (wait ~9 s); `set_setting early_lockout 1.5` → slide 3 text updates; `reveal_category` → overlay hides and grid shows. Save screenshots to the scratchpad.
- [ ] **Step 7: Docs**: `docs/assets.md` section + slot table rows; CLAUDE.md Board bullet ("Tutorial (Z91-1068): …").
- [ ] **Step 8: Commit** `Z91-1068: board tutorial deck + tut-* art slots`.

### Task 3: Host — PG popover

**Files:**
- Modify: `mad_xix/web/pages/host.html` (replace `#qr-toggle` chip line 46 with `#pg-toggle` chip + `#pg-menu` popover holding `#pg-qr`, `#pg-tutorial` rows)
- Modify: `mad_xix/web/static/host.js` (render ~441-444, click handler ~850)
- Modify: `mad_xix/web/src/game.css` (popover styles if host-* classes don't cover it), `CLAUDE.md` (Host bullet: QR chip → PG popover)

**Interfaces:**
- Consumes: `state.join_qr`, `state.tutorial`, `state.teams_locked`, `state.phase`; sends `show_join_qr` / `show_tutorial`.

- [ ] **Step 1: Markup + JS**: chip "PG" (`aria-haspopup="menu"`, `aria-expanded`); gold `.qr-on` while `join_qr || tutorial`. Rows show "Join QR" / "Tutorial" with an On/Off pill. QR row disabled when `!join_qr && !JOIN_QR_PHASES.includes(phase)`; Tutorial row disabled when `!tutorial && (!JOIN_QR_PHASES.includes(phase) || teams_locked)`; chip disabled when both rows are. Tap a row → send inverse, close menu. Outside tap / Escape closes. Re-render keeps the menu open state.
- [ ] **Step 2: Verify** `make check` (theme baseline: no new palette classes) .
- [ ] **Step 3: Playwright** at 390×844 with minted host cookie: open PG, toggle Tutorial → board overlay on (second page); toggle Join QR → tutorial off, QR on; pick a clue → Tutorial row disabled after `back_to_board`. Screenshots to scratchpad.
- [ ] **Step 4: Commit** `Z91-1068: host PG popover (Join QR / Tutorial)`.

### Task 4: Ship

- [ ] **Step 1:** whole-branch review (fresh reviewer) and fix findings.
- [ ] **Step 2:** `git push -u origin z91-1068-pregame-tutorial`; `gh pr create` (body ends with the session PR attribution); `gh pr merge --squash --delete-branch`; `git switch main && git pull`.
- [ ] **Step 3:** `make deploy-game`; then `curl -s https://z911empire.com/mad-xix/healthz` shows the new `build`; `make smoke-prod` (re-seed Demo first if it refuses) → passes.
- [ ] **Step 4:** Linear Z91-1068 → Done with a short comment (what shipped, art slot names).
