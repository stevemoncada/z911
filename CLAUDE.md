# z911 — z911empire.com + MAD XIX Jeopardy

Linear Info: Team: Z911, Project: Z911 (milestone "MAD XIX Jeopardy")

Spec: `docs/superpowers/specs/2026-12-16-z911empire-and-mad-xix-jeopardy-design.md` — the spec wins on details.

## Layout

- `site/public/` — static landing page (uploaded to S3 as-is). `styles.css` is built, gitignored.
- `site/src/styles.css` — Tailwind v4 input (theme tokens + hand CSS). Built with the standalone CLI (`bin/`, gitignored, auto-downloaded).
- `infra/` — CDK app (Python). `app.py` entry, `z911_infra/site_stack.py` = `Z911SiteStack`, `z911_infra/game_stack.py` = `Z911GameStack`, `z911_infra/game_remote.py` = SSM ops helper (deploy/export/run/secrets), `game/` = instance-side scripts + systemd unit.
- `mad_xix/` — the game package: engine, `server.py` (Starlette app), `hub.py` (WebSocket protocol), `auth.py` (Clerk: host sign-in + MCP bearer tokens), `editor.py` (MCP clue-editor tools), `web/` (page shells in `pages/`, `static/` served at `/mad-xix/static`, Tailwind input `src/game.css` → built `static/game.css`, gitignored). Tests in `tests/` (pytest; `tests/authkit.py` is a fake Clerk).
- `art/` — Steve's source art (names + specs in `docs/assets.md`). `scripts/build_art.py site|game` (run by `make css` / `make game-css`, so by every deploy) crops/resizes it into gitignored outputs (`site/public/{favicon.ico,icon-*.png,apple-touch-icon.png,img/*.jpg}`, `mad_xix/web/static/art/`) and writes `art.gen.css` (gitignored, `@import`ed by both Tailwind inputs) to switch optional art on. Icons + OG images always exist (Pillow-drawn placeholders); optional art is never requested until its file exists.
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
make serve         # game server on http://127.0.0.1:8911 (DB ./mad_xix.db; secrets from ./.env)
make dev           # same, with auto-reload (Python files only: restart after editing .env)
make seed-demo     # write a full "Demo" game (both rounds + Final, incl. a long clue) into the DB and make it active; restart the server to pick it up
make diff-site     # cdk diff Z911SiteStack
make deploy-site   # build CSS + cdk deploy Z911SiteStack (uploads site/public, invalidates CloudFront)
make site-url      # print stack outputs (distribution id/domain, bucket)
make game-secrets  # .env -> SSM /z911/game/* SecureStrings (prod session secret generated once)
make deploy-game   # THE redeploy command: cdk deploy Z911GameStack + push code & restart via SSM + deploy-site
make diff-game     # cdk diff Z911GameStack
make export-game   # save every game (clues + live state/scores) from the instance to exports/<ts>.json
make destroy-game  # export-game, deploy-site with no game origin, then cdk destroy Z911GameStack (SKIP_EXPORT=1 to skip export)
make seed-demo-game # reset the prod DB to a fresh "Demo" game
make seed-rehearsal-game # load the placeholder "Rehearsal" game on prod via the MCP tool code (mad_xix/rehearsal.py), make it active, restart
make activate-game GAME='MAD XIX' # fallback for MCP set_active_game (restarts the service; no GAME = list games)
make smoke-prod    # scripts/smoke_prod.py: play the active Rehearsal game end to end over wss through CloudFront, then reset it (refuses other games)
make game-run CMD='journalctl -u madxix -n 50'   # root shell command on the instance via SSM
make game-url      # GameOriginDomain / InstanceId / ElasticIp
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
4. Teardown (`make destroy-game`): `make deploy-site GAME_ORIGIN=` first (detach), then `cdk destroy Z911GameStack`. Don't destroy first: CloudFront would keep sending session cookies / MCP tokens to the released IP until the site redeploys.
5. Override manually with `make deploy-site GAME_ORIGIN=<host>` (or `GAME_ORIGIN=` to force none).

Keep the game stack's deploy targets (`deploy-game`, `destroy-game`) chaining `deploy-site` so the two never drift.

## Z911GameStack (`infra/z911_infra/game_stack.py`, destroyable)

- EC2 t4g.micro, AL2023 arm64 (AMI pinned in `infra/cdk.context.json` — keep it committed, or a new AMI would replace the instance and its DB), 8 GiB gp3 root, IMDSv2, Elastic IP. The account has **no default VPC**, so the stack owns a tiny VPC (`10.91.0.0/24`, one public subnet in us-east-1a, IGW, no NAT). SG: inbound :80 only from the CloudFront origin-facing prefix list `pl-3b927c52`. No SSH: SSM only (`AmazonSSMManagedInstanceCore`). `GameOriginDomain` = `ec2-<eip-dashed>.compute-1.amazonaws.com`.
- **Code:** `stage_bundle()` copies `mad_xix/` (needs built `game.css`), `pyproject.toml`, `uv.lock`, `.python-version` and `infra/game/` (as `deploy/`) into `infra/build/game-bundle` (gitignored) → CDK asset; its S3 URL is the stack-managed SSM param `/z911/deploy/game-code-url`. `infra/game/bootstrap.sh` (dnf python3.12, uv 0.11.29 → fetch + unzip into `/opt/z911/releases/<ts>` → `deploy/install.sh`) is both the user data and what `make deploy-game` re-runs via SSM Run Command — so code deploys never touch the instance. Editing `bootstrap.sh` changes user data ⇒ stop/start on the next deploy (disk, DB, EIP survive). `install.sh`: `uv sync --frozen --no-default-groups`, installs the unit + `start-madxix`, flips `/opt/z911/current`, restarts, waits for `/mad-xix/healthz`; on failure rolls `current` back to the previous release and exits 1; prunes to 3 releases only after success.
- **Service:** systemd `madxix` (enabled; `Restart=always`, `StartLimitIntervalSec=0`), user `madxix`, binds :80 via `CAP_NET_BIND_SERVICE`. Non-secret env in the unit (`MAD_XIX_DB=/var/lib/madxix/mad_xix.db`, bind `0.0.0.0`, port 80, `MAD_XIX_PUBLIC_URL=https://z911empire.com`). `start-madxix` loads `/z911/game/*` SecureStrings (instance role, decrypted in memory, never on disk) as env, then execs `python -m mad_xix`. Logs: `make game-run CMD='journalctl -u madxix -n 100 --no-pager'`.
- **Secrets** (`make game-secrets`, `infra/z911_infra/game_remote.py`): copies `CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`, `MAD_XIX_OAUTH_CLIENT_ID`, `MAD_XIX_OAUTH_CLIENT_SECRET`, `MAD_XIX_HOST_USERS` from `./.env`; `MAD_XIX_SESSION_SECRET` is prod-only random, generated once (`--rotate-session` to replace). Values never printed. Then restart: `make game-run CMD='systemctl restart madxix'`. These params live outside CloudFormation, so they survive `destroy-game` (delete by hand if wanted).
- **Export / teardown:** `make export-game` runs `python -m mad_xix.export` on the box (all games: content, live state, named scores) and writes `exports/mad-xix-<ts>.json` (commit it). `make destroy-game` = export → `deploy-site GAME_ORIGIN=` (game behaviors removed first, so CloudFront never forwards cookies/tokens to a released, possibly reassigned Elastic IP) → `cdk destroy Z911GameStack`. Landing page stays throughout. Re-create later with `make deploy-game` (fresh, empty DB; re-seed/import via MCP).

## Game engine (`mad_xix/`)

- `content.py` — `Game` (single/double 6x5 `Round`s, `FinalClue`, optional `TiebreakerClue` {category, clue, response, note}, team names). Old game JSON without `tiebreaker` loads it empty. Clue values are derived from round + row, never stored. `Game.validate()` (blocking problems) and `Game.warnings()` (non-blocking: a missing/partial tiebreaker) back the MCP `validate_game` tool. Projections never include the tiebreaker yet (play comes with spec D10); `make_game()` fixtures put `SECRET-TB-*` markers in its response/note.
- `engine.py` — `GameEngine`, the single authoritative state machine. Drive it with methods or `engine.apply({"type": ..., ...})`; the server must enforce `HOST_COMMANDS` vs `PLAYER_COMMANDS` per connection. Illegal actions raise `GameError` (message is user-safe) and change nothing. `buzz()` returns a `BuzzResult` to send back to that phone. `engine.subscribe(fn)` fires after every transition, including timer-driven ones — broadcast from there.
- `clock.py` — timers go through an injected `Scheduler`: `AsyncioScheduler` in prod, `ManualScheduler.advance()` in tests. Never use real sleeps in engine tests.
- `projections.py` — `engine.projection("host")` / `("public", team=None|team)`. Public views never contain a `response`/`note` before reveal; tests enforce this with `SECRET` markers in fixture content.
- `store.py` — SQLite (`games`, `active_game`, `live_state`; `PRAGMA user_version = 1`). Content is one JSON doc per game; edit with `store.update_game(id, fn)` then `engine.set_content(game)` (live state untouched; bumps `seq`). Boot with `open_active_engine(store, scheduler)` → `ActiveGame` (restores the snapshot, persists on every transition under `active.game_id`). Switch games only via `active.switch(game_id)` so persistence follows; `active.reload_content()` after MCP edits. **Call `open_active_engine` in the server's startup hook** (event loop running) — restore arms timers immediately and `AsyncioScheduler` needs a loop (or pass `loop=` explicitly).
- **Timer settings:** buzz window (default 10 s, 3–30), answer (10 s, 5–60), Final (60 s, 15–180), whole seconds, live in `LiveState.settings` (missing → defaults). Host commands `set_setting {key, seconds}` / `reset_settings` (host Settings sheet); a change applies to the next timer started. Settings aren't game state: undo never reverts them, `reset_game` keeps them, `ActiveGame.switch` (MCP `set_active_game`) and `make activate-game` (`store.activate_offline`) copy the outgoing game's settings into the incoming game. The 3 s lead-in and 0.25 s early-buzz lockout are constants.
- **Restore policy:** in-flight timers restart from their full duration (the current setting for buzz window / answer / Final, 3 s lead-in); 0.25 s early-buzz lockouts are not persisted.
- **Category reveal:** Single and Double each open with all six titles hidden. `LiveState.categories_revealed` (0–6) counts titles shown, left to right; host commands `reveal_category` (next one) / `reveal_all_categories` (the rest). `pick_clue` is refused ("reveal the categories first") until all six are shown; `set_control` still works. Resets to 0 on `reset_game`, a fresh/loaded-fresh game and advancing to Double; a snapshot without the field loads as 6 (so a game in progress isn't blanked). Public `board.categories[i].title` is `null` while hidden; host view has every title plus `reveal {revealed, next, next_title, last, last_title, intro}` (`intro` = the last revealed category's row-1 clue `note`; `null` in Final). Test fixture `engine` (conftest) starts fully revealed; `helpers.open_clue`/`clear_round` reveal as needed; `tests/test_reveal.py` covers the reveal.
- Daily Doubles are resolved per round at that round's first pick (authored flags, topped up randomly) and stored in live state, so DD edits after that don't move them.
- Undo of a judgment (D8): on a regular clue that is still current, undoing a **Correct** takes the points back, restores control, adds that team to `locked_teams`, clears the buzz and reopens the buzzers (`open`, fresh buzz window) for the rest; if every team is now locked the clue ends dead. Undoing a **Wrong** restores the state just before it (that team answering, fresh answer clock), discarding whatever followed on the clue. On a Daily Double or in Final (still current) → exact pre-judgment restore; already back on the board → reverses only the score (and control if unchanged since). Manual adjustments made after the judgment are carried forward either way; settings never revert.
- **Throw out** (`throw_out`, host): allowed in `dd_wager`/`reading`/`open`/`answering`/`revealed` (same clue, not already thrown out). Reverses every judgment on that clue (they leave the undo stack), restores `control` to `CurrentClue.control_at_pick` (old snapshots without it: the first removed judgment's `prev_control`, else current control), keeps manual adjustments, the cell stays played, outcome `thrown_out`. The public projection never carries its `response` (nor its `clue`); the host still sees both. It pushes a `kind: "throw_out"` undo record holding the removed judgments: undo while still on that clue restores it exactly (judgments back on the stack); after moving on it re-applies their scores (and control if unchanged since). Kill clue is unchanged (dead, response shown).
- Daily Double wager is `MIN_DD_WAGER` ($5) up to the max; `set_wager` rejects less.
- Final: every team plays, whatever its score (`eligible` is always all three; never a skip to standings). Wager range is `$0..max(0, score)`, so a team at ≤ $0 can only wager $0. While wagers are open/locked, adjust/undo re-clamps wagers to live scores. Old snapshots that dropped a team get it back on load (wagers/locked phases). Reveal order: lowest score first, all three teams.
- Final shared box (D6): each team has ONE wager and ONE response, written live by any teammate's phone (play.js sends debounced ~250 ms + on blur; last write wins; a phone typing within 1.5 s, or focused with unsent text, keeps its local text and shows "Teammate edited"; then adopts the team value). Responses are stored unstripped (the team's own projection gets the raw text during `final_answering` so a trailing space being typed survives the echo; host/others see it stripped) and stripped when the Final clock ends (`_enter_final_reveal`): whatever is saved then is the answer, no Submit. Phones flush unsent text at ~1 s left and disable the box at 0. `final_wager` out of `$0..max(0, score)` is an `error` and isn't saved (phones validate inline and don't send it); `lock_wagers` defaults missing wagers to $0.

## Game server (`mad_xix/server.py`, `mad_xix/hub.py`)

- Starlette on uvicorn, one process. `create_app(Config)` builds it; the lifespan hook opens the store and calls `open_active_engine`, runs the MCP session manager, and exposes `app.state.store` / `.active` / `.hub` / `.auth`. `create_app(..., http_factory=)` injects the outbound httpx client used to talk to Clerk (tests pass `FakeClerk().client`).
- Routes: `/mad-xix` (chooser), `/mad-xix/board`, `/mad-xix/host`, `/mad-xix/play`, `/mad-xix/static/*`, `/mad-xix/healthz`, `/mad-xix/teams` (JSON team ids + display names, for the player team picker), `/mad-xix/auth/{login,callback,logout,me}`, `/ws`, `/mcp`, `/.well-known/oauth-protected-resource[/mcp]`, `/.well-known/oauth-authorization-server` (mirror of Clerk's).
- Env (`config_from_env`; `./.env` is loaded first without overriding real env vars; gitignored, holds the local secrets): required `CLERK_PUBLISHABLE_KEY` + `CLERK_SECRET_KEY` (Ayla's Clerk instance, "SaaS Apps" production, Frontend API `clerk.apps.steveasaservice.com`), `MAD_XIX_OAUTH_CLIENT_ID` + `MAD_XIX_OAUTH_CLIENT_SECRET` (Clerk OAuth application "MAD XIX host sign-in", `oa_3NZvmECxuZZY5e8g8Wjj7elbMcQ`, confidential, consent screen off; redirect URIs `http://127.0.0.1:8911/mad-xix/auth/callback` and `https://z911empire.com/mad-xix/auth/callback`), `MAD_XIX_SESSION_SECRET` (cookie HMAC key; rotating it signs everyone out). Optional: `MAD_XIX_HOST_USERS` (comma-separated Clerk user ids allowed to host **and** to use the MCP tools; empty = nobody, and the denied id is logged so you can copy it in), `MAD_XIX_PUBLIC_URL` (default `http://<bind>:<port>`; prod `https://z911empire.com` — drives the OAuth redirect URI, the MCP resource URL and the cookie `Secure` flag), `MAD_XIX_DB` (default `mad_xix.db`), `MAD_XIX_BIND` (default `127.0.0.1`), `MAD_XIX_PORT` (default `8911`; another local port needs its redirect URI added to the Clerk app). Run with `python -m mad_xix`. Local: `make serve` / `make dev`.
- **Host sign-in (no PIN):** `/mad-xix/auth/login` → Clerk authorize (code + PKCE, server-side, confidential client) → `/mad-xix/auth/callback` exchanges the code, reads `/oauth/userinfo`, and sets `madxix_host`: an HttpOnly, SameSite=Lax, HMAC-signed session cookie (14 days; `Secure` when the public URL is https). Any Clerk user gets a session; only allowlisted ids get the host role (checked on every use, so editing `MAD_XIX_HOST_USERS` + restart revokes). `/mad-xix/auth/me` → `{signed_in, host, user_id, email, name}` for the page. Login opened on another host (www, localhost) first redirects to `MAD_XIX_PUBLIC_URL` so the PKCE cookie lands where Clerk returns. Logout is POST-only and refuses cross-site requests (`Origin`/`Sec-Fetch-Site`). `MAD_XIX_SESSION_SECRET` must be ≥32 bytes. The WS upgrade reads the cookie (and ignores it if the browser's `Origin` host differs from `Host`), so a host `hello` on that socket is authorized; otherwise it gets the public view and `HOST_COMMANDS` fail with "sign in as the host first".
- **WS protocol** (JSON text frames; full doc in `hub.py`). Client → server: `{"type":"hello","role":"board"}`, `{"type":"hello","role":"host"}`, `{"type":"hello","role":"player","team":"left|center|right","device":"<id ≤64>","name":"<player>"}` (first; may be re-sent to switch team or name, except during Final: in `final_wagers`/`final_locked`/`final_answering` a hello naming a different team from the one that connection or device id last joined gets `error` "teams are locked during Final" (hub keeps last team per device in memory; same team or an unseen device is fine; unlocked again from `final_reveal`); the device id is fixed per connection; `name` is required: trimmed + runs of spaces collapsed, then 1-20 ASCII letters/digits with single spaces between words, `content.normalize_player_name`, else `error`), `{"type":"leave"}` (back to un-greeted, uncounted), `{"type":"ping"}`, and engine commands `{"type":<HOST_COMMANDS|PLAYER_COMMANDS>, …args, "id"?}` (host: `set_control`, `reveal_category`, `reveal_all_categories`, `pick_clue`, `cancel_clue`, `set_wager`, `open_buzzers`, `judge`, `kill_clue`, `throw_out`, `back_to_board`, `end_round`, `lock_wagers`, `reveal_final_clue`, `show_final_response`, `show_standings`, `adjust_score`, `undo`, `reset_game`, `set_setting`, `reset_settings`; player: `buzz`, `final_wager {amount: int | null}` (null clears), `final_response {response}` (saved as typed, ≤ `MAX_FINAL_RESPONSE_LEN`; blank clears)). Players' `team`/`device`/`name` always come from their hello; a winning buzz stores the name as `current.buzzed_player` (public + host projections; cleared with `buzzed_team`, None for DDs and old snapshots). Server → client: `welcome {role, team, authed}`, `state {state: <projection>}` (on hello and every transition; coalesced, newest wins; `server_time`/`timer.remaining` stamped at send time), `devices {teams:{left,center,right}, names:{left:[...],...}, boards, hosts}` (authed hosts only; distinct device ids / player names per team), `buzz_result {result, locked_until, id?}` (buzzing phone only), `error {message, id?}` (sender only), `pong`.
- Projections: board + unauthorized host → `public`; player → `public` with `team` (own Final wager/response); allowlisted host → `host`. uvicorn proxy headers are off. Pages keep `madxix.team` / `madxix.name` / `madxix.device` in localStorage (a phone with a valid saved name + team skips the pick screen; "change name / team" goes back to it; hidden during the Final team lock). `web/static/client.js` (`MadXix.connect(helloFn, handlers)`) handles reconnect + re-hello.
- Bad input (non-JSON, non-object, >8 KB, unknown types, bad args, wrong role) → `error` to that socket only; unexpected exceptions → `"server error"` and are logged. uvicorn `ws_max_size` is 64 KB.

## MCP clue editor (`/mcp`, `mad_xix/editor.py`)

- URL: `https://z911empire.com/mcp` (local `http://127.0.0.1:8911/mcp`). Streamable HTTP via the official Python SDK (`mcp` 2.x, `MCPServer`), stateless + JSON responses, mounted in `create_app` behind `auth.McpAuth`.
- Tools: `list_games`, `get_game`, `create_game`, `copy_game`, `set_active_game`, `set_category` (round + category 1-6 + title + exactly 5 clues; omitted `daily_double` keeps the slot's flag), `update_clue` (row 1-5 or dollar `value`; only passed fields change), `set_daily_doubles` (replaces the round's flags; ≤1 single / ≤2 double), `set_final`, `set_tiebreaker` (category/clue/response/note; only passed fields change), `set_team_names`, `validate_game` (`ready` + `problems`, plus a separate `warnings` list that never affects `ready`, e.g. "tiebreaker: missing (warning: only needed if Final ends in a tie)"). `get_game`, `copy_game` and `mad_xix.export` include the tiebreaker. `game` (id or name) defaults to the active game. Descriptions spell out `clue` (read aloud; casually "question") vs `response` (players say; casually "answer"). Tools are async (run on the event loop); edits to the active game call `active.reload_content()` → live state untouched, hub broadcasts.
- Auth: 401 + `WWW-Authenticate: Bearer resource_metadata="<public>/.well-known/oauth-protected-resource"` → metadata names Clerk as the authorization server → clients use Clerk's DCR + PKCE. Tokens: JWT (`typ: at+jwt`) checked against Clerk's JWKS, opaque via Backend API `POST /v1/oauth_applications/access_tokens/verify`; positive and negative results cached 60 s. Only `oat_`-prefixed opaque tokens are ever sent to Clerk (Ayla's prod key), capped at 30 verify calls/min and 4 in flight. Tokens issued to the host sign-in app are refused; residual risk: Clerk doesn't bind tokens to a resource, so the allowlisted user's tokens for other clients on the instance (e.g. Ayla's connector) also work here. Valid but not in `MAD_XIX_HOST_USERS` → 403 (not 401, which would loop clients through OAuth).
- Claude Desktop: Settings → Connectors → **Add custom connector** → URL `https://z911empire.com/mcp` (sign in with the Ayla Clerk account when prompted).
- Local testing: `npx @modelcontextprotocol/inspector --cli <url>/mcp --transport http --header "Authorization: Bearer <token>" --method tools/list`; against a throwaway server built with `tests.authkit.FakeClerk` you can mint tokens (`fake.jwt_token()`).

## Board (`/mad-xix/board`, `web/static/board.js` + `sounds.js`)

- Read-only TV view for the iPad cast to a 16:9 TV. Renders only from the `public` projection; the one-time "Tap to start" screen (unlocks WebAudio, requests a Screen Wake Lock, re-requested on `visibilitychange`, tries fullscreen) is its only control.
- Category titles hidden by the reveal (`title: null`) render as blank header tiles; a title going null → text flips in (`.cell-cat.cat-in`, 0.7 s, no sound; never on first render/reconnect).
- Everything is sized in `--u` (1% of a letterboxed 16:9 stage, see the Board section of `web/src/game.css`); variable-length text (categories, clues, responses, podium names) is auto-fitted by `fit()` in `board.js`.
- Clocks count down locally from `timer.remaining` via `MadXix.timeLeft(state)`. Sounds fire on state transitions (never on the first state after load/reconnect); the Final think loop just follows `phase == final_answering`.
- All sounds are synthesized in `sounds.js`, nothing from the show: provenance in `web/SOUNDS.md` (update it if you add sounds).
- `make seed-demo` (`mad_xix/demo.py`) overwrites the game named "Demo" (a few row-1 clues carry category intro notes), makes it active and clears its live state (so it starts with titles hidden). The running server keeps its in-memory game, so restart `make serve`/`make dev` afterwards (re-seeding while the server is already playing Demo can be overwritten by its next snapshot; stop it first).

## Host (`/mad-xix/host`, `web/static/host.js`)

- Phone controls for ~390px, one-handed. Gate from `/mad-xix/auth/me`: signed out → "Sign in" (Clerk), signed in but not allowlisted → "Not authorized" + Sign out, host → host WS. A `welcome` with `authed: false` mid-game drops back to the sign-in gate.
- Renders only from the `host` projection (incl. `settings` + `setting_limits`) + `devices`. The next likely action sits in the fixed bottom bar; rarer actions (cancel pick, kill clue, throw out, end round, change who picks) are smaller buttons under the content; "Throw out…" sits right after "Kill clue" on every live clue and on a revealed one. Score adjust, undo and reset live in the "Scores" sheet (Undo is also a header chip whenever `can_undo`); timer lengths in the "Settings" sheet beside it.
- Category reveal (board phase while `reveal.next != null`): bottom bar "Reveal next"; "Reveal all" and "Set who picks" underneath; a card shows the title just revealed + its intro line (`reveal.intro`) and the next title. The card stays up until the round's first pick so the sixth intro can be read.
- Destructive/skip steps (reset game, end round, throw out, lock Final wagers with teams missing) use the in-page confirm, never `confirm()`. The DD keypad blocks wagers under $5 or over `current.max_wager`; "True Daily Double" sends the max in one tap.
- Local visual checks: you can't sign in via Clerk headlessly, so mint a `madxix_host` cookie with `auth.sign(MAD_XIX_SESSION_SECRET, {sub: <allowlisted id>, exp: ...}, purpose="session")` into a scratch file (never the repo) and drive the page with Playwright; players can be plain WebSockets.

## Game night

Runbook: `docs/game-night.md` (URLs, host sign-in, casting, reset, switching games, loading clues, export/teardown, troubleshooting).

## Conventions

- Plain HTML + vanilla JS, Tailwind for styling; theme tokens in `site/src/styles.css` `@theme` so the look is easy to reshape.
- Don't commit `bin/`, `site/public/styles.css`, `infra/cdk.out/`.

## drive-tickets exceptions

Project-level overrides for `/drive-tickets` (Steve, 2026-12-16):

- **Claude may start and restart the local dev server** (`make dev`, :8911) as a background task for checks, and may run one-off local servers or scripts against it. Only stop servers Claude started.
- **Claude may seed and reset the local dev DB** (`mad_xix.db`) freely. This is not a migration gate.
- **Claude may deploy:** `make deploy-site`, plus `cdk deploy`/`destroy` of `Z911SiteStack` and `Z911GameStack` with `--profile cdk`. This includes the EC2 game box and the end-to-end smoke tests on production.
- **Claude may edit `z911empire.com` DNS in Cloudflare** (through Claude in Chrome) as the tickets require. Leave `ayla`, `ayla-mcp`, the TXT records and the ACM validation CNAME alone.
- **Claude may install browser and test tooling** (Playwright browsers, the MCP Inspector) without asking.
- **New dependencies and look-and-feel/UX calls** are pre-authorized for the MAD XIX epic (Z91-995).
- Still absolute: never `git push`, no PRs, no `Co-Authored-By` trailer.
