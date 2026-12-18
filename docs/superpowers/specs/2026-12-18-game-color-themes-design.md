# Game color themes (design)

Date: 2026-12-18 · Status: awaiting Steve's approval

## Intent

Steve wants to re-skin MAD XIX per occasion, starting with his Mid-Advent Dinner (game night is
2026-12-19), by asking Claude (MCP clue editor) for a new look instead of editing code. Today's
blue-and-gold look is loved and must stay the default.

## Goals

- A theme is a set of **colors only** (fonts, art, sounds, wording are out of scope for now).
- Each game can carry its own theme; omitted colors fall back to today's look.
- MCP tools make it trivial to create one: discover the color slots, set some, read them back.
- Changes show live on the TV, phones and host with no reload; switching games switches the look.

## Non-goals

- Fonts, background art, sounds, text per theme (possible follow-up after game night).
- Named themes shared across games (approach B below; can grow out of this later).
- A theme editor UI on the host phone.

## Anti-goals

- **The default look changes at all.** A game with no theme must render pixel-identical (or
  visually indistinguishable) to today on board, phone and host.
- Anything that risks Saturday's game: no DB schema migration, no change to game flow.

## Approaches considered

- **A. Theme stored on each game (chosen by Steve).** Optional color map in the game's content
  JSON; MCP tools set/read it; colors broadcast with state. No migration, nothing new to manage;
  reuse means copying the game or setting the same colors again.
- B. Standalone named themes referenced by games: reusable, but needs a new table + CRUD tools.
- C. Theme CSS files in the repo: reviewable, but every theme needs a deploy (defeats "trivial via
  MCP").

## Design

- **Color slots** (~12; names and defaults are the builder's to finalize from the stylesheet, this
  is the proposal): `board` (#060ce9, tiles/clue screen), `board_deep` (#01018a, gradients/deep
  backgrounds), `accent` (#ffcc00, dollar values, titles, gold trims), `ink` (#05051f, page
  background/dark text), `text` (#ffffff, category/clue text), `control` (#7fe3ff, team in
  control outline), `team_left` / `team_center` / `team_right` (today's orange/green/purple),
  `right` (correct green), `wrong` (wrong/time's-up red). The builder may add a few more slots if
  a visible color genuinely can't be derived (cap ~16).
- **Stylesheet cleanup:** the ~100 hard-coded hex values in `web/src/game.css` become references
  to these slots; lighter/darker/alpha variants are derived with `color-mix()` from a slot so a
  theme of ~12 values stays coherent. Wherever a derived value would visibly differ from today's
  exact hex in the default theme, keep today's exact value as that slot's default (or a dedicated
  slot) rather than accept drift.
- **Storage:** `Game.theme: dict[str, str]` (slot → `#rrggbb`) in the content JSON; old JSON
  loads with `{}` (= default). Validation: known slot names only, `#rrggbb` hex. Included in
  `get_game`, `copy_game` and `mad_xix.export`.
- **MCP tools:** `get_theme_spec` (every slot: name, what it paints, default hex), `get_theme`
  (`game` default active: the game's overrides + the effective full palette), `set_theme` (`game`,
  `colors: {slot: hex}`; only passed slots change; empty string resets a slot; `reset: true`
  clears all). Descriptions say themes are per game and colors only. Edits to the active game go
  through `active.reload_content()` (live state untouched, broadcast).
- **Delivery:** public and host projections carry `theme` (the overrides); `client.js` applies
  them as CSS custom properties on `:root` on every state (removing ones no longer set). Builder's
  call: also server-render the active game's overrides into the page shell to avoid a flash of the
  default colors on load.
- **Pages covered:** board, player phone, host phone, chooser (whatever uses the shared tokens).

## Verification

- Unit tests: content round-trip + validation, MCP tools, projection carries `theme`.
- Default-look guard: Playwright screenshots of key screens (board grid, clue, buzz wash,
  answering band, Final/standings, join QR, phone buzzer, host) before vs after the refactor with
  no theme → no visible difference (pixel diff, small tolerance).
- A sample "Mid-Advent" theme applied locally → screenshots to Steve; not applied to prod games
  unless he asks.

## Left to the builder

Exact slot list/defaults and which stylesheet colors map to which slot; derivation formulas;
whether to server-render initial overrides; test layout.
