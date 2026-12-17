# z911empire.com + MAD XIX Jeopardy — Design

Date: 2026-12-16 · Owner: Steve · Linear: project **Z911** (P-Z91-15), milestone **MAD XIX Jeopardy**

## Intent

Z911 is Steve's handle (from the AOL screen name "Z911 Empire"). z911empire.com gets:

1. **A landing page** — static, basic, art made separately in ChatGPT around a motif Steve will define.
2. **MAD XIX Jeopardy** at `z911empire.com/mad-xix` — a live, multi-device Jeopardy-style game
   played at Mid-Advent dinner XIX: **Saturday Dec 19, 2026, 5 pm**, at Ant & Amanda's, ~10–12 guests.

The wow factor is (a) the clues Steve writes, (b) everyone playing live on their own phones, and
(c) how faithfully it plays like the real show's format. It's a party gimmick: it runs for about a
week, then the game infrastructure is torn down.

Steve will not read the code; he works through Claude. Clues are authored by Steve in Claude
Desktop and pushed into the game through an MCP connector.

## Hard constraint: timeline

Today is Wed Dec 16. Steve is cooking Wed/Thu and traveling Fri. The game must be deployed, loaded
with clues and rehearsed before Saturday 5 pm. Target: **playable end-to-end, deployed, MCP
connected, by Thursday night Dec 17**; Friday is for clue loading and a rehearsal. Anything not
needed to play Saturday is cut or deferred.

## Goals

- Three views of one live game: **Board** (cast to TV), **Host** (Steve's phone), **Player** (guests' phones).
- Three teams with real-time buzzing, server-run timers, scoring, Daily Doubles, Single → Double → Final Jeopardy.
- Clue authoring through an MCP server Steve connects to Claude Desktop (including voice mode).
- Cheap: pennies for the static site, a couple of dollars for the game week.

## Non-goals (for Saturday)

- In-app clue editor/CMS UI (MCP is the editor). A host-mode editor may come later.
- Images, audio or video inside clues. Text clues only.
- Individual player scoring, accounts for players, player names.
- Multiple simultaneous games / multi-tenant. One live game at a time.
- Anything on the landing page beyond a static page with images.

## Anti-goals (would make it a failure even if it "works")

- Buzzing that feels laggy or unfair, or a buzz race that can tie or flip.
- A server hiccup mid-game that loses the scores or the board.
- Host flow that needs fiddly typing while Steve is performing; host actions must be big one-tap buttons.
- Players able to reach host controls.
- Reproducing the show's trademarked logo, theme song, think music or official artwork. The *format*
  and a classic blue-board/gold-value look are fine; all audio is original or royalty-free.

## Approaches considered

| | Approach | Trade-off | Outcome |
|---|---|---|---|
| A | Serverless: API Gateway WebSockets + Lambda + DynamoDB | ~$0, nothing to babysit; but Lambda can't hold timers, so a client would have to run the clocks; logic is fragmented | Rejected by Steve: architecturally awkward, he wants server-run timers |
| B1 | One always-on Fargate task | No OS to manage; but task IP changes on restart → needs an ALB (~$16/mo) for a stable origin | Rejected: cost and complexity |
| **B2** | **One small EC2 instance (Elastic IP) running a Python app, behind CloudFront** | Simplest code (in-memory game, server timers), ~$2/week; single box, so state is persisted to disk on every change | **Chosen** |
| — | Cloudflare Workers + Durable Objects | Arguably the ideal fit, and DNS is already on Cloudflare | Rejected by Steve: wants it in his own AWS account |

## Architecture

```
Cloudflare DNS (z911empire.com zone; registrar Squarespace)
  z911empire.com, www.z911empire.com ──CNAME (DNS-only, not proxied)──► CloudFront
                                                                          │
CloudFront (ACM cert, us-east-1)                                          │
  default            → S3 bucket: landing page (static)                   │
  /mad-xix*, /ws*, /mcp*, /.well-known/oauth-* → EC2 origin (HTTP :80) ───┘
                                   (WebSocket upgrade passes through CloudFront)

EC2 t4g.micro (Amazon Linux 2023, Elastic IP)
  one Python process (asyncio): HTTP pages + WebSocket game server + MCP endpoint
  SQLite file on the instance's EBS volume: clues + live game state snapshot
```

- **Two CDK stacks** (CDK in Python, `--profile cdk`, us-east-1, account already bootstrapped):
  - `Z911SiteStack` — S3 + CloudFront. Permanent. The ACM cert (`z911empire.com`,
    `*.z911empire.com`) is requested once via the AWS CLI, DNS-validated in Cloudflare, and
    referenced by ARN — the same pattern as Steve-as-a-Service. **Issued 2026-12-16:**
    `arn:aws:acm:us-east-1:493931070652:certificate/a62a0312-183f-4b8a-8722-47fc1f1dc9ec`
    (validation CNAME `_8212166cb589cdc5db1aaea5b406eeec` is in Cloudflare, DNS-only — leave it).
  - `Z911GameStack` — EC2 + Elastic IP + security group + the CloudFront origin/behaviors for the game.
    Torn down after the event (`cdk destroy Z911GameStack`); the landing page keeps working.
  - The builder decides how the CloudFront distribution and the game origin are split between
    stacks (e.g., the game stack adds behaviors, or the distribution lives in one stack with the
    game origin conditional). Requirement: destroying the game leaves the landing page up.
- **Why CloudFront in front of EC2:** TLS with the ACM cert, one hostname for everything, and no
  certificate management on the box. The EC2 security group only admits CloudFront (managed
  prefix list).
- **Instance setup:** user data + code shipped as a CDK asset (or SSM). A systemd unit runs the
  app and restarts it on crash. Deploy = `cdk deploy` (or a small script) that updates the code and
  restarts the service. SSH not required; SSM Session Manager for access.
- **DNS:** Cloudflare, edited by Claude through the Cloudflare dashboard (Chrome) **with Steve's
  OK at each change**. Changes: add ACM validation CNAMEs; replace the 4 Squarespace A records on
  the apex and the `www` CNAME with CNAMEs to CloudFront (Cloudflare flattens the apex), **proxy
  off**. The Squarespace "Coming Soon" page goes away (Steve confirmed 2026-12-16). Leave
  `ayla`, `ayla-mcp`, and the SPF/DKIM/DMARC TXT records alone. `_domainconnect` may stay.
- **Language & libraries:** Python 3.12 for server and CDK. Web pages are plain HTML + vanilla JS
  (no framework, no component library) styled with **Tailwind** (standalone CLI build, no Node
  toolchain required) plus hand CSS where needed. Steve has specific visual ideas; styles must be
  easy to reshape.

## Landing page

Static HTML at `/`. Placeholder until Steve's ChatGPT art arrives: Z911 Empire wordmark text and an
image slot. Lives in the S3 bucket. No link to the game is required (the game URL is shared in person).

## The game

### Routes

- `/mad-xix` — chooser: **Board**, **Host**, **I'm a player**.
- `/mad-xix/board` — TV view. Read-only, no controls. Safe for anyone to open.
- `/mad-xix/host` — host controls. **Protected by Clerk sign-in** (changed 2026-12-16 at Steve's
  request; this replaced the original host PIN). The server runs an OAuth authorization-code +
  PKCE login against Ayla's Clerk instance (`/mad-xix/auth/login` → Clerk → `/mad-xix/auth/callback`)
  and sets an HttpOnly, signed session cookie (`Secure` on https), so it works on z911empire.com
  without Clerk frontend cookies on the domain. Only Clerk user ids in `MAD_XIX_HOST_USERS` get the
  host role: the WebSocket upgrade reads the cookie, and without an allowlisted session a host
  `hello` gets the public view and host commands are rejected. Signing in once per device lasts
  14 days.
- `/mad-xix/play` — pick **Left / Center / Right**, then the player screen. Team choice is
  remembered on the phone (localStorage) and survives reconnects/refresh; a "switch team" link exists.

All views connect to one WebSocket and render from a single authoritative game state the server
broadcasts. Clients reconnect automatically and get the full state on reconnect.

### Teams

Three fixed teams: **Left, Center, Right** (display names editable via MCP; podium order fixed).
Any number of phones per team. Scores are per team, can go negative.

### Content model

- A **game** has: Single Jeopardy round, Double Jeopardy round, Final Jeopardy.
- Single/Double: **6 categories × 5 clues**. Values: Single $200–$1,000, Double $400–$2,000.
- Each clue: `category`, `value`, `clue` (what Steve reads — the "answer"), `response` (the
  correct "question", shown only to the host and revealed on the board after), optional `note`
  for the host (pronunciation, acceptable alternates).
- **Daily Doubles:** 1 in Single, 2 in Double, placed by Steve via MCP (or randomly if unset).
- **Final Jeopardy:** category, clue, response.
- Terminology: Steve may say "question" and "answer" loosely. The data model uses `clue` (read
  aloud) and `response` (what players must say), and the MCP tool descriptions explain both and
  accept either wording.

### Game flow (rules)

1. **Board** shows categories and remaining values; three podiums with team name + score along the bottom.
2. **Control:** the team that last answered correctly picks; at the start, host chooses who starts.
   The host taps the chosen clue on his phone (players shout their pick).
3. **Clue opens:** Board shows the clue full-screen. Host's phone shows clue, correct response, note.
   Players' buzzers are visible but **locked**.
4. Steve reads it, then taps **Open buzzers**. Board shows a "buzzers open" indicator (the show's
   side lights equivalent).
5. **Early buzz** (before open) locks that phone out for 0.25 s — the real show's penalty.
6. **First buzz** after open wins for that team. The server decides by arrival order at the
   server (single process, so no ties). Winner's podium lights up on the Board, winner's phones
   flash/vibrate, everyone else's buzzers lock.
7. **Clocks (server-run):** a **3 s lead-in** (Steve acknowledges the team), then a **10 s answer
   clock** (host-tunable, see the mechanics delta D1), both shown on the Board and Host. Steve can mark right/wrong at any moment; the clock
   expiring does not auto-judge — it just signals time's up (Steve then taps Wrong).
8. **Correct:** team gains the value, gets control, Board reveals the response, back to the board.
9. **Wrong:** team loses the value and is locked out for this clue; buzzers re-open for the other
   teams (Steve taps Open again or it reopens automatically — *builder's call*, default: auto-reopen).
10. **Nobody buzzes within 10 s** (host-tunable buzz window) of buzzers opening (or after the last rebound): clue dies,
    Board reveals the response, control unchanged.
11. **Daily Double:** only the team in control plays. Board shows "DAILY DOUBLE". Steve enters the
    wager on Host (numeric keypad + quick buttons like "True Daily Double"). Max wager = the team's
    score or the round's top value ($1,000 / $2,000), whichever is higher. No buzzing; Steve reads,
    the answer clock runs, Steve marks right/wrong (+/− wager).
12. **Round end:** when the board is cleared (or Steve taps **End round**), move to Double Jeopardy.
    Control in Double starts with the lowest-scoring team (show convention).
13. **Final Jeopardy:** teams with score ≤ $0 sit out.
    a. Board shows the Final category. Each team's phones show a wager entry (0 to their score);
       any member can submit; the latest submission stands until Steve locks wagers.
    b. Steve reveals the clue; a **60 s** (host-tunable) clock runs with original/royalty-free think music.
       Phones show a text box for the team's response; latest submission stands until time's up.
    c. Steve reveals team by team on the Board (lowest score first, show convention): response,
       Steve marks right/wrong, wager shown, score updates. Then a final standings screen.

### Host controls (big buttons, phone-sized)

- Board grid to pick a clue; Open buzzers; Correct / Wrong; Kill clue / Back to board;
  Daily Double wager entry; Next round; Final steps.
- **Manual score adjust** per team (+/− arbitrary amount) and **undo last judgment** — mistakes happen live.
- Choose starting team; reset game (with confirm).
- Connection indicator: how many phones are connected per team.

### Board device

The Board runs in a browser on Steve's **iPad (Safari), mirrored/cast to Anthony's TV** (Steve said
he'd cast, probably from the iPad). Design for a 16:9 landscape TV frame. Because iOS blocks audio
until a tap, the Board opens on a one-time **"Tap to start"** screen that unlocks sound and asks
the iPad to stay awake (Wake Lock API where available). *Claude's call.* That tap is the Board's
only control. Rehearsal on Friday must include casting with sound.

### Sound and look

- Original/royalty-free sound effects: buzz-in, time's up, Daily Double, think-music loop (Board only).
- Classic blue board, gold dollar values, clean white clue text, large type readable across a
  living room on a TV. Styled to be reshaped later to Steve's ChatGPT-made motif.

### Persistence and resilience

- SQLite on the instance: clue content, and a snapshot of live game state written on **every**
  state transition. On process restart, the game resumes from the last snapshot (in-flight timers
  restart from their full duration or are cleared — builder's call).
- Players reconnect automatically; Board/Host rebuild from the broadcast state.

## MCP clue editor

- Endpoint: `https://z911empire.com/mcp` (Streamable HTTP), served by the same Python process,
  reading/writing the same SQLite DB. Python MCP SDK.
- **Auth: Clerk OAuth, reusing the Clerk instance Ayla's MCP uses** (`~/ayla/server/mcp/auth.ts`,
  `clerk-metadata.ts` are the reference: protected-resource metadata at
  `/.well-known/oauth-protected-resource`, Clerk as the authorization server with DCR + PKCE,
  bearer `oauth_token` verification). Only allowlisted Clerk users (`MAD_XIX_HOST_USERS`, the same
  allowlist as the host page; Steve) are allowed: no/invalid token → 401 with `WWW-Authenticate`
  `resource_metadata`, valid but not allowlisted → 403.
- Tools (names indicative): `list_games`, `get_game` (full board incl. responses),
  `set_category` (round, position, title, 5 clues in one call), `update_clue`, `set_daily_doubles`,
  `set_final`, `set_team_names`, `validate_game` (reports empty slots, missing responses, DD
  count), `create_game` / `copy_game` (e.g., a rehearsal game), `set_active_game`.
- Edits to the active game while a game is in progress are allowed but must not disturb live state
  beyond the changed text (e.g., fixing a typo mid-game).
- Steve's workflow: draft in Claude Desktop (chat or artifact), say "upload these", Claude Desktop
  calls the tools. Claude Code can use the same tools.

## Cost and lifecycle

- Landing (S3 + CloudFront): ~$0/month. Stays up.
- Game week: t4g.micro + Elastic IP + small EBS ≈ $2–3. `cdk destroy Z911GameStack` after the event;
  export the final game (clues + scores) to the repo before destroying.

## Linear and the drive-tickets loop

Tickets live under milestone **MAD XIX Jeopardy** in project Z911.

**Pre-authorized by Steve (2026-12-16):** new dependencies (Python packages, Tailwind CLI) and all
look-and-feel/UX calls — build a classic Jeopardy look; a polish pass follows once the first build
exists. Do not stop for these. **DNS:** the cert-validation records were added with Steve on
2026-12-16; the apex/`www` cutover to CloudFront is the one remaining DNS change, approved by Steve
in advance (2026-12-16) as described under Architecture — do it via the Cloudflare dashboard in
Chrome without pausing. No relational migrations beyond the initial SQLite schema.

## Left to the builder

- Python web/WebSocket framework choice (e.g., Starlette/uvicorn), code layout, message protocol.
- Exact CDK stack split for the CloudFront distribution, as long as the game stack is independently destroyable.
- How code gets onto the instance and restarted.
- Visual details within the stated look; sound sourcing within "original or royalty-free".
- Test strategy (game-state machine must be unit-tested: buzz order, lockouts, rebounds, DD
  wager limits, Final eligibility and scoring).
