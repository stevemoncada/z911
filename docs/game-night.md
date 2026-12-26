# MAD XIX game night runbook

Everything you need on Friday (rehearsal) and Saturday (the party). Commands run from the repo root
with the `cdk` AWS profile.

## URLs

| Who | URL | Notes |
| --- | --- | --- |
| **Players** (share this one) | https://z911empire.com/mad-xix/play | Type a name (letters/numbers, shown on the TV and host phone when that phone buzzes), pick Left / Center / Right, then a big buzzer. Any number of phones per team. "change name / team" link under the score, until the first clue is picked (then teams are locked until a reset). |
| **Board** (iPad on the TV) | https://z911empire.com/mad-xix/board | Read-only. One "Tap to start". |
| **Host** (your phone) | https://z911empire.com/mad-xix/host | Clerk sign-in, allowlisted account only. |
| Chooser | https://z911empire.com/mad-xix | Links to all three. |
| MCP (Claude Desktop) | https://z911empire.com/mcp | Clue editor connector. |

Tip: tap **QR** in the host phone's header to put a full-screen join QR code (→ `/mad-xix/play`) on the TV while people arrive.

## Host sign-in (Clerk, no PIN)

Host access is your **Clerk account from Ayla** (the "SaaS Apps" production instance). Only Clerk user
ids in the SSM parameter `/z911/game/MAD_XIX_HOST_USERS` get the host controls.

First time on your phone:

1. Open https://z911empire.com/mad-xix/host and tap **Sign in**.
2. Sign in on the Clerk page with the same account you use for Ayla (Google or email, whatever Ayla
   uses).
3. You come back to the host page with the controls. The session lasts 14 days, so do this on
   Friday and it still works on Saturday.

If it says **Not authorized**, you signed in with a different account. Tap Sign out and use the Ayla
account. (The server logs the denied user id: `make game-run CMD='journalctl -u madxix -n 50 --no-pager'`.)
To add a co-host: add their Clerk user id to `MAD_XIX_HOST_USERS` in `./.env`, then
`make game-secrets` and `make game-run CMD='systemctl restart madxix'`.

## Cast the board

1. On the iPad, open https://z911empire.com/mad-xix/board in Safari. Add it to the Home Screen if you
   like: it opens full screen.
2. Start AirPlay **screen mirroring** to the TV (Control Center → Screen Mirroring). The board letterboxes
   to 16:9.
3. Tap **Tap to start**. This turns on sound and asks the iPad to stay awake. If it says keep-awake
   isn't available, set Settings → Display & Brightness → Auto-Lock → **Never**.
4. Turn the iPad volume up. Sound plays through the TV when mirroring.
5. Optional, recommended: **Guided Access** (Settings → Accessibility → Guided Access → on; then
   triple-click the side/top button on the board page). This stops a stray tap or swipe leaving the
   page. Triple-click again and enter the passcode to exit.

If the iPad sleeps or the page reloads, tap to start again. The game state lives on the server, so
nothing is lost.

## Run the game (host phone)

**Join QR.** While people arrive, tap the **QR** chip in the header (it lights gold): the TV shows a big
QR code for the player page, the URL and "Scan to join · pick your team and name". Tap it again to
hide it. It only goes up between clues (board, final standings) and hides itself as soon as a clue is
picked, so it never covers live play. Phones don't show it.

**Category reveal.** Single and Double start with the six category titles hidden on the TV. The
bottom bar says **Reveal next**: each tap flips the next title in, left to right. The phone shows the
title you just revealed and its intro line (the category's own `intro`, set in the Clue Editor), so read
the title, then the intro, then tap again. The next title is shown underneath. **Reveal all** shows
the rest in one tap. Clues can't be picked until all six are up; you can set who picks any time.

The next likely action is always in the bottom bar: choose the starting team, pick a clue, open
buzzers, judge right/wrong, back to the board. Daily Double: enter the wager on the keypad ($5 minimum; "True
Daily Double" bets the max). Rarer actions (cancel pick, End clue, Void clue, end round, change who
picks) are the smaller buttons under the content. **Scores ⋯** has score adjust, undo and reset.

**End clue vs Void clue.** Each has a one-line hint under it. *End clue* = nobody gets it: the TV shows the response, scores
already judged on it stand, control stays. *Void clue…* (asks to confirm) = the clue itself is bad
or was misread: every right/wrong judged on it is reversed (Daily Double too), control goes back to
the team that picked it, the cell stays used, and the TV says "Clue voided" **without** the
response (you still see it). Manual score adjustments are kept. Works while the clue is up and right
after it's revealed. Undo straight after brings the clue back as it was.

**Undo** on a regular clue still on screen: undoing a mistaken **Correct** takes the points back and
reopens the buzzers for the other teams (that team is locked out; if nobody's left, the clue ends
dead). No penalty is deducted, adjust by hand if you want one. Undoing a **Wrong** gives the points
back and puts that team back on the answer clock. Daily Doubles, Final and clues you've moved on
from undo as before.

**Final Jeopardy.** Every team plays. Each team has **one shared wager box** and **one shared
response box**: whatever anyone on the team types shows up live on every teammate's phone (the last
edit wins; a phone that's mid-typing keeps its text and shows "Teammate edited" until it stops).
Wagers are checked on the phone ($0 up to the team's score, or $0 if it's at or below zero); a
missing wager counts as $0 when you lock wagers. Nobody has to press Submit: **whatever the team
has saved when the Final clock runs out is its response**, and the phones lock at 0. The TV and the
other teams only see "wager in" / "answer in" until the reveal. **Teams are locked** from the
game's first pick until **Reset game**: phones hide "change name / team", and a phone trying to
join a different team gets "teams are locked once the game starts" ("teams are locked during
Final" while wagers/answering or the tiebreaker are live). Rejoining its own team (reload,
reconnect) and brand-new phones (late arrivals pick any team) are fine.

**Final reveal** (lowest score first), three taps per team in the bottom bar:
1. **Show response**: the team's response goes up on the TV.
2. **✓ Correct / ✗ Wrong**: the TV shows Right/Wrong. The wager stays hidden and the score doesn't
   move yet, so you can milk it.
3. **Show wager**: the TV shows the wager (+ or −) and the podium score changes. Then the next team.

**Undo** steps back one tap: after step 3 it hides the wager and puts the score back (still ruled);
after step 2 it clears the ruling (response still up). Showing a response (step 1) isn't undone on
its own. After the last team, **Show standings**.

**Tiebreaker.** If two or more teams share the top score in the final standings (even at $0 or
below), the bottom bar shows **Play tiebreaker**. It needs a tiebreaker clue with a clue and a
response (MCP `set_tiebreaker`); without one the button is greyed out and says to add one in the
Clue Editor, which you can do right then: the button wakes up as soon as the clue is saved. There is
one tiebreaker clue per game and it **never changes any score**.
1. **Play tiebreaker**: the TV shows "Tiebreaker!", then the category and who's tied.
2. **Show clue**: the clue goes up; read it. Buzzers are still locked.
3. **Open buzzers**: only the tied teams can buzz. Everyone else's phone says "Tiebreaker: <teams>
   only" and their buzzes are refused.
4. A buzz works like a regular clue: name on the TV, answer clock starts at once.
   **✓ Correct**: that team wins; the TV shows "<Team> wins!" and the response.
   **✗ Wrong**: that team is locked out and the buzzers reopen for the other tied team(s). If nobody
   is left, or nobody buzzes before the buzz window runs out, the TV shows the response and
   **Still tied**: settle it by hand (Scores ⋯ adjust, or call co-champions).
5. **Back to standings**: the standings show the tiebreaker winner (or "still tied").

**Cancel tiebreaker** (before buzzers open) goes back to the standings without using it up.
**End clue (still tied)** ends it with the response shown. There's no Void clue in the tiebreaker
(nothing to reverse). **Undo** works like a regular clue: undoing a Correct reopens the buzzers for
the other tied team(s); undoing a Wrong puts that team back on the answer clock. During the
tiebreaker Undo only touches tiebreaker judgments; undo from the standings afterwards goes back
into it. Teams are locked (no switching) while the tiebreaker is live.

Timers (defaults): 10 s buzz window (no buzz = dead clue), 10 s answer clock starting the moment a
team buzzes in, 60 s Final. A phone that buzzes before the buzzers open is locked out for 1 s.

**Settings** (header chip, beside **Scores ⋯**) tunes the three timers and the early-buzz lockout
with − / + steppers: buzz window 3–30 s, answer 5–60 s (1 s steps), Final 15–180 s (5 s steps),
early-buzz lockout 0.25–3 s (0.25 s steps). **Defaults** puts them back.
**Courtesy hold** (off by default): to level the field, set Settings → **Courtesy hold** above 0 s
and **Hold when ahead by** to the lead (default $3,000). A sole leader that far ahead waits that long
after the buzzers open (phone shows "Courtesy Hold", no penalty for tapping). The TV shows a
"Courtesy Hold" tag on their podium for at least 2.5 s, dimmed once they can buzz.
To see after a game how often the hold blocked a tap and how fast winning buzzes landed (to tune the
delay): `make game-run CMD='journalctl -u madxix --since today --no-pager | grep -E "courtesy hold|buzz won"'`.
A change applies to the next clock started; one already running keeps its time. Settings survive
restarts, Reset and Undo, and carry over when you switch the active game, so tune them on Rehearsal
Friday and MAD XIX plays with them Saturday.

**Team names** sit lower in the same sheet: type the Left / Center / Right names (max 24
characters; blank = the default "Left"/"Center"/"Right") and tap **Save team names**. The TV and
every phone pick them up straight away; scores and the game in progress are untouched. They're saved
into the active game's clues (the same as the Clue Editor's `set_team_names`), so they stay with that
game: switching games brings that game's own names. Under them, **Game** lists every game (see
[Switch the active game](#switch-the-active-game)).

## Reset the game

Host phone → **Scores ⋯** → **Reset game…** → confirm. Scores go to $0 and a fresh Single Jeopardy board
comes back with the category titles hidden again. The clues don't change. Do this after the rehearsal.

## Switch the active game

The server plays one active game at a time. Each game keeps its own scores and progress, so switching
back resumes where it left off.

- **Host phone (preferred, live):** **Settings** → **Game** lists every game; the current one is
  marked **Active**. Tap **Switch** on another and confirm. The board, host and phones switch at
  once; timer settings carry over.
- **Claude Desktop (also live):** ask "set the active game to MAD XIX". It calls
  `set_active_game`, same effect.
- **Fallback (no Claude Desktop):** `make activate-game GAME='MAD XIX'`. It restarts the service
  (phones reconnect on their own in a few seconds). `make activate-game` with no `GAME` lists the games
  (`*` marks the active one).

Games on production now: `MAD XIX` (empty, for the real clues), `Rehearsal` (sample clues), `Demo` (placeholder,
**active**). Reload the Demo game from scratch with `make seed-rehearsal-game`: it has a
tiebreaker and an intro line on every category, so the reveal and a forced tie can be
rehearsed.

## Load the real clues with Claude Desktop

One-time connector setup:

1. Claude Desktop → **Settings → Connectors → Add custom connector**.
2. Name `MAD XIX`, URL `https://z911empire.com/mcp`. Save, then **Connect**.
3. A Clerk sign-in page opens. Sign in with the Ayla account. Any other account gets "forbidden".
4. Check it works: ask "use MAD XIX to run validate_game on Rehearsal". It should say ready, no
   problems, no warnings. (On a game without a tiebreaker you'll see a "tiebreaker: missing"
   warning: it never blocks play, but load one with `set_tiebreaker` before Saturday.)

Example prompt once the clues are drafted:

> Using the MAD XIX connector, load these into the game "MAD XIX" (not the active game). For each
> category, call set_category with the round, category number 1-6, title, and the 5 clues top
> ($200) to bottom. Each clue has `clue` (what I read aloud) and `response` (what players say). Put
> pronunciation or acceptable alternates in `note`. If a category needs an intro line (read aloud
> as its title is revealed, e.g. "each response is one word"), pass it as `intro`, or set it later
> with set_category_intro. Then set_daily_doubles: single = category 3
> $800; double = category 2 $1,200 and category 5 $2,000. Then set_final, set_tiebreaker
> (category, clue, response, optional note: one sudden-death clue, only played if Final ends with a
> tie for first), set_team_names (left/center/right), and finally validate_game and show me any
> problems and warnings.

When it's ready: "set the active game to MAD XIX", then reset from the host phone if needed. To make a
rehearsal copy of the real game: "copy_game MAD XIX as Rehearsal 2". Typos can be fixed mid-game with
`update_clue`; only the text changes.

## Theme the look (colors)

Each game has its own color theme; the default is the classic blue look. With the MAD XIX
connector, just ask for the occasion:

> Give the MAD XIX game a Mid-Advent dinner theme: deep evergreen board, warm gold accents,
> cranberry for wrong answers and the buzzer, cream text.

Claude reads `get_theme_spec`, then calls `set_theme`. It applies live on the board, phones and
host (no reload) and keeps scores and state. Tweak with "make the gold a bit warmer" (only the
named slots change). To go back to the classic look: "reset the MAD XIX theme" (`set_theme` with
`reset: true`). Themes only apply on newer browsers (Safari 16.5+, Chrome 112+; the themed rules need native CSS nesting); an older device
just keeps the classic look. Check the board on the TV before guests arrive.

## Art

Drop images into `art/` using the names and specs in [`docs/assets.md`](assets.md), then
`make deploy-game` (game art) or `make deploy-site` (landing page only).

## Before guests arrive (checklist)

- [ ] `make smoke-prod` passes (about 2 minutes: team rename + settings round trips (both restored), reveal, buzzes, early-buzz lockout, undo, Throw out, a Daily Double,
      the Final and a forced-tie tiebreaker). It plays the active game end to end and resets it, so only run it while
      **Demo** is active. It refuses to run on any other game. **Close every player page (`/mad-xix/play`) first**: it also refuses to run while real phones are connected.
- [ ] Host phone signed in. Board cast, tapped to start, sound on, Guided Access on.
- [ ] Active game is the real one (`make activate-game` lists it), reset to $0.
- [ ] Player link shared (or the join QR up on the TV: **QR** chip on the host phone).

## Afterwards: export and teardown

1. `make export-game`: saves every game (clues, live state, final scores) to `exports/mad-xix-<ts>.json`. The `exports/` folder is gitignored (the repo is public and exports hold every response), so it stays on this machine.
   Commit that file.
2. `make destroy-game`: exports again, detaches the game from CloudFront, then destroys
   `Z911GameStack` (EC2, Elastic IP, VPC). The landing page stays up. `SKIP_EXPORT=1` skips the export.
3. Optional: delete the secrets, which live outside CloudFormation and survive the destroy:
   `aws ssm delete-parameters --profile cdk --region us-east-1 --names /z911/game/CLERK_PUBLISHABLE_KEY /z911/game/CLERK_SECRET_KEY /z911/game/MAD_XIX_OAUTH_CLIENT_ID /z911/game/MAD_XIX_OAUTH_CLIENT_SECRET /z911/game/MAD_XIX_HOST_USERS /z911/game/MAD_XIX_SESSION_SECRET`.

`make deploy-game` brings it all back later, with a fresh, empty DB.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Phone stops updating (Wi-Fi blip, screen locked) | It reconnects and re-joins its team on its own. If it's stuck, reload the page. Team choice is remembered. |
| Phone on the wrong team | "change name / team" under the score, only before the first clue is picked: after that teams are locked until Reset game, so settle teams before the first pick. (A server restart forgets which team each phone was on.) |
| Host page back at the Sign in screen | Session expired or cookie cleared: sign in again. The game itself is unaffected. |
| Wrong judgment | Undo chip in the host header (or Scores ⋯ → Undo). Or adjust a score by hand in Scores ⋯. |
| Bad / misread clue | Void clue… (under the clue): reverses its judgments, control back to the picker, TV hides the response. |
| Nothing loads / 502 | `make game-run CMD='systemctl status madxix --no-pager; journalctl -u madxix -n 100 --no-pager'`, then `make game-run CMD='systemctl restart madxix'`. State is saved on every change, and timers restart from full on restart. |
| Which build is live? A page says "Update ready" | `curl -s https://z911empire.com/mad-xix/healthz` shows `build` (git sha + deploy time) and `client` (fingerprint of the pages/scripts). After a deploy, open pages notice the new `client` on reconnect and show an "Update ready · Refresh" pill (bottom-left): tap it. The build is also faintly at the bottom of the chooser and the host Settings sheet. |
| Need a code fix | Fix, `make check`, `make deploy-game`. A failed health check rolls back to the previous release automatically. |
| Roll back by hand | `make game-run CMD='ls -1 /opt/z911/releases; readlink /opt/z911/current'`, then `make game-run CMD='ln -sfn /opt/z911/releases/<previous> /opt/z911/current && systemctl restart madxix'`. |
| Board silent | Tap to start again (iOS needs a tap to unlock audio). Check the iPad's silent switch and volume. |
