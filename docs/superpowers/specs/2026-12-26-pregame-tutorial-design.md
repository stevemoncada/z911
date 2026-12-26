# Pregame tutorial (autoplay slideshow on the board)

Status: design, 2026-12-26. Builds on the join QR (Z91-1038).

## Intent

While guests arrive and join on their phones, the TV plays a looping, self-running slideshow that
teaches how MAD XIX plays and how the phone buzzers work, in a 1970s Saturday-morning-cartoon
game-show look. Nobody narrates it: Steve turns it on from the host phone and gets on with hosting.
Every slide carries the join QR, so a late arrival can join from any slide.

## Goals

- Host turns the tutorial on/off from the host phone, same weight as the join QR.
- The board runs the deck on its own timer and loops until turned off or play starts.
- Each slide: big headline + short subline readable from the couch, optional background art, the
  join QR in a corner. Each loop ends on a full-screen join slide.
- Copy that quotes a timer setting reads the live value (lockout, answer clock, Final clock).
- Art is optional per slide (drop into `art/`, deploy); the deck looks finished without it.

## Non-goals

- No host-driven Back/Next, no narration audio, no background music (can come later).
- No practice-buzz slide (needs someone running it; conflicts with autoplay).
- No per-game or MCP-editable slide copy (approach B, deferred).
- Phones don't change: they ignore the tutorial.

## Anti-goals

- Never covers live play or the category reveal.
- Never mentions the Courtesy Hold (Steve: teams shouldn't know).
- Never misstates the rules or a setting (that's why the setting values are live).
- No show branding: original art and copy only (see `docs/assets.md`).

## Approaches

- **A. HTML slides on the board over optional art (picked).** `board.js` owns the deck (copy in code),
  page draws text in Anton with theme colours and `--u` sizing, background per slide from a new
  `art/tut-*` slot via `art.gen.css`. Trade-off: copy changes need a deploy.
- B. Same plus per-game copy editable over MCP. Rejected for now: new content field, validation and
  tools for copy that will be settled once.
- C. Pre-rendered slide images with text baked in. Rejected: ChatGPT misspells text, no live
  settings, any wording edit means regenerating art.

## Design

### Hub (`mad_xix/hub.py`)

- New hub-handled host command `{"type": "show_tutorial", "show": bool}`, added to
  `HUB_HOST_COMMANDS`, mirroring `show_join_qr`: hub memory only (`Hub.tutorial = False`), never
  persisted, untouched by undo/reset/game switch; non-bool `show` → `error`. **Pregame only:**
  showing it is allowed only in `JOIN_QR_PHASES` *and* while `not engine.started` (before the first
  pick), else `error` "the tutorial plays before the game starts"; `broadcast_state` clears it when
  the phase leaves `JOIN_QR_PHASES` or `engine.started` becomes true. A toggle re-sends `state` to
  every greeted connection without bumping `seq`.
- **A category reveal clears both the tutorial and the join QR** (Steve, 2026-12-26): the first
  reveal is when the show starts. `broadcast_state` remembers the last `categories_revealed` it saw
  and clears `tutorial` and `join_qr` whenever it goes up (`reveal_category` or
  `reveal_all_categories`). A count going down (reset, new round) clears nothing. This changes the
  join QR's existing behaviour too: update its hub docstring, `CLAUDE.md` and add a test.
- **Mutually exclusive with the join QR:** turning the tutorial on sets `join_qr = False` and vice
  versa (the tutorial already shows the QR). Turning one off doesn't touch the other.
- Every `state` frame is stamped (in `_view`, beside `join_qr`) with
  `tutorial: null | {"early_lockout": <float>, "answer": <int>, "final": <int>}` — `null` when off,
  else the live values from `engine.state.settings`. These are the only settings the copy quotes;
  they aren't secret. A `set_setting` during the tutorial is an engine transition, so the new value
  arrives with the broadcast. Phones and host ignore the payload beyond the on/off bit.
- Document the command in the protocol docstring at the top of `hub.py` and in `CLAUDE.md`.

### Host (`web/static/host.js`, `web/pages/host.html`)

- Replace the `QR` header chip with a **`PG`** (pregame) chip that opens a small popover (anchored
  under the chip, dismiss on outside tap / Escape) with two toggle rows: **Join QR** and
  **Tutorial**, each showing on/off. Tapping a row sends `show_join_qr` / `show_tutorial` with the
  inverse of the current state and closes the popover.
- Chip is gold (`.qr-on`, renamed or reused) while either is up. The Join QR row follows today's
  rule (disabled outside `JOIN_QR_PHASES` unless on); the Tutorial row is additionally disabled while
  the projection's `teams_locked` is true (in the allowed phases that equals `engine.started`, so
  no new projection field). The chip is disabled only when both rows are. `aria-pressed`/`aria-expanded`
  as appropriate.

### Board (`web/static/board.js`, `web/pages/board.html`, `web/src/game.css`)

- New full-stage overlay `#tutorial` (same layer as `#join-qr`, z 35: above the buzz wash, below Tap
  to start), shown while `state.tutorial` is non-null. Like the rest of the board it sits under the
  start screen (silent, so it doesn't wait for Tap to start).
- When it turns on (null → object, including first render and reconnect) the deck starts at slide 1;
  while on, it advances on a local timer and loops; off → hidden, timer cleared. A new `state` with
  the tutorial still on does not restart it (only the copy's setting values re-render).
- Slide layout (16:9 stage, `--u` units): background art covering the stage (fallback: the join
  QR's slowly spinning sunburst on the theme board colour), a scrim/panel behind the text, headline
  in Anton (`--font-block`), subline in the clue font, progress dots along the bottom, and the
  corner QR: `/mad-xix/join.svg` on a white card ~18% of stage height, bottom-right, with
  `<location.host>/mad-xix/play` under it. The corner QR is absent on the final join slide.
- Transitions: ~0.6 s slide/fade between slides, headline pops in; the Host mascot art can bob
  (CSS) if present. `prefers-reduced-motion`: plain cuts, no spin/bob. No sounds.
- Duration per slide ~8 s (wordier slides up to ~10 s; final join slide ~12 s). Exact values are
  the builder's call; keep them in one table in `board.js`.
- Copy fitted with the existing `fit()` helper.
- Theme rules: colours via `--theme-*` inside the `@supports (color-mix…)` block with literal
  fallbacks; `tests/test_theme_guard.py` must pass (use `/* theme: fixed — why */` for the white QR
  card, as `.join-card` does). ES2018 only (`npx -y es-check@7 es2018`).

### Slide deck (copy; builder may tighten wording, not change the facts)

`{lockout}` = `early_lockout` formatted ("1 second", "1.5 seconds"); `{answer}`, `{final}` = seconds.

| # | id | Headline | Subline |
|---|----|----------|---------|
| 1 | `welcome` | Welcome to MAD XIX! | Three teams. Two rounds. One Final. Grab your phone. |
| 2 | `board` | Pick a clue | Six categories, five clues each. Bigger money, harder clue. Get one right and your team picks next. |
| 3 | `no-question` | No “What is…” needed | Just say the answer. We're not that kind of show. |
| 4 | `daily-double` | Daily Doubles are hiding | They're placed at random. Find one and only your team plays it: wager first, then answer. |
| 5 | `buzzers` | Your phone is your buzzer | Open the player page, pick your team and your name. |
| 6 | `wait` | Wait for the lights! | The buzzers open when the lights on the TV come on. Buzz early and you're locked out for {lockout}. |
| 7 | `anyone` | Anyone can buzz | Everyone on a team has a buzzer. The first phone in wins it for the whole team. |
| 8 | `wrong` | Wrong answers cost you | Right adds the clue's value, wrong takes it away, and the other teams get a shot. You have {answer} seconds to answer. |
| 9 | `final` | Final: one answer per team | Wager, then type your answer together on your phones. You have {final} seconds. |
| 10 | `join` | Scan to join | Pick your team and name. (Full-screen QR + URL; no corner QR.) |

Then loop to 1.

### Art slots (`scripts/build_art.py`, `docs/assets.md`)

- Optional sources `art/tut-<id>.png` for ids 1–9 above, plus `art/tut-stage.png` (an empty set
  used as the background for any slide without its own art, and for the join slide). Cropped with
  `cover()` to 1920×1080 JPG into `mad_xix/web/static/art/tut-<id>.jpg`; `art.gen.css` gets one
  rule per present file, e.g. `html #tutorial .tut-slide[data-slide="wait"] { background: url(…)
  center / cover no-repeat; }` (and `tut-stage` as the `.tut-slide` default). Missing → no rule,
  never requested. Add them to the "game art: …" log list.
- `docs/assets.md`: new "Tutorial slides" section with each slot, the 16:9 note (ChatGPT 1536×1024
  gets its top/bottom trimmed; keep the subject centred and the left ~45% calm for the text panel),
  and the prompts below.

### Visual style + prompts (for `docs/assets.md`)

Style preamble (prepend to every prompt): *1970s Saturday-morning cartoon style, limited animation
look: thick black ink outlines, flat cel-shaded colors, subtle halftone dot texture, retro 70s TV
game-show set with marquee light bulbs and a radiating sunburst backdrop. Palette: deep royal blue
(#060ce9), warm gold (#ffcc00), white, with orange and teal accents. Landscape 3:2. No text, no
letters, no numbers. Original design, no logos, no trademarks, no real TV-show branding, no real
people.*

Mascot "The Host" (original): lanky, big grin, thick mustache, feathered brown hair, powder-blue
leisure suit, oversized gold bow tie, skinny vintage stick microphone. Generate a turnaround sheet
first, then attach it to every slide prompt ("use this exact character").

Per-slot prompts: welcome (host bursting through sparkly curtains, spotlights), board (giant 6-wide
grid of blank glowing blue panels, host presenting), no-question (host tossing a giant question-mark
shape into a wastebasket, winking), daily-double (one panel bursting open in gold confetti, host
delighted), buzzers (three contestants at wood podiums holding phones with a big glowing round
button), wait (contestant frozen mid-tap, sweating, host as traffic cop pointing at two tall unlit
light columns), anyone (teammates lunging at their phones, impact stars, one finger first), wrong
(contestant under a rain cloud, rivals perking up), final (team huddled over phones, host with a
hand to his ear, big retro stopwatch), stage (empty set, no characters, large clear centre). Full
wording lives in `docs/assets.md`.

### Tests

- Hub/server (`tests/test_server.py`, alongside the join QR test): host-only (anon/player/board get
  `error`), bad `show` → `error`, refused outside `JOIN_QR_PHASES`, on → every role's state has
  `tutorial` with the three live values; `set_setting` while on updates them; a pick clears it;
  turning it on clears `join_qr` and vice versa; toggling doesn't bump `seq`; reset/undo/game switch
  leave it; refused once a clue has been picked; `reveal_category` and `reveal_all_categories` each
  clear both the tutorial and the join QR (and the join QR can be re-shown after the reveal).
- Board/host are vanilla JS with no unit harness: verify by a local Playwright run (board at 16:9
  showing slides advancing, corner QR, loop to the join slide, clear on pick; host popover toggles).
- `make check` (theme guard, game-css test) green; es-check on `board.js` and `client.js` if touched.

## Left to the builder

Exact slide timings, transition styling, popover markup, scrim/panel styling, wording polish within
the facts above, class names.
