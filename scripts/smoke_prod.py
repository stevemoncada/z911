"""End-to-end smoke test of MAD XIX on production: plays the Demo game over real wss.

    make smoke-prod                                   # against https://z911empire.com
    uv run python scripts/smoke_prod.py --base https://z911empire.com

Simulated clients through CloudFront: one host, one board, players on all three teams (two
phones on the left). It refuses to run unless the active game is the "Demo" game loaded by
``make seed-rehearsal-game`` (it resets that game at the start and again at the end).

Host auth: a ``madxix_host`` session cookie is minted locally from the production
``MAD_XIX_SESSION_SECRET`` (SSM SecureString, read into memory with the ``cdk`` AWS profile, never
printed or written) for the first allowlisted ``MAD_XIX_HOST_USERS`` id; 10-minute expiry.

Covered: HTTP pages + healthz + the board's Anton font, host sign-in state, MCP 401 +
protected-resource metadata, host team names (``set_team_names``: rename shows on the TV and
``/mad-xix/teams``, then the Demo names are restored), host settings (``set_setting
early_lockout`` 0.5 s, ``reset_settings``, then the original settings are restored), category
reveal (titles hidden, pick refused, one by one with intro lines; Reveal all in Double), buzz race
(exactly one winner, buzzer's name on the TV, straight to the answer clock: no lead-in), early-buzz
lockout (``locked_until`` = the ``early_lockout`` setting, 1 s by default; a second early buzz
re-arms it), wrong answer (the board sees ``locked_teams`` grow: its wrong-sound cue) + rebound
(team lockout), dead clue (buzz window setting), undo of a Correct (buzzers reopen, team locked) +
Throw out (TV hides the response) + its undo, Daily Double ($5 minimum: $4 refused; max; judge),
round change to Double (lowest score picks, Double DDs as authored), Final (eligibility, team
switch refused, two left phones sharing one live wager and response box, a team at -$100 wagering
$0, typed responses, Final clock, reveal order, the three-step reveal per team (response, ruling
with wager hidden and score unchanged, wager + score), standings), a tie forced by score adjust and
the tiebreaker played to a winner (untied team refused, wrong reopens, no score changes), reset.
Every state frame the board and the players receive is checked: no response/note/hidden category
title/Final response/other team's typed response or wager before its reveal.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import ClientConnection, connect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mad_xix.auth import SESSION_COOKIE, sign  # noqa: E402
from mad_xix.content import NUM_CATEGORIES, TEAMS  # noqa: E402
from mad_xix.engine import EARLY_LOCKOUT as EARLY  # noqa: E402
from mad_xix.rehearsal import (  # noqa: E402
    DAILY_DOUBLES,
    FINAL_RESPONSE,
    TEAM_NAMES,
    TIEBREAKER_CATEGORY,
    TIEBREAKER_CLUE,
    TIEBREAKER_NOTE,
    TIEBREAKER_RESPONSE,
    all_secrets,
    category_title,
    intro_text,
    note_text,
    response_text,
)

Msg = dict[str, Any]
Pred = Callable[[Msg], bool]

PROFILE, REGION = "cdk", "us-east-1"
SSM_PREFIX = "/z911/game/"
FONT = "anton-regular.woff2"  # board wash / band display face (mad_xix/web/static/fonts)
TYPED = {t: f"smoke typed final {t} zq{i}" for i, t in enumerate(TEAMS)}  # unique markers


class SmokeFailure(AssertionError):
    pass


def check(cond: object, what: str) -> None:
    if not cond:
        raise SmokeFailure(what)


# ---- secrets (in memory only) -----------------------------------------------------------------


def ssm_secret(name: str) -> str:
    out = subprocess.run(
        [
            "aws",
            "ssm",
            "get-parameter",
            "--name",
            SSM_PREFIX + name,
            "--with-decryption",
            "--query",
            "Parameter.Value",
            "--output",
            "text",
            "--profile",
            PROFILE,
            "--region",
            REGION,
        ],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise SystemExit(f"could not read {SSM_PREFIX}{name} from SSM (aws profile {PROFILE})")
    return out.stdout.strip()


def host_cookie() -> str:
    users = [u.strip() for u in ssm_secret("MAD_XIX_HOST_USERS").split(",") if u.strip()]
    if not users:
        raise SystemExit("MAD_XIX_HOST_USERS is empty in SSM")
    payload = {"sub": users[0], "email": "", "name": "smoke test", "exp": time.time() + 600}
    return sign(ssm_secret("MAD_XIX_SESSION_SECRET"), payload, purpose="session")


# ---- leak checks --------------------------------------------------------------------------------

CLUE_SECRETS = [s for s in all_secrets() if s not in (FINAL_RESPONSE, TIEBREAKER_RESPONSE)]
# Host-only text the public view must never carry: clue notes, category intros, tiebreaker note.
NOTES = (
    {note_text(rid, c, r) for rid in ("single", "double") for c in range(1, 7) for r in range(1, 6)}
    | {intro_text(rid, c) for rid in ("single", "double") for c in range(1, 7)}
    | {TIEBREAKER_NOTE}
)


def check_public(state: Msg, viewer: str | None) -> None:
    """Raise if a board/player projection shows anything before its reveal."""
    text = json.dumps(state)
    where = f"{viewer or 'board'} seq {state.get('seq')} phase {state.get('phase')}"
    phase = state["phase"]
    cur = state.get("current") or {}
    for s in CLUE_SECRETS:
        if s in text:
            check(s not in NOTES, f"host note leaked to {where}: {s}")
            check(
                phase == "revealed" and cur.get("response") == s,
                f"response leaked to {where} before reveal: {s}",
            )
    if FINAL_RESPONSE in text:
        check(
            phase == "final_standings" or phase.startswith("tiebreak_"),
            f"Final response leaked to {where}",
        )
    tb = state.get("tiebreak")
    if TIEBREAKER_RESPONSE in text:
        check(tb and tb["outcome"], f"tiebreaker response leaked to {where}")
    if TIEBREAKER_CLUE in text:
        check(tb and phase != "tiebreak_category", f"tiebreaker clue leaked to {where}")
    if cur.get("outcome") == "thrown_out":
        thrown_ok = "response" not in cur and cur.get("clue") is None
        check(thrown_ok, f"thrown-out clue shown to {where}")
    if cur and phase in ("board", "dd_wager"):
        check(cur.get("clue") is None, f"clue text visible to {where}")
    board = state.get("board")
    if board:  # category reveal: a hidden (null) title must not appear anywhere
        for i, cat in enumerate(board["categories"], start=1):
            if cat["title"] is None:
                hidden = category_title(board["round"], i)
                check(hidden not in text, f"hidden category {hidden!r} leaked to {where}")
    fin = state.get("final")
    if fin:
        final_up = ("final_answering", "final_reveal", "final_standings")
        if phase not in final_up and not phase.startswith("tiebreak_"):
            check(fin.get("clue") is None, f"Final clue visible to {where}")
        for team, row in fin["teams"].items():
            own = viewer == team
            if TYPED[team] in text:
                check(own or row["shown"], f"{team}'s typed Final response leaked to {where}")
            if row["wager"] is not None:
                # Final reveal step 3 shows the wager; the ruling (step 2) alone must not.
                check(own or row.get("wager_shown"), f"{team}'s wager leaked to {where}")


# ---- clients ------------------------------------------------------------------------------------


class Client:
    def __init__(self, name: str, ws: ClientConnection, viewer: str | None, public: bool) -> None:
        self.name, self.ws, self.viewer, self.public = name, ws, viewer, public
        self.seen: list[Msg] = []
        self.pos = 0
        self.new = asyncio.Event()
        self.states_checked = 0
        self.failure: SmokeFailure | None = None
        self.reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg["type"] == "state" and self.public:
                    try:
                        check_public(msg["state"], self.viewer)
                    except SmokeFailure as e:
                        self.failure = self.failure or e  # raised by the next expect()
                    self.states_checked += 1
                self.seen.append(msg)
                self.new.set()
        except Exception:
            pass
        finally:
            self.new.set()

    async def send(self, msg: Msg) -> None:
        await self.ws.send(json.dumps(msg))

    def mark(self) -> None:
        """Ignore everything received so far."""
        self.pos = len(self.seen)

    async def expect(self, pred: Pred, what: str, timeout: float = 5.0) -> Msg:
        deadline = time.monotonic() + timeout
        while True:
            if self.failure is not None:
                raise self.failure
            while self.pos < len(self.seen):
                msg = self.seen[self.pos]
                self.pos += 1
                if pred(msg):
                    return msg
            if self.reader.done():
                raise SmokeFailure(f"{self.name}: socket closed waiting for {what}")
            left = deadline - time.monotonic()
            if left <= 0:
                raise SmokeFailure(f"{self.name}: timed out waiting for {what}")
            self.new.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.new.wait(), left)

    async def state(self, pred: Pred, what: str, timeout: float = 5.0) -> Msg:
        msg = await self.expect(lambda m: m["type"] == "state" and pred(m["state"]), what, timeout)
        return dict(msg["state"])

    async def error(self, what: str) -> str:
        return str((await self.expect(lambda m: m["type"] == "error", what))["message"])

    async def buzz(self, ref: str) -> str:
        await self.send({"type": "buzz", "id": ref})
        msg = await self.expect(
            lambda m: m["type"] == "buzz_result" and m.get("id") == ref, f"buzz result {ref}"
        )
        return str(msg["result"])


async def open_client(
    base: str, name: str, hello: Msg, *, cookie: str | None = None
) -> tuple[Client, Msg]:
    parts = urlsplit(base)
    scheme = "wss" if parts.scheme == "https" else "ws"
    headers = {"Origin": f"{parts.scheme}://{parts.netloc}"}
    if cookie:
        headers["Cookie"] = f"{SESSION_COOKIE}={cookie}"
    ws = await connect(f"{scheme}://{parts.netloc}/ws", additional_headers=headers)
    viewer = hello.get("team") if hello["role"] == "player" else None
    c = Client(name, ws, viewer, public=hello["role"] != "host")
    await c.send({"type": "hello", **hello})
    welcome = await c.expect(lambda m: m["type"] == "welcome", "welcome")
    return c, welcome


def latest_state(c: Client) -> Msg:
    return next(dict(m["state"]) for m in reversed(c.seen) if m["type"] == "state")


def scores(state: Msg) -> dict[str, int]:
    return {t["id"]: int(t["score"]) for t in state["teams"]}


def final_is(team: str, key: str, value: object) -> Pred:
    return lambda s: bool(s["final"]) and s["final"]["teams"][team][key] == value


def is_phase(*phases: str) -> Pred:
    return lambda s: s["phase"] in phases


def score_is(team: str, value: int) -> Pred:
    return lambda s: scores(s)[team] == value


def reveal_count_is(n: int) -> Pred:
    return lambda s: s["reveal"]["revealed"] == n


def title_shown(cat: int) -> Pred:
    return lambda s: s["board"]["categories"][cat]["title"] is not None


# ---- the game -----------------------------------------------------------------------------------


class Smoke:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.results: list[tuple[str, bool, str]] = []
        self.devices: dict[str, str] = {}  # phone name -> device id

    def ok(self, name: str, detail: str = "") -> None:
        self.results.append((name, True, detail))
        print(f"PASS  {name}{'  (' + detail + ')' if detail else ''}", flush=True)

    async def http_checks(self, cookie: str) -> None:
        async with httpx.AsyncClient(base_url=self.base, timeout=15) as h:
            for path in ("/mad-xix", "/mad-xix/board", "/mad-xix/host", "/mad-xix/play"):
                r = await h.get(path)
                check(r.status_code == 200, f"GET {path} -> {r.status_code}")
            health = (await h.get("/mad-xix/healthz")).json()
            check(health.get("ok") is True, f"healthz {health}")
            teams = {t["id"]: t["name"] for t in (await h.get("/mad-xix/teams")).json()["teams"]}
            check(teams == TEAM_NAMES, f"active game isn't Demo (teams {teams}); aborting")
            me = (await h.get("/mad-xix/auth/me", cookies={SESSION_COOKIE: cookie})).json()
            check(me.get("host") is True, f"minted host session not accepted: {me}")
            anon = (await h.get("/mad-xix/auth/me")).json()
            check(anon.get("host") is not True, "anonymous /auth/me says host")
            self.ok("http pages, healthz, host session", f"game_id {health['game_id']}")

            r = await h.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Accept": "application/json, text/event-stream"},
            )
            www = r.headers.get("www-authenticate", "")
            meta_url = f"{self.base}/.well-known/oauth-protected-resource"
            check(r.status_code == 401, f"unauthenticated POST /mcp -> {r.status_code}")
            check(f'resource_metadata="{meta_url}"' in www, f"WWW-Authenticate: {www!r}")
            r = await h.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Authorization": "Bearer not-a-real-token"},
            )
            check(r.status_code == 401, f"bogus bearer POST /mcp -> {r.status_code}")
            for path in ("", "/mcp"):
                meta = (await h.get(f"/.well-known/oauth-protected-resource{path}")).json()
                check(meta.get("resource") == f"{self.base}/mcp", f"PRM resource {meta}")
                check(meta.get("authorization_servers"), f"PRM has no authorization server {meta}")
            font = await h.get(f"/mad-xix/static/fonts/{FONT}")
            check(
                font.status_code == 200 and len(font.content) > 1000,
                f"GET font {FONT} -> {font.status_code} ({len(font.content)} bytes)",
            )
            self.ok("board font served", f"{FONT}, {len(font.content)} bytes")
            asm = await h.get("/.well-known/oauth-authorization-server")
            check(
                asm.status_code == 200 and "authorization_endpoint" in asm.json(),
                f"auth server metadata -> {asm.status_code}",
            )
            self.ok("MCP 401 + resource_metadata, protected-resource metadata")

    async def run(self) -> None:
        cookie = host_cookie()
        await self.http_checks(cookie)

        host, hw = await open_client(self.base, "host", {"role": "host"}, cookie=cookie)
        check(hw["authed"] is True, f"host welcome not authed: {hw}")
        everyone = [host]
        try:
            # Safety gates, before anything can change the game: no real phones, and the
            # active game is Demo. Only once both pass may the game be reset.
            baseline = await host.expect(lambda m: m["type"] == "devices", "baseline devices")
            check(
                not any(baseline["teams"].values()),
                f"real player phones are connected ({baseline['teams']}); close every "
                "/mad-xix/play page before running smoke-prod",
            )
            host.pos = 0  # the hello-time state may precede the devices frame
            s = await host.state(lambda s: True, "initial host state")
            names = {t["id"]: t["name"] for t in s["teams"]}
            check(names == TEAM_NAMES, f"active game isn't Demo (teams {names})")
            check(
                s["board"] is not None,
                "active game is in Final; reset Demo from the host phone first",
            )
            titles = [c["title"] for c in s["board"]["categories"]]
            want_titles = [category_title(s["round"], i) for i in range(1, NUM_CATEGORIES + 1)]
            check(titles == want_titles, f"active game isn't Demo (categories {titles})")
        except BaseException:
            with contextlib.suppress(Exception):
                await host.ws.close()
            raise
        self.ok("safety: Demo active, no real phones", f"boards {baseline['boards']}")

        board, _ = await open_client(self.base, "board", {"role": "board"})
        players: dict[str, Client] = {}
        everyone.append(board)
        for name, team in (("L1", "left"), ("L2", "left"), ("C1", "center"), ("R1", "right")):
            dev = self.devices[name] = f"smoke-{name}-{int(time.time())}"
            players[name], _ = await open_client(
                self.base,
                name,
                {"role": "player", "team": team, "device": dev, "name": f"Smoke {name}"},
            )
            everyone.append(players[name])
        self.orig_settings: dict[str, float] | None = None
        self.renamed = False
        try:
            devices = await host.expect(
                lambda m: (
                    m["type"] == "devices" and m["teams"] == {"left": 2, "center": 1, "right": 1}
                ),
                "device counts (did a real phone join?)",
            )
            self.ok("sockets: host authed, board, 4 phones", f"devices {devices['teams']}")
            await self.team_names(host, board)
            await self.settings(host)
            await self.play(host, board, players, everyone)
        finally:
            await self.restore(host)
            with contextlib.suppress(Exception):
                await host.send({"type": "reset_game"})
                await host.state(
                    lambda s: (
                        s["phase"] == "board"
                        and not any(scores(s).values())
                        and s["round"] == "single"
                        and s["control"] is None
                    ),
                    "final reset",
                )
            for c in everyone:
                with contextlib.suppress(Exception):
                    await c.ws.close()
        for c in everyone:
            if c.failure is not None:
                raise c.failure
        checked = sum(c.states_checked for c in everyone)
        self.ok("no response/note/Final/wager leaks in public frames", f"{checked} frames checked")

    async def team_names(self, h: Client, board: Client) -> None:
        """Host renames a team: the TV and /mad-xix/teams show it; then the names go back."""
        new = "Smoke Left"
        board.mark()
        self.renamed = True
        await self.host_cmd(
            h,
            {"type": "set_team_names", "names": {"left": new}},
            lambda s: {t["id"]: t["name"] for t in s["teams"]} == {**TEAM_NAMES, "left": new},
            "host renames left",
        )
        await board.state(
            lambda s: {t["id"]: t["name"] for t in s["teams"]} == {**TEAM_NAMES, "left": new},
            "board shows the new team name",
        )
        async with httpx.AsyncClient(base_url=self.base, timeout=15) as http:
            teams = {t["id"]: t["name"] for t in (await http.get("/mad-xix/teams")).json()["teams"]}
        check(teams == {**TEAM_NAMES, "left": new}, f"/mad-xix/teams after rename {teams}")
        h.mark()
        await h.send({"type": "set_team_names", "names": {"left": "x" * 25}})
        err = await h.error("over-long team name refused")
        check("24" in err, f"long team name error {err!r}")
        await self.restore_names(h)
        self.ok("host team names: rename on TV + /mad-xix/teams, long name refused, restored")

    async def restore_names(self, h: Client) -> None:
        board_names = lambda s: {t["id"]: t["name"] for t in s["teams"]} == TEAM_NAMES  # noqa: E731
        await self.host_cmd(
            h,
            {"type": "set_team_names", "names": dict(TEAM_NAMES)},
            board_names,
            "team names restored",
        )
        async with httpx.AsyncClient(base_url=self.base, timeout=15) as http:
            teams = {t["id"]: t["name"] for t in (await http.get("/mad-xix/teams")).json()["teams"]}
        check(teams == TEAM_NAMES, f"/mad-xix/teams after restore {teams}")
        self.renamed = False

    async def settings(self, h: Client) -> None:
        """set_setting early_lockout round trip + reset_settings; originals restored after."""
        h.pos = 0
        s = await h.state(lambda s: "settings" in s, "host settings")
        self.orig_settings = dict(s["settings"])
        defaults = {k: lim["default"] for k, lim in s["setting_limits"].items()}
        check(defaults.get(EARLY) == 1.0, f"early_lockout default {defaults.get(EARLY)}")
        s = await self.host_cmd(
            h,
            {"type": "set_setting", "key": EARLY, "seconds": 0.5},
            lambda s: s["settings"][EARLY] == 0.5,
            "early_lockout 0.5",
        )
        h.mark()
        await h.send({"type": "set_setting", "key": EARLY, "seconds": 0.6})
        err = await h.error("early_lockout off-step refused")
        check("0.25" in err, f"early_lockout 0.6 error {err!r}")
        await self.host_cmd(
            h, {"type": "reset_settings"}, lambda s: s["settings"] == defaults, "reset_settings"
        )
        orig = self.orig_settings
        await self.restore_settings(h)
        self.ok(
            "settings: early_lockout 0.5 s set, 0.6 refused, reset_settings to defaults, restored",
            f"settings {orig}",
        )
        # Courtesy Hold would turn a leader's buzz into `held`: play with it off. The final
        # restore() (in run's finally) puts the original settings back.
        self.orig_settings = orig
        if orig.get("level_delay", 0) != 0:
            await self.host_cmd(
                h,
                {"type": "set_setting", "key": "level_delay", "seconds": 0},
                lambda s: s["settings"]["level_delay"] == 0,
                "level_delay off for the run",
            )

    async def restore_settings(self, h: Client) -> None:
        orig = self.orig_settings
        if orig is None:
            return
        s = latest_state(h)
        for key, value in orig.items():
            if s["settings"].get(key) != value:
                s = await self.host_cmd(
                    h,
                    {"type": "set_setting", "key": key, "seconds": value},
                    lambda s, k=key, v=value: s["settings"][k] == v,  # type: ignore[misc]
                    f"restore setting {key}",
                )
        check(s["settings"] == orig, f"settings not restored: {s['settings']} != {orig}")
        self.orig_settings = None

    async def restore(self, h: Client) -> None:
        """Best-effort: put back the team names and settings if a failure left them changed."""
        if self.renamed:
            with contextlib.suppress(Exception):
                await self.restore_names(h)
        if self.orig_settings is not None:
            with contextlib.suppress(Exception):
                await self.restore_settings(h)

    async def host_cmd(self, host: Client, msg: Msg, pred: Pred, what: str, t: float = 5) -> Msg:
        host.mark()
        await host.send(msg)
        return await host.state(pred, what, t)

    async def play(
        self, host: Client, board: Client, p: dict[str, Client], everyone: Sequence[Client]
    ) -> None:
        h = host
        s = await self.host_cmd(
            h,
            {"type": "reset_game"},
            lambda s: s["phase"] == "board" and s["round"] == "single" and s["seq"] > 0,
            "reset",
        )
        check(scores(s) == {"left": 0, "center": 0, "right": 0}, f"reset scores {scores(s)}")
        dd = {
            (c, r)
            for c, cat in enumerate(s["board"]["categories"])
            for r, cell in enumerate(cat["cells"])
            if cell["daily_double"]
        }
        want_dd = {(c - 1, r - 1) for c, r in DAILY_DOUBLES["single"]}
        check(dd == want_dd, f"single DDs {dd} != {want_dd}")
        self.ok("reset to fresh Single board; host sees authored Daily Double")

        board.mark()
        await self.host_cmd(
            h,
            {"type": "set_control", "team": "left"},
            lambda s: s["control"] == "left",
            "control left",
        )

        # -- Category reveal: titles hidden, picks refused, revealed one at a time -------------
        bs = await board.state(lambda s: s["control"] == "left", "board after reset")
        titles = [c["title"] for c in bs["board"]["categories"]]
        check(titles == [None] * NUM_CATEGORIES, f"board titles not hidden after reset: {titles}")
        h.mark()
        await h.send({"type": "pick_clue", "cat": 0, "row": 0})
        err = await h.error("pick refused during reveal")
        check("reveal the categories" in err, f"pick during reveal: {err!r}")
        for i in range(1, NUM_CATEGORIES + 1):
            hs = await self.host_cmd(
                h,
                {"type": "reveal_category"},
                reveal_count_is(i),
                f"reveal category {i}",
            )
            check(hs["reveal"]["intro"] == intro_text("single", i), f"intro {i}: {hs['reveal']}")
            bs = await board.state(
                title_shown(i - 1),
                f"board shows category {i}",
            )
            titles = [c["title"] for c in bs["board"]["categories"]]
            shown = [category_title("single", c) for c in range(1, i + 1)]
            check(titles == shown + [None] * (NUM_CATEGORIES - i), f"board titles {titles}")
        self.ok("category reveal: hidden, pick refused, 6 reveals with intro lines")

        # -- Clue A: early buzz, race, wrong + rebound ----------------------------------------
        for c in everyone:
            c.mark()
        await h.send({"type": "pick_clue", "cat": 0, "row": 0})
        bs = await board.state(is_phase("reading"), "board reading")
        check(bs["current"]["clue"] and "response" not in bs["current"], "board reading view")
        rs = await p["R1"].state(is_phase("reading"), "R1 reading")
        lockout = float(latest_state(h)["settings"][EARLY])
        r1 = p["R1"]
        r1.mark()
        await r1.send({"type": "buzz", "id": "early"})
        early = await r1.expect(lambda m: m["type"] == "buzz_result", "early buzz result")
        check(early["result"] == "early" and early["locked_until"], f"early buzz: {early}")
        check(early.get("id") == "early", "early buzz id echoed")
        # locked_until = buzz time + early_lockout; the reading frame was stamped just before the
        # buzz (server clock both ways, so no local clock skew in this).
        locked_for = float(early["locked_until"]) - float(rs["server_time"])
        check(
            lockout <= locked_for < lockout + 1.0,
            f"early lockout {locked_for:.2f}s after the reading frame (setting {lockout} s)",
        )
        await r1.send({"type": "buzz", "id": "early-again"})
        again = await r1.expect(lambda m: m.get("id") == "early-again", "second early buzz")
        # Buzzing again while still reading re-arms the lockout from that buzz.
        check(
            again["result"] == "early" and again["locked_until"] > early["locked_until"],
            f"second early buzz: {again}",
        )
        self.ok(
            f"early buzz -> 'early' + {lockout:g} s lockout (setting); again re-arms it",
            f"locked_until - reading server_time = {locked_for:.2f}s",
        )

        for c in p.values():
            c.mark()
        await h.send({"type": "open_buzzers"})
        await asyncio.gather(*(c.state(is_phase("open"), "open") for c in p.values()))
        results = dict(
            zip(p, await asyncio.gather(*(c.buzz(f"race-{n}") for n, c in p.items())), strict=True)
        )
        winners = [n for n, r in results.items() if r == "won"]
        check(len(winners) == 1, f"buzz race winners {results}")
        team_of = {"L1": "left", "L2": "left", "C1": "center", "R1": "right"}
        w_team = team_of[winners[0]]
        # The winner's teammates get "already_in" (their team has the clue; Z91-1046).
        losers_ok = all(
            r == "already_in" if team_of[n] == w_team else r in ("too_late", "locked_out")
            for n, r in results.items()
            if n != winners[0]
        )
        check(losers_ok, f"buzz race losers {results}")
        race_from = board.pos
        bs = await board.state(
            lambda s: (
                s["phase"] == "answering"
                and s["current"]["buzzed_team"] == w_team
                and s["current"]["buzzed_player"] == f"Smoke {winners[0]}"
                and (s["timer"] or {}).get("kind") == "answer"
            ),
            "board shows winner (team + player name) on the answer clock",
        )
        race = board.seen[race_from : board.pos]
        phases = [m["state"]["phase"] for m in race if m["type"] == "state"]
        check("lead_in" not in phases, f"board saw a lead-in after the buzz: {phases}")
        answer_secs = float(latest_state(h)["settings"]["answer"])
        check(
            bs["timer"]["duration"] == answer_secs and bs["timer"]["remaining"] > answer_secs - 1.5,
            f"answer clock not started at the buzz: {bs['timer']} (setting {answer_secs} s)",
        )
        self.ok(
            "buzz race: exactly one winner, straight to the answer clock (no lead-in)",
            f"{results}, named {bs['current']['buzzed_player']}",
        )

        board.mark()
        s = await self.host_cmd(
            h,
            {"type": "judge", "correct": False},
            lambda s: (
                s["phase"] == "open"
                and w_team in s["current"]["locked_teams"]
                and s["current"]["buzzed_player"] is None
            ),
            "rebound open (buzzed player cleared)",
        )
        check(scores(s)[w_team] == -200, f"wrong answer score {scores(s)}")
        # The board's wrong-answer sound keys on locked_teams growing; check the board saw it.
        await board.state(
            lambda s: s["phase"] == "open" and s["current"]["locked_teams"] == [w_team],
            "board sees the wrong team locked (wrong sound cue)",
        )
        same_team = [n for n in p if team_of[n] == w_team]
        for n in same_team:
            p[n].mark()
            r = await p[n].buzz(f"rebound-{n}")
            check(r == "team_locked", f"{n} after wrong answer: {r}")
        # R1 buzzed early (1 s default lockout): the rebound buzzer is always another phone.
        x_name = next(n for n in ("L1", "C1", "R1") if team_of[n] != w_team)
        await asyncio.sleep(0.3)
        x_team = team_of[x_name]
        r = await p[x_name].buzz("rebound-win")
        check(r == "won", f"rebound buzz by {x_name}: {r}")
        s = await self.host_cmd(
            h, {"type": "judge", "correct": True}, is_phase("revealed"), "revealed after rebound"
        )
        check(scores(s)[x_team] == 200 and s["control"] == x_team, f"rebound {scores(s)}")
        resp = response_text("single", 1, 1)
        await board.state(
            lambda s: s["phase"] == "revealed" and s["current"]["response"] == resp,
            "board shows response after reveal",
        )
        self.ok(
            "wrong answer (-$200) + rebound (team locked, other team +$200, gets control)",
            f"{w_team} wrong, {x_team} right",
        )
        await self.host_cmd(h, {"type": "back_to_board"}, is_phase("board"), "back to board")

        # -- Clue B: dead clue ---------------------------------------------------------------
        before = scores(s)
        await self.host_cmd(
            h, {"type": "pick_clue", "cat": 0, "row": 1}, is_phase("reading"), "pick B"
        )
        t0 = time.monotonic()
        so = await self.host_cmd(h, {"type": "open_buzzers"}, is_phase("open"), "open B")
        window = float(so["timer"]["duration"])  # host buzz-window setting
        s = await h.state(is_phase("revealed"), "dead clue", timeout=window + 4)
        took = time.monotonic() - t0
        check(s["current"]["outcome"] == "dead", f"outcome {s['current']['outcome']}")
        check(scores(s) == before and s["control"] == x_team, "dead clue changed scores/control")
        check(window - 1 < took < window + 3, f"dead after {took:.1f}s (window {window:.0f}s)")
        self.ok(f"dead clue after {window:.0f} s, no score change", f"{took:.1f}s")
        await self.host_cmd(h, {"type": "back_to_board"}, is_phase("board"), "back to board B")

        # -- Clue C: undo a Correct reopens the buzzers; Throw out + its undo ------------------
        y_name = next(n for n in ("C1", "R1", "L1") if team_of[n] != x_team)
        y_team = team_of[y_name]
        await self.host_cmd(
            h, {"type": "pick_clue", "cat": 0, "row": 2}, is_phase("reading"), "pick C"
        )
        await self.host_cmd(h, {"type": "open_buzzers"}, is_phase("open"), "open C")
        p[y_name].mark()
        r = await p[y_name].buzz("c-win")
        check(r == "won", f"clue C buzz by {y_name}: {r}")
        s = await self.host_cmd(
            h, {"type": "judge", "correct": True}, is_phase("revealed"), "C judged correct"
        )
        check(s["control"] == y_team, f"C correct control {s['control']}")
        s = await self.host_cmd(
            h,
            {"type": "undo"},
            lambda s: s["phase"] == "open" and y_team in s["current"]["locked_teams"],
            "undo Correct reopens buzzers",
        )
        check(
            scores(s) == before and s["control"] == x_team and s["timer"]["kind"] == "buzz_window",
            f"undo Correct: {scores(s)} control {s['control']}",
        )
        self.ok("undo of a Correct: points back, team locked, buzzers reopen", f"{y_team} locked")
        board.mark()
        s = await self.host_cmd(
            h,
            {"type": "throw_out"},
            lambda s: s["phase"] == "revealed" and s["current"]["outcome"] == "thrown_out",
            "throw out C",
        )
        check(s["current"]["response"] == response_text("single", 1, 3), "host keeps response")
        await board.state(
            lambda s: s["phase"] == "revealed" and s["current"]["outcome"] == "thrown_out",
            "board shows thrown-out clue",
        )
        s = await self.host_cmd(
            h,
            {"type": "undo"},
            lambda s: s["phase"] == "open" and s["current"]["outcome"] is None,
            "undo throw out",
        )
        await self.host_cmd(
            h,
            {"type": "throw_out"},
            lambda s: s["phase"] == "revealed" and s["current"]["outcome"] == "thrown_out",
            "throw out C again",
        )
        s = await self.host_cmd(h, {"type": "back_to_board"}, is_phase("board"), "board C")
        check(scores(s) == before and s["control"] == x_team, f"after throw out {scores(s)}")
        self.ok("throw out: no response on TV, undo restores it, scores/control unchanged")

        # -- Daily Double -----------------------------------------------------------------------
        ((dc, dr),) = DAILY_DOUBLES["single"]
        board.mark()
        s = await self.host_cmd(
            h,
            {"type": "pick_clue", "cat": dc - 1, "row": dr - 1},
            is_phase("dd_wager"),
            "DD wager phase",
        )
        check(
            s["current"]["daily_double"] and s["current"]["max_wager"] == 1000,
            f"DD max wager {s['current'].get('max_wager')}",
        )
        await board.state(
            lambda s: s["phase"] == "dd_wager" and s["current"]["clue"] is None,
            "board DD splash without clue",
        )
        h.mark()
        await h.send({"type": "set_wager", "amount": 5000})
        err = await h.error("over-max wager rejected")
        check("between" in err, f"wager error {err!r}")
        h.mark()
        await h.send({"type": "set_wager", "amount": 4})
        err = await h.error("DD wager under $5 rejected")
        check("at least $5" in err, f"DD minimum error {err!r}")
        await self.host_cmd(
            h,
            {"type": "set_wager", "amount": 300},
            lambda s: s["phase"] == "reading" and s["current"]["wager"] == 300,
            "DD wager set",
        )
        await self.host_cmd(
            h,
            {"type": "open_buzzers"},
            lambda s: s["phase"] == "answering" and s["current"]["buzzed_team"] == x_team,
            "DD answering",
        )
        p["C1"].mark()
        r = await p["C1"].buzz("dd-buzz")
        check(r == "ignored", f"buzz during DD: {r}")
        s = await self.host_cmd(
            h, {"type": "judge", "correct": True}, is_phase("revealed"), "DD judged"
        )
        check(scores(s)[x_team] == 500, f"DD score {scores(s)}")
        self.ok(
            "Daily Double: $4 and over-max refused, wager $300, buzzers ignored, judged +$300",
            f"{x_team}",
        )
        await self.host_cmd(h, {"type": "back_to_board"}, is_phase("board"), "back to board DD")

        # -- Round change ---------------------------------------------------------------------
        sc = scores(s)
        lowest = min(TEAMS, key=lambda t: (sc[t], TEAMS.index(t)))
        s = await self.host_cmd(
            h,
            {"type": "end_round"},
            lambda s: s["round"] == "double" and s["phase"] == "board",
            "Double round",
        )
        check(s["control"] == lowest, f"Double control {s['control']} != lowest {lowest}")
        check(s["board"]["categories"][0]["cells"][0]["value"] == 400, "Double values")
        bs = await board.state(lambda s: s["round"] == "double", "board in Double")
        titles = [c["title"] for c in bs["board"]["categories"]]
        check(titles == [None] * NUM_CATEGORIES, f"Double titles not hidden: {titles}")
        s = await self.host_cmd(
            h,
            {"type": "reveal_all_categories"},
            lambda s: s["reveal"]["next"] is None,
            "reveal all Double categories",
        )
        await board.state(
            lambda s: None not in [c["title"] for c in s["board"]["categories"]],
            "board shows Double categories",
        )
        self.ok(
            "round change to Double; lowest score picks; titles hidden, then Reveal all",
            f"control {lowest}",
        )

        # -- Double: make every team positive -------------------------------------------------
        phone = {"left": "L1", "center": "C1", "right": "R1"}
        row = 0
        for team in TEAMS:
            if scores(s)[team] > 0:
                continue
            ps = await self.host_cmd(
                h,
                {"type": "pick_clue", "cat": 0, "row": row},
                is_phase("reading"),
                f"pick D row {row}",
            )
            dd = {
                (c, r)
                for c, cat in enumerate(ps["board"]["categories"])
                for r, cell in enumerate(cat["cells"])
                if cell["daily_double"]
            }
            want_dd = {(c - 1, r - 1) for c, r in DAILY_DOUBLES["double"]}
            check(dd == want_dd, f"Double DDs {dd} != {want_dd}")
            await self.host_cmd(h, {"type": "open_buzzers"}, is_phase("open"), "open D")
            p[phone[team]].mark()
            r = await p[phone[team]].buzz(f"d-{team}")
            check(r == "won", f"{team} buzz in Double: {r}")
            s = await self.host_cmd(
                h, {"type": "judge", "correct": True}, is_phase("revealed"), "judge D"
            )
            await self.host_cmd(h, {"type": "back_to_board"}, is_phase("board"), "board D")
            row += 1
        sc = scores(s)
        check(all(v > 0 for v in sc.values()), f"scores before Final {sc}")
        self.ok("Double clues played; Double DDs as authored", f"scores {sc}")
        # Right goes below zero (score adjust) so Final has a team that can only wager $0.
        s = await self.host_cmd(
            h,
            {"type": "adjust_score", "team": "right", "delta": -(sc["right"] + 100)},
            lambda s: scores(s)["right"] == -100,
            "adjust right to -$100",
        )
        sc = scores(s)

        # -- Final ------------------------------------------------------------------------------
        for c in everyone:
            c.mark()
        s = await self.host_cmd(h, {"type": "end_round"}, is_phase("final_wagers"), "Final wagers")
        check(sorted(s["final"]["eligible"]) == sorted(TEAMS), f"eligible {s['final']['eligible']}")
        bs = await board.state(is_phase("final_wagers"), "board Final wagers")
        check(bs["final"]["clue"] is None, "Final clue visible during wagers")
        too_much = sc["left"] + 1
        p["L1"].mark()
        await p["L1"].send({"type": "final_wager", "amount": too_much})
        err = await p["L1"].error("Final wager over score rejected")
        check("between" in err, f"Final wager error {err!r}")
        p["R1"].mark()
        await p["R1"].send({"type": "final_wager", "amount": 1})
        err = await p["R1"].error("Final wager $1 at -$100 rejected")
        check("between $0 and $0" in err, f"Final wager error at -$100 {err!r}")
        # Team lock: a phone can't switch teams during Final (same team is fine).
        l2_hello = {"type": "hello", "role": "player", "device": self.devices["L2"]}
        p["L2"].mark()
        await p["L2"].send({**l2_hello, "team": "center", "name": "Smoke L2"})
        err = await p["L2"].error("team switch refused during Final")
        check(err == "teams are locked during Final", f"team switch error {err!r}")
        await p["L2"].send({**l2_hello, "team": "left", "name": "Smoke L2"})
        w = await p["L2"].expect(lambda m: m["type"] == "welcome", "L2 rejoins left")
        check(w["team"] == "left", f"L2 rejoin welcome {w}")
        # One shared live wager box: L2 types, L1 sees it; then L1 overwrites (last write wins).
        p["L1"].mark()
        await p["L2"].send({"type": "final_wager", "amount": 1})
        await p["L1"].state(final_is("left", "wager", 1), "L1 sees L2's live wager")
        wagers = {"left": min(100, sc["left"]), "center": sc["center"], "right": 0}
        for wteam, amount in wagers.items():
            await p[phone[wteam]].send({"type": "final_wager", "amount": amount})
        s = await h.state(
            lambda s: all(v["wager_submitted"] for v in s["final"]["teams"].values()),
            "all wagers in",
        )
        ls = await p["L2"].state(
            lambda s: s["final"]["teams"]["left"]["wager"] == wagers["left"],
            "L2 sees L1's wager (last write wins)",
        )
        check(ls["final"]["teams"]["center"]["wager"] is None, "left sees center's wager")
        self.ok(
            "Final: every team plays (right at -$100 wagers $0, $1 refused); team switch refused;"
            " two left phones share one live wager box"
        )
        await self.host_cmd(h, {"type": "lock_wagers"}, is_phase("final_locked"), "locked")
        sf = await self.host_cmd(
            h, {"type": "reveal_final_clue"}, is_phase("final_answering"), "Final clue"
        )
        final_secs = float(sf["timer"]["duration"])  # host Final clock setting
        bs = await board.state(
            lambda s: s["phase"] == "final_answering" and s["final"]["clue"],
            "board shows Final clue",
        )
        t0 = time.monotonic()
        # Shared live response box: L2's partial text (trailing space kept) reaches L1, then L1's
        # edit reaches L2; the last saved text is what the reveal shows.
        partial = TYPED["left"][:10] + " "
        p["L1"].mark()
        await p["L2"].send({"type": "final_response", "response": partial})
        await p["L1"].state(final_is("left", "response", partial), "L1 sees L2's live response")
        p["L2"].mark()
        for team in TEAMS:
            await p[phone[team]].send({"type": "final_response", "response": TYPED[team]})
        await h.state(
            lambda s: all(v["response_submitted"] for v in s["final"]["teams"].values()),
            "all responses in",
        )
        await p["L2"].state(final_is("left", "response", TYPED["left"]), "L2 sees L1's response")
        self.ok("Final: eligibility, wager limits, private wagers, shared live responses")

        s = await h.state(is_phase("final_reveal"), "Final clock ends", timeout=final_secs + 10)
        took = time.monotonic() - t0
        order = s["final"]["reveal_order"]
        want_order = sorted(TEAMS, key=lambda t: (sc[t], TEAMS.index(t)))
        check(order == want_order, f"reveal order {order} != {want_order}")
        verdict = dict(zip(order, (True, False, True), strict=True))
        for rteam in order:
            board.mark()
            await self.host_cmd(
                h,
                {"type": "show_final_response"},
                final_is(rteam, "shown", True),
                f"show {rteam}",
            )
            await board.state(
                final_is(rteam, "response", TYPED[rteam]), f"board shows {rteam}'s response"
            )
            # Step 2: the ruling goes public; the wager stays hidden and no score moves.
            before = scores(s)
            board.mark()
            s = await self.host_cmd(
                h,
                {"type": "judge", "correct": verdict[rteam]},
                final_is(rteam, "correct", verdict[rteam]),
                f"rule {rteam}",
            )
            check(scores(s) == before, f"score moved at {rteam}'s ruling: {scores(s)} != {before}")
            bs = await board.state(
                final_is(rteam, "correct", verdict[rteam]), f"board {rteam} ruled"
            )
            check(bs["final"]["teams"][rteam]["wager"] is None, f"{rteam}'s wager shown at ruling")
            check(scores(bs) == before, f"board score moved at {rteam}'s ruling")
            check(bs["final"]["current_team"] == rteam, f"reveal moved on at {rteam}'s ruling")
            # Step 3: the wager shows and the score moves; then on to the next team.
            delta = wagers[rteam] if verdict[rteam] else -wagers[rteam]
            board.mark()
            s = await self.host_cmd(
                h,
                {"type": "reveal_final_wager"},
                final_is(rteam, "wager_shown", True),
                f"show {rteam}'s wager",
            )
            check(
                scores(s) == {**before, rteam: before[rteam] + delta},
                f"{rteam}'s score after wager {scores(s)}",
            )
            bs = await board.state(final_is(rteam, "wager_shown", True), f"board {rteam} wager")
            check(bs["final"]["teams"][rteam]["wager"] == wagers[rteam], f"board {rteam} wager")
            check(scores(bs)[rteam] == before[rteam] + delta, f"board {rteam} score after wager")
        s = await self.host_cmd(
            h, {"type": "show_standings"}, is_phase("final_standings"), "standings"
        )
        want = {t: sc[t] + (wagers[t] if verdict[t] else -wagers[t]) for t in TEAMS}
        check(scores(s) == want, f"final scores {scores(s)} != {want}")
        bs = await board.state(
            lambda s: s["phase"] == "final_standings" and s["final"]["response"] == FINAL_RESPONSE,
            "board standings with Final response",
        )
        check(scores(bs) == want, "board final scores")
        self.ok(
            f"Final: {final_secs:.0f} s clock, reveal lowest-first in 3 steps (response, ruling"
            " with score unchanged, wager + score), standings",
            f"clock {took:.0f}s, scores {want}",
        )
        await self.tiebreaker(h, board, p, {t: v for t, v in want.items()})

    async def tiebreaker(
        self, h: Client, board: Client, p: dict[str, Client], final: dict[str, int]
    ) -> None:
        """Force a tie for first (score adjust) and play the tiebreaker to a winner."""
        top = max(final.values()) + 100
        tied = ["left", "center"]
        for team in tied:
            s = await self.host_cmd(
                h,
                {"type": "adjust_score", "team": team, "delta": top - final[team]},
                score_is(team, top),
                f"adjust {team} to the tie",
            )
        tie = scores(s)
        status = s["tiebreaker"]
        check(status["can_play"] and status["tied"] == tied, f"tiebreaker status {status}")
        board.mark()
        s = await self.host_cmd(
            h, {"type": "play_tiebreaker"}, is_phase("tiebreak_category"), "play tiebreaker"
        )
        bs = await board.state(is_phase("tiebreak_category"), "board tiebreaker category")
        btb = bs["tiebreak"]
        check(btb["category"] == TIEBREAKER_CATEGORY, f"board tiebreak category {btb}")
        check(btb["clue"] is None and btb["tied"] == tied, f"board tiebreak before clue {btb}")
        await self.host_cmd(
            h, {"type": "show_tiebreaker_clue"}, is_phase("tiebreak_reading"), "tiebreak clue"
        )
        await board.state(
            lambda s: s["phase"] == "tiebreak_reading" and s["tiebreak"]["clue"] == TIEBREAKER_CLUE,
            "board shows tiebreaker clue",
        )
        await self.host_cmd(h, {"type": "open_buzzers"}, is_phase("tiebreak_open"), "tb open")
        await asyncio.gather(
            *(c.state(is_phase("tiebreak_open"), "tb open") for c in (p["R1"], p["C1"]))
        )
        r = await p["R1"].buzz("tb-right")
        check(r == "team_locked", f"untied team's tiebreaker buzz: {r}")
        r = await p["C1"].buzz("tb-center")
        check(r == "won", f"center tiebreaker buzz: {r}")
        await board.state(
            lambda s: (
                s["phase"] == "tiebreak_answering"
                and s["tiebreak"]["buzzed_player"] == "Smoke C1"
                and (s["timer"] or {}).get("kind") == "answer"
            ),
            "board shows the tiebreaker buzzer's name",
        )
        s = await self.host_cmd(
            h,
            {"type": "judge", "correct": False},
            lambda s: s["phase"] == "tiebreak_open" and s["tiebreak"]["locked_teams"] == ["center"],
            "tiebreak wrong reopens for left",
        )
        check(scores(s) == tie, f"tiebreak wrong changed scores {scores(s)}")
        await asyncio.sleep(0.3)
        r = await p["L2"].buzz("tb-left")
        check(r == "won", f"left tiebreaker buzz: {r}")
        board.mark()
        s = await self.host_cmd(
            h,
            {"type": "judge", "correct": True},
            lambda s: s["phase"] == "tiebreak_done" and s["tiebreak"]["winner"] == "left",
            "tiebreak won",
        )
        check(scores(s) == tie, f"tiebreak win changed scores {scores(s)}")
        bs = await board.state(
            lambda s: (
                s["phase"] == "tiebreak_done"
                and s["tiebreak"]["outcome"] == "won"
                and s["tiebreak"]["response"] == TIEBREAKER_RESPONSE
            ),
            "board shows tiebreak winner + response",
        )
        check(bs["tiebreak"]["winner"] == "left", f"board winner {bs['tiebreak']}")
        s = await self.host_cmd(
            h, {"type": "show_standings"}, is_phase("final_standings"), "standings after tie"
        )
        check(
            s["tiebreak"]["winner"] == "left" and not s["tiebreaker"]["can_play"],
            f"standings after tiebreaker {s['tiebreak']} {s['tiebreaker']}",
        )
        check(scores(s) == tie, f"scores after tiebreaker {scores(s)}")
        self.ok(
            "tiebreaker: forced tie by adjust, untied team refused, wrong reopens, winner,"
            " no score changes",
            f"tied {tied} at ${top}, winner left",
        )


async def amain(base: str) -> int:
    smoke = Smoke(base)
    try:
        await smoke.run()
    except SmokeFailure as e:
        print(f"FAIL  {e}", flush=True)
        return 1
    print(f"\nALL PASS ({len(smoke.results)} checks) against {base}; Demo was reset.")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="https://z911empire.com")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(amain(args.base)))


if __name__ == "__main__":
    main()
