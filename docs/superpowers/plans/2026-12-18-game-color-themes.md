# Game Color Themes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Per-game color themes (colors only) settable through the MCP clue editor, applied live on every page, with today's look as the untouched default.

**Architecture:** A slot registry (`mad_xix/theme.py`) defines ~12 named color slots with today's hex defaults. `Game.theme` (slot → `#rrggbb`, overrides only) rides in content JSON. The stylesheet reads every color from `--theme-*` custom properties (shades via `color-mix()`); projections carry the overrides; `client.js` sets them on `:root`, and page shells are server-rendered with the active game's overrides.

**Tech Stack:** Python 3.12 / Starlette / MCP Python SDK; Tailwind v4 CSS (`make game-css`); vanilla JS (ES2018 for board/player/client); pytest; Playwright Chromium for the visual guard.

**Spec:** `docs/superpowers/specs/2026-12-18-game-color-themes-design.md`

## Global Constraints

- Colors only. No fonts/art/sounds/text per theme.
- A game with no theme must look visually identical to today (anti-goal: the default look changes at all).
- No DB schema migration; old content JSON without `theme` loads as `{}`.
- Hex values are `#rrggbb` (lowercase on save); unknown slot names are an error.
- Board/player/client JS stays ES2018 (`npx -y es-check@7 es2018 <file>`).
- Branch per ticket `z91-<n>-<label>`; no `Co-Authored-By` trailer. Don't touch `mad_xix/web/static/audio/` or `exports/`.
- `make check` green at every commit.

## Review Focus

- A slot set back to blank / `reset: true` must restore today's exact color on screen, live (the `:root` property is removed, not left stale).
- Switching active game (host Settings or MCP) must swap the palette live, including back to a game with no theme.
- Mixed-case or 3-digit hex (`#FFF`, `#AbCdEf`) from Claude: normalize `#AbCdEf` → `#abcdef`; reject `#fff` with a clear message (accept only 6-digit).
- Page load before the first WS state (and the chooser page, which opens no socket) must already show the active game's colors (server-rendered `<style>`).
- A themed color used for text on a themed background: no contrast enforcement, but `get_theme_spec` descriptions must say which slots pair (e.g. `text` on `board`) so Claude picks readable combos.

---

### Task 1: Slot registry + content field + validation

**Files:**
- Create: `mad_xix/theme.py`
- Modify: `mad_xix/content.py` (`Game` dataclass, `to_dict`/`from_dict`)
- Test: `tests/test_theme.py`

**Interfaces:**
- Produces: `THEME_SLOTS: dict[str, ThemeSlot]` (ordered), `ThemeSlot(name: str, default: str, paints: str)`; `normalize_theme(colors: object) -> dict[str, str]` (raises `ContentError`); `apply_theme(game: Game, colors: Mapping[str, str], reset: bool = False) -> None` (merge; `""` deletes a slot); `effective_palette(theme: Mapping[str, str]) -> dict[str, str]`; `theme_css(theme: Mapping[str, str]) -> str` (returns `:root{--theme-<slot>:#hex;...}` for overrides only, `""` when empty). `Game.theme: dict[str, str]`.

Slots (names fixed; defaults = today's tokens; builder may add up to ~4 more if a visible color can't be derived): `board` #060ce9, `board_deep` #01018a, `accent` #ffcc00, `ink` #05051f, `text` #ffffff, `control` #7fe3ff, `team_left` #ff6a13, `team_center` #12b76a, `team_right` #b44dff, `right` (today's correct green), `wrong` (today's wrong/time's-up red). `paints` text names where it shows and what it pairs with.

- [ ] **Step 1: Failing tests** — `test_default_game_has_empty_theme`, `test_theme_round_trips_through_json` (`Game.from_dict(g.to_dict()).theme == {"accent": "#c8102e"}`), `test_old_json_without_theme_loads_empty`, `test_normalize_lowercases_and_rejects` (`{"accent": "#AbCdEf"}` → `{"accent": "#abcdef"}`; `{"accent": "#fff"}`, `{"nope": "#000000"}`, `{"accent": "red"}` raise `ContentError`), `test_apply_theme_merge_blank_and_reset`, `test_theme_css` (`theme_css({"accent": "#123456"}) == ":root{--theme-accent:#123456}"`, `theme_css({}) == ""`).
- [ ] **Step 2:** `uv run pytest tests/test_theme.py -v` → FAIL (import error).
- [ ] **Step 3:** Implement `mad_xix/theme.py` and the `Game.theme` field (`from_dict`: `normalize_theme(d.get("theme") or {})`). Add `mad_xix/theme.py` to mypy files if the list is explicit.
- [ ] **Step 4:** `uv run pytest tests/test_theme.py -v` → PASS; `make check` green.
- [ ] **Step 5:** Commit `Z91-1043: theme slot registry + Game.theme`.

### Task 2: MCP tools + projections + export

**Files:**
- Modify: `mad_xix/editor.py`, `mad_xix/projections.py`, `mad_xix/export.py` (only if it doesn't already dump full content)
- Test: `tests/test_editor.py`, `tests/test_projections.py` (or the existing projection test file)

**Interfaces:**
- Consumes: Task 1 functions.
- Produces: MCP tools `get_theme_spec() -> {"slots": [{"name", "default", "paints"}]}`, `get_theme(game=None) -> {"game_id", "theme": overrides, "palette": effective}`, `set_theme(game=None, colors: dict[str,str] = {}, reset: bool = False) -> {"ok", "game_id", "theme"}`. Projection key `theme` (overrides dict) in both `public` and `host`.

- [ ] **Step 1: Failing tests** — `test_get_theme_spec_lists_all_slots` (names == `list(THEME_SLOTS)`), `test_set_theme_active_game_broadcasts_and_keeps_live_state` (scores unchanged, `seq` bumps, projection `theme == {"accent": "#c8102e"}`), `test_set_theme_blank_and_reset`, `test_set_theme_rejects_bad_hex` (tool error, nothing saved), `test_get_game_and_copy_game_include_theme`, `test_public_projection_has_theme` (empty dict by default).
- [ ] **Step 2:** Run them → FAIL.
- [ ] **Step 3:** Implement following the `set_team_names` tool pattern (`store.update_game`, then `active.reload_content()` when it's the active game). Tool descriptions: themes are per game, colors only, `#rrggbb`, list the slots and which pair for contrast; point to `get_theme_spec`.
- [ ] **Step 4:** Tests PASS; `make check` green.
- [ ] **Step 5:** Commit `Z91-1043: MCP theme tools; projections carry theme`.

### Task 3: Stylesheet on theme slots (default look unchanged)

**Files:**
- Modify: `mad_xix/web/src/game.css` (and `site`-independent; game only)
- Create: `/tmp/claude-1000/s/165933688388/scratchpad/theme_guard.py` (scratch, not in repo)

**Interfaces:**
- Consumes: slot names from Task 1 (`--theme-<slot>` custom properties).
- Produces: every color in `game.css` resolves from `--theme-*` (directly or via `color-mix()`); `@theme` tokens (`--color-jeopardy-*`, `--color-team-*`, `--color-control`) defined as `var(--theme-<slot>, <today's hex>)` so Tailwind utilities used in HTML follow the theme too.

- [ ] **Step 1: Baseline screenshots BEFORE editing CSS** — the guard script starts a one-off server (port 8919, temp DB loaded with `python -m mad_xix.rehearsal`, host cookie minted per CLAUDE.md "Local visual checks") and captures: board grid, clue screen, buzz wash mid-animation (pause/finish CSS animations deterministically, e.g. `animation-play-state` or wait to end), answering band, wrong/time's-up state, Final reveal + standings, tiebreaker outcome, join QR, phone pick screen + buzzer states (idle/open/won/locked), host main + Settings/Scores sheets. Save to `shots/theme/before/`.
- [ ] **Step 2:** Refactor `game.css`: map the ~100 hex values to slots; derived shades via `color-mix(in srgb, var(--theme-x) N%, <black|white|transparent>)`; where a derivation can't hit today's hex closely, add a slot (cap ~16 total) rather than drift. `make game-css`.
- [ ] **Step 3:** Re-run guard → `shots/theme/after/`; pixel-diff each pair (Pillow `ImageChops.difference`, fail if any pixel channel differs by > 6 or more than 0.5% of pixels differ). Expected: all PASS. Fix and repeat until clean.
- [ ] **Step 4:** `make check` green.
- [ ] **Step 5:** Commit `Z91-1043: stylesheet colors come from theme slots (default unchanged)`.

### Task 4: Live delivery + server-rendered initial colors + docs

**Files:**
- Modify: `mad_xix/web/static/client.js`, `mad_xix/server.py` (`_page` / `versioned_page`), `CLAUDE.md`, `docs/game-night.md`
- Test: `tests/test_server.py`

**Interfaces:**
- Consumes: `theme_css()` (Task 1), projection `theme` (Task 2), `--theme-*` (Task 3).
- Produces: `client.js` applies `state.theme` on every state: set `--theme-<slot>` on `document.documentElement.style` for each override, remove previously-set slots no longer present. Page shells include `<style id="theme">…</style>` (from the active game's theme) in `<head>`.

- [ ] **Step 1: Failing tests** — `test_page_shell_renders_active_theme` (after `set_theme(accent=#c8102e)`, `GET /mad-xix/board` contains `--theme-accent:#c8102e`; with no theme, the `<style id="theme">` is empty), same for `/mad-xix/play` and `/mad-xix`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement (read `app.state.active` game theme per request; keep `Cache-Control: no-cache`). `client.js` ES2018.
- [ ] **Step 4:** Tests PASS; es-check es2018 on `client.js`; `make check` green.
- [ ] **Step 5: Live check** — guard script variant: set a sample "Mid-Advent" theme via the MCP tool code path (e.g. deep green `board`, cranberry `accent`/`wrong`, cream `text`, gold `control`) on the temp DB's active game while board + phone + host are open → screenshot recolor without reload; then `set_theme(reset=True)` → screenshots match `before/` (same diff rule). Save to `shots/theme/mid-advent/`.
- [ ] **Step 6:** Docs: CLAUDE.md (content `theme`, MCP tools list, projection key, Board/Host notes, ES2018 note unchanged), game-night.md (how to ask Claude for a theme; `set_theme reset` to go back).
- [ ] **Step 7:** Commit `Z91-1043: themes apply live + server-rendered; docs`.
