# z911 — z911empire.com + MAD XIX Jeopardy

Linear Info: Team: Z911, Project: Z911 (milestone "MAD XIX Jeopardy")

Spec: `docs/superpowers/specs/2026-12-16-z911empire-and-mad-xix-jeopardy-design.md` — the spec wins on details.

## Layout

- `site/public/` — static landing page (uploaded to S3 as-is). `styles.css` is built, gitignored.
- `site/src/styles.css` — Tailwind v4 input (theme tokens + hand CSS). Built with the standalone CLI (`bin/`, gitignored, auto-downloaded).
- `infra/` — CDK app (Python). `app.py` entry, `z911_infra/site_stack.py` = `Z911SiteStack`. The game-infra ticket adds `Z911GameStack` here.
- `mad_xix/` — the game package: engine, `server.py` (Starlette app), `hub.py` (WebSocket protocol), `web/` (page shells in `pages/`, `static/` served at `/mad-xix/static`, Tailwind input `src/game.css` → built `static/game.css`, gitignored). The MCP editor lands here too. Tests in `tests/` (pytest).
- Python 3.12, managed with `uv` from the root `pyproject.toml` (dependency groups: `dev`, `infra`). Game runtime deps go in `[project].dependencies`.

## Commands

```
make install       # uv sync + download Tailwind CLI
make lint          # ruff check + ruff format --check
make typecheck     # mypy --strict (add new packages to [tool.mypy].files)
make test          # pytest (tests/)
make check         # lint + typecheck + test
make format        # auto-fix
make css           # build site/public/styles.css
make game-css      # build mad_xix/web/static/game.css
make serve         # game server on http://127.0.0.1:8911 (PIN 1234, DB ./mad_xix.db)
make dev           # same, with auto-reload
make seed-demo     # write a full "Demo" game (both rounds + Final, incl. a long clue) into the DB and make it active; restart the server to pick it up
make diff-site     # cdk diff Z911SiteStack
make deploy-site   # build CSS + cdk deploy Z911SiteStack (uploads site/public, invalidates CloudFront)
make site-url      # print stack outputs (distribution id/domain, bucket)
```

AWS: `--profile cdk`, account 493931070652, us-east-1 (bootstrapped). CDK CLI runs via `npx aws-cdk@2` (no global install).

## Z911SiteStack (permanent)

- Private S3 bucket (OAC) → CloudFront distribution, aliases `z911empire.com` + `www.z911empire.com`.
- ACM cert referenced by ARN (not managed by CDK): `arn:aws:acm:us-east-1:493931070652:certificate/a62a0312-183f-4b8a-8722-47fc1f1dc9ec`.
- Site files deploy via `BucketDeployment` (prune + `/*` invalidation) as part of `cdk deploy`.
- DNS is in Cloudflare: apex `@` and `www` are CNAMEs to the distribution domain, **DNS only (proxy off)**. Don't touch `ayla`, `ayla-mcp`, TXT records, the ACM validation CNAME, `_domainconnect`.

## Game origin wiring (for Z911GameStack, ticket Z91-1003)

The CloudFront distribution lives only in `Z911SiteStack`. CloudFormation can't let another stack add behaviors to it, and a cross-stack export would make the site depend on the game. So the link is a **plain string passed at deploy time**, no CFN dependency:

1. `Z911GameStack` must emit a `CfnOutput` with the exact key **`GameOriginDomain`** = the EC2 instance's public DNS name (Elastic IP), serving HTTP on port 80.
2. `make deploy-site` looks up that output (`aws cloudformation describe-stacks --stack-name Z911GameStack`) and passes it as `-c game_origin=<host>`. When set, `SiteStack._add_game_behaviors` adds an HTTP-only origin plus behaviors for `/mad-xix*`, `/ws*`, `/mcp*`, `/.well-known/oauth-*` (all methods, `CachingDisabled`, `AllViewer` origin request policy — WebSocket upgrades pass through).
3. Bring-up: `cdk deploy Z911GameStack` → `make deploy-site`.
4. Teardown: `cdk destroy Z911GameStack` → `make deploy-site` (no output found ⇒ game behaviors removed). The landing page is unaffected throughout; between the two steps game paths just 502.
5. Override manually with `make deploy-site GAME_ORIGIN=<host>` (or `GAME_ORIGIN=` to force none).

Keep the game stack's deploy targets (`deploy-game`, `destroy-game`) chaining `deploy-site` so the two never drift.

## Game engine (`mad_xix/`)

- `content.py` — `Game` (single/double 6x5 `Round`s, `FinalClue`, team names). Clue values are derived from round + row, never stored. `Game.validate()` backs the MCP `validate_game` tool.
- `engine.py` — `GameEngine`, the single authoritative state machine. Drive it with methods or `engine.apply({"type": ..., ...})`; the server must enforce `HOST_COMMANDS` vs `PLAYER_COMMANDS` per connection. Illegal actions raise `GameError` (message is user-safe) and change nothing. `buzz()` returns a `BuzzResult` to send back to that phone. `engine.subscribe(fn)` fires after every transition, including timer-driven ones — broadcast from there.
- `clock.py` — timers go through an injected `Scheduler`: `AsyncioScheduler` in prod, `ManualScheduler.advance()` in tests. Never use real sleeps in engine tests.
- `projections.py` — `engine.projection("host")` / `("public", team=None|team)`. Public views never contain a `response`/`note` before reveal; tests enforce this with `SECRET` markers in fixture content.
- `store.py` — SQLite (`games`, `active_game`, `live_state`; `PRAGMA user_version = 1`). Content is one JSON doc per game; edit with `store.update_game(id, fn)` then `engine.set_content(game)` (live state untouched; bumps `seq`). Boot with `open_active_engine(store, scheduler)` → `ActiveGame` (restores the snapshot, persists on every transition under `active.game_id`). Switch games only via `active.switch(game_id)` so persistence follows; `active.reload_content()` after MCP edits. **Call `open_active_engine` in the server's startup hook** (event loop running) — restore arms timers immediately and `AsyncioScheduler` needs a loop (or pass `loop=` explicitly).
- **Restore policy:** in-flight timers restart from their full duration (5 s buzz window, 3 s lead-in, 15 s answer, 30 s Final); 0.25 s early-buzz lockouts are not persisted.
- Daily Doubles are resolved per round at that round's first pick (authored flags, topped up randomly) and stored in live state, so DD edits after that don't move them.
- Undo of a judgment: still on that clue (or in Final) → restores the exact pre-judgment state; already back on the board → reverses only the score (and control if unchanged since). Manual adjustments made after the judgment are carried forward either way.
- Final: while wagers are open/locked, eligibility and wager caps track live scores (adjust/undo can add or drop a team; wagers are clamped).

## Game server (`mad_xix/server.py`, `mad_xix/hub.py`)

- Starlette on uvicorn, one process. `create_app(Config)` builds it; the lifespan hook opens the store and calls `open_active_engine` and exposes `app.state.store` / `.active` / `.hub`. Mount the MCP endpoint (`/mcp`, `/.well-known/oauth-*`) in `create_app`; after content edits call `active.reload_content()` (the hub broadcasts automatically via `engine.subscribe`).
- Routes: `/mad-xix` (chooser), `/mad-xix/board`, `/mad-xix/host`, `/mad-xix/play`, `/mad-xix/static/*`, `/mad-xix/healthz`, `/mad-xix/teams` (JSON team ids + display names, for the player team picker), `/ws`.
- Env: `MAD_XIX_HOST_PIN` (required; server refuses to start without it), `MAD_XIX_DB` (default `mad_xix.db`), `MAD_XIX_BIND` (default `127.0.0.1`), `MAD_XIX_PORT` (default `8911`). Run with `python -m mad_xix`. Local: `make serve` / `make dev` (override e.g. `make serve MAD_XIX_PORT=9000`).
- **WS protocol** (JSON text frames; full doc in `hub.py`). Client → server: `{"type":"hello","role":"board"}`, `{"type":"hello","role":"host","pin":"…"}`, `{"type":"hello","role":"player","team":"left|center|right","device":"<id ≤64>"}` (first; may be re-sent to switch team; the device id is fixed per connection), `{"type":"auth","pin":"…"}`, `{"type":"leave"}` (back to un-greeted, uncounted), `{"type":"ping"}`, and engine commands `{"type":<HOST_COMMANDS|PLAYER_COMMANDS>, …args, "id"?}`. Players' `team`/`device` always come from their hello. Server → client: `welcome {role, team, authed}`, `state {state: <projection>}` (on hello and every transition; coalesced, newest wins; `server_time`/`timer.remaining` stamped at send time), `devices {teams:{left,center,right}, boards, hosts}` (authed hosts only; distinct device ids per team), `buzz_result {result, locked_until, id?}` (buzzing phone only), `error {message, id?}` (sender only), `pong`.
- Projections: board + un-PINned host → `public`; player → `public` with `team` (own Final wager/response); PIN-verified host → `host`. The PIN is checked per connection (`hmac.compare_digest`); 5 wrong on one socket closes it, 10 wrong across all sockets in 60 s blocks all PIN attempts for 30 s (doubling, max 15 min); no IP-based limits, and uvicorn proxy headers are off; pages keep it in localStorage (`madxix.hostPin`; also `madxix.team`, `madxix.device`). `web/static/client.js` (`MadXix.connect(helloFn, handlers)`) handles reconnect + re-hello.
- Bad input (non-JSON, non-object, >8 KB, unknown types, bad args, wrong role) → `error` to that socket only; unexpected exceptions → `"server error"` and are logged. uvicorn `ws_max_size` is 64 KB.

## Board (`/mad-xix/board`, `web/static/board.js` + `sounds.js`)

- Read-only TV view for the iPad cast to a 16:9 TV. Renders only from the `public` projection; the one-time "Tap to start" screen (unlocks WebAudio, requests a Screen Wake Lock, re-requested on `visibilitychange`, tries fullscreen) is its only control.
- Everything is sized in `--u` (1% of a letterboxed 16:9 stage, see the Board section of `web/src/game.css`); variable-length text (categories, clues, responses, podium names) is auto-fitted by `fit()` in `board.js`.
- Clocks count down locally from `timer.remaining` via `MadXix.timeLeft(state)`. Sounds fire on state transitions (never on the first state after load/reconnect); the Final think loop just follows `phase == final_answering`.
- All sounds are synthesized in `sounds.js`, nothing from the show: provenance in `web/SOUNDS.md` (update it if you add sounds).
- `make seed-demo` (`mad_xix/demo.py`) overwrites the game named "Demo", makes it active and clears its live state. The running server keeps its in-memory game, so restart `make serve`/`make dev` afterwards (re-seeding while the server is already playing Demo can be overwritten by its next snapshot; stop it first).

## Conventions

- Plain HTML + vanilla JS, Tailwind for styling; theme tokens in `site/src/styles.css` `@theme` so the look is easy to reshape.
- Don't commit `bin/`, `site/public/styles.css`, `infra/cdk.out/`.

## drive-tickets exceptions

Project-level overrides for `/drive-tickets` (Steve, 2026-12-16):

- **Trunk is `master`**, not `main`. Land everything on `master`.
- **Claude may start and restart the local dev server** (`make dev`, :8911) as a background task for checks, and may run one-off local servers or scripts against it. Only stop servers Claude started.
- **Claude may seed and reset the local dev DB** (`mad_xix.db`) freely. This is not a migration gate.
- **Claude may deploy:** `make deploy-site`, plus `cdk deploy`/`destroy` of `Z911SiteStack` and `Z911GameStack` with `--profile cdk`. This includes the EC2 game box and the end-to-end smoke tests on production.
- **Claude may edit `z911empire.com` DNS in Cloudflare** (through Claude in Chrome) as the tickets require. Leave `ayla`, `ayla-mcp`, the TXT records and the ACM validation CNAME alone.
- **Claude may install browser and test tooling** (Playwright browsers, the MCP Inspector) without asking.
- **New dependencies and look-and-feel/UX calls** are pre-authorized for the MAD XIX epic (Z91-995).
- Still absolute: never `git push`, no PRs, no `Co-Authored-By` trailer.
