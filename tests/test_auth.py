"""Clerk auth: signed cookies, token verification, host sign-in, and /mcp over real HTTP."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.datastructures import Headers
from websockets.asyncio.client import connect

from mad_xix.auth import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    VERIFY_MAX,
    TokenVerifier,
    clerk_frontend_api,
    host_user_from_cookies,
    parse_user_list,
    sign,
    unsign,
)
from tests.authkit import (
    ISSUER,
    PUBLISHABLE_KEY,
    STEVE,
    STRANGER,
    FakeClerk,
    auth_config,
    session_cookie,
)
from tests.test_server import game_server, host_page, run

# ---- pure helpers ----------------------------------------------------------------------------


def test_frontend_api_from_publishable_key() -> None:
    assert clerk_frontend_api(PUBLISHABLE_KEY) == ISSUER
    live = "pk_live_" + base64.b64encode(b"clerk.apps.example.com$").decode().rstrip("=")
    assert clerk_frontend_api(live) == "https://clerk.apps.example.com"
    with pytest.raises(ValueError):
        clerk_frontend_api("nonsense")


def test_user_list_parsing() -> None:
    assert parse_user_list(" user_a, ,user_b ") == {"user_a", "user_b"}
    assert parse_user_list("") == frozenset()


def test_signed_values_reject_tampering_expiry_and_wrong_purpose() -> None:
    v = sign("k", {"sub": "u", "exp": 2_000}, purpose="session")
    assert unsign("k", v, purpose="session", now=1_000) == {
        "sub": "u",
        "exp": 2_000,
        "p": "session",
    }
    assert unsign("k", v, purpose="session", now=3_000) is None  # expired
    assert unsign("k", v, purpose="login", now=1_000) is None  # a login cookie isn't a session
    assert unsign("other", v, purpose="session", now=1_000) is None  # wrong key
    body, mac = v.split(".")
    forged = base64.urlsafe_b64encode(b'{"sub":"x","exp":9e9,"p":"session"}').decode()
    assert unsign("k", f"{forged}.{mac}", purpose="session", now=1_000) is None
    for junk in (None, "", "a.b.c", "x.y", f"{body}."):
        assert unsign("k", junk, purpose="session", now=1_000) is None


def test_ws_host_user_needs_allowlist_and_same_origin() -> None:
    cfg = auth_config()

    def who(cookie: str, origin: str | None = None) -> str | None:
        h = {"host": "127.0.0.1:8911"} | ({"origin": origin} if origin else {})
        return host_user_from_cookies(cfg, Headers(h), {SESSION_COOKIE: cookie})

    assert who(session_cookie()) == STEVE
    assert who(session_cookie(), "http://127.0.0.1:8911") == STEVE
    assert who(session_cookie(), "https://evil.example") is None
    assert who(session_cookie(STRANGER)) is None
    assert who("garbage") is None
    cross = Headers({"host": "127.0.0.1:8911", "sec-fetch-site": "cross-site"})
    assert host_user_from_cookies(cfg, cross, {SESSION_COOKIE: session_cookie()}) is None


def test_short_session_secret_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mad_xix.server import config_from_env

    monkeypatch.chdir(tmp_path)  # no ./.env
    for k in ("CLERK_SECRET_KEY", "MAD_XIX_OAUTH_CLIENT_ID", "MAD_XIX_OAUTH_CLIENT_SECRET"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", PUBLISHABLE_KEY)
    monkeypatch.setenv("MAD_XIX_SESSION_SECRET", "too-short")
    with pytest.raises(SystemExit, match="at least 32 bytes"):
        config_from_env()
    monkeypatch.setenv("MAD_XIX_SESSION_SECRET", "y" * 32)
    assert config_from_env().auth.session_secret == "y" * 32


# ---- bearer token verification ---------------------------------------------------------------


def verify(fake: FakeClerk, *tokens: str) -> list[str | None]:
    async def body() -> list[str | None]:
        client = fake.client()
        v = TokenVerifier(auth_config(), lambda: client)
        out = [await v.verify(t) for t in tokens]
        await client.aclose()
        return out

    return asyncio.run(body())


def test_jwt_access_tokens_are_checked_against_the_jwks() -> None:
    fake = FakeClerk()
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    good = fake.jwt_token()
    results = verify(
        fake,
        good,
        good,  # cached: no second JWKS fetch
        fake.jwt_token(STRANGER),  # valid token; the allowlist is McpAuth's job
        fake.jwt_token(typ="JWT"),  # a Clerk session token, not an OAuth access token
        fake.jwt_token(iss="https://clerk.other.example"),
        fake.jwt_token(exp_in=-60),
        fake.jwt_token(key=other_key),
        fake.jwt_token(kid="unknown"),
    )
    assert results == [STEVE, STEVE, STRANGER, None, None, None, None, None]
    assert fake.jwks_fetches == 1  # unknown kid refetch is rate-limited


def test_opaque_tokens_go_through_the_backend_api() -> None:
    fake = FakeClerk()
    ok = fake.opaque()
    results = verify(
        fake,
        ok,
        ok,
        fake.opaque(revoked=True),
        fake.opaque(expired=True),
        fake.opaque(expiration=1_000),  # long past (ms)
        "oat_unknown",
    )
    assert results == [STEVE, STEVE, None, None, None, None]
    assert fake.verify_calls == 5  # the repeat was served from cache


def test_junk_bearers_cant_burn_the_clerk_backend_api() -> None:
    fake = FakeClerk()
    # Not Clerk-shaped: rejected without any network call.
    assert verify(fake, "junk", "Bearer", "x" * 40, "oat_" + "x" * 600) == [None] * 4
    assert fake.verify_calls == 0
    # Unknown oat_ tokens: a repeat is served from the negative cache ...
    assert verify(fake, "oat_nope", "oat_nope") == [None, None]
    assert fake.verify_calls == 1
    # ... and distinct ones are capped per window (later ones fail closed without a call).
    fake.verify_calls = 0
    flood = [f"oat_flood{i}" for i in range(VERIFY_MAX + 20)]
    assert verify(fake, *flood) == [None] * len(flood)
    assert fake.verify_calls == VERIFY_MAX


def test_tokens_issued_to_the_host_sign_in_app_are_refused() -> None:
    fake = FakeClerk()
    login_app = auth_config().oauth_client_id
    results = verify(
        fake,
        fake.jwt_token(client_id=login_app),
        fake.opaque(client_id=login_app),
        fake.jwt_token(client_id="claude-dcr"),
    )
    assert results == [None, None, STEVE]


# ---- host sign-in over HTTP ------------------------------------------------------------------


async def _login_flow(tmp_path: Path) -> None:
    fake = FakeClerk()
    async with (
        game_server(tmp_path, fake) as addr,
        # Requests carry the public origin's Host, as they would through CloudFront.
        httpx.AsyncClient(base_url=f"http://{addr}", headers={"Host": "127.0.0.1:8911"}) as http,
        httpx.AsyncClient(base_url=f"http://{addr}") as other_host,
    ):
        assert (await http.get("/mad-xix/auth/me")).json() == {"signed_in": False, "host": False}

        # Login opened on another host (www, localhost) first moves to the public origin.
        r = await other_host.get("/mad-xix/auth/login", params={"next": "/mad-xix/host?x=1"})
        assert r.status_code == 302 and LOGIN_COOKIE not in r.headers.get("set-cookie", "")
        assert r.headers["location"] == (
            "http://127.0.0.1:8911/mad-xix/auth/login?next=%2Fmad-xix%2Fhost%3Fx%3D1"
        )

        r = await http.get("/mad-xix/auth/login", params={"next": "https://evil.example/"})
        assert r.status_code == 302
        url = urlsplit(r.headers["location"])
        assert f"{url.scheme}://{url.netloc}{url.path}" == f"{ISSUER}/oauth/authorize"
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert q["client_id"] == "client-id" and q["response_type"] == "code"
        assert q["redirect_uri"] == "http://127.0.0.1:8911/mad-xix/auth/callback"
        assert q["code_challenge_method"] == "S256" and "openid" in q["scope"]
        set_cookie = r.headers["set-cookie"]
        assert LOGIN_COOKIE in set_cookie and "HttpOnly" in set_cookie
        assert "Secure" not in set_cookie  # plain-http dev origin

        # Wrong state: bounced back to the host page with an error, no session.
        bad = await http.get("/mad-xix/auth/callback", params={"code": "c", "state": "nope"})
        assert bad.status_code == 302 and "auth_error" in bad.headers["location"]
        assert SESSION_COOKIE not in http.cookies

        # Clerk redirects back with a code: exchanged with the PKCE verifier, session set.
        r = await http.get("/mad-xix/auth/login")
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        challenge = parse_qs(urlsplit(r.headers["location"]).query)["code_challenge"][0]
        fake.codes["code-1"] = STEVE
        r = await http.get("/mad-xix/auth/callback", params={"code": "code-1", "state": state})
        assert r.status_code == 302 and r.headers["location"] == "/mad-xix/host"
        token_req = next(q for q in fake.requests if q.url.path == "/oauth/token")
        verifier = parse_qs(token_req.content.decode())["code_verifier"][0]
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        assert digest.rstrip(b"=").decode() == challenge
        assert token_req.headers["authorization"].startswith("Basic ")
        me = (await http.get("/mad-xix/auth/me")).json()
        assert me | {"email": "", "name": ""} == {
            "signed_in": True,
            "host": True,
            "user_id": STEVE,
            "email": "",
            "name": "",
        }

        # The cookie the browser now holds makes its WebSocket a host.
        cookie = http.cookies[SESSION_COOKIE]
        hdrs = {"Cookie": f"{SESSION_COOKIE}={cookie}"}
        async with connect(f"ws://{addr}/ws", additional_headers=hdrs) as ws:
            await ws.send(json.dumps({"type": "hello", "role": "host"}))
            assert json.loads(await ws.recv())["authed"] is True

        # Logout: POST only, and not from another site.
        assert (await http.get("/mad-xix/auth/logout")).status_code == 405
        evil = {"Origin": "https://evil.example"}
        assert (await http.post("/mad-xix/auth/logout", headers=evil)).status_code == 403
        assert (await http.get("/mad-xix/auth/me")).json()["signed_in"] is True
        same = {"Origin": "http://127.0.0.1:8911", "Sec-Fetch-Site": "same-origin"}
        assert (await http.post("/mad-xix/auth/logout", headers=same)).status_code == 303
        assert (await http.get("/mad-xix/auth/me")).json()["signed_in"] is False

        # A Clerk user who isn't allowlisted signs in fine but isn't the host.
        r = await http.get("/mad-xix/auth/login")
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        fake.codes["code-2"] = STRANGER
        await http.get("/mad-xix/auth/callback", params={"code": "code-2", "state": state})
        me = (await http.get("/mad-xix/auth/me")).json()
        assert me["signed_in"] is True and me["host"] is False and me["user_id"] == STRANGER

        # Clerk-side failures bounce back with a message.
        r = await http.get("/mad-xix/auth/callback", params={"error": "access_denied"})
        assert "access_denied" in r.headers["location"]


def test_host_sign_in_flow(tmp_path: Path) -> None:
    run(_login_flow, tmp_path)


# ---- /mcp over HTTP --------------------------------------------------------------------------


async def _mcp_http(tmp_path: Path) -> None:
    fake = FakeClerk()
    async with (
        game_server(tmp_path, fake) as addr,
        httpx.AsyncClient(base_url=f"http://{addr}") as http,
    ):
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "0"},
            },
        }
        accept = {"Accept": "application/json, text/event-stream"}

        # Discovery: 401 points at the protected-resource metadata, which names Clerk.
        r = await http.post("/mcp", json=init, headers=accept)
        assert r.status_code == 401
        www = r.headers["www-authenticate"]
        assert www.startswith("Bearer ") and "invalid_token" not in www
        meta_url = www.split('resource_metadata="')[1].split('"')[0]
        assert meta_url == "http://127.0.0.1:8911/.well-known/oauth-protected-resource"
        for path in (
            "/.well-known/oauth-protected-resource",
            "/.well-known/oauth-protected-resource/mcp",
        ):
            meta = (await http.get(path)).json()
            assert meta["resource"] == "http://127.0.0.1:8911/mcp"
            assert meta["authorization_servers"] == [ISSUER]
        assert (await http.get("/.well-known/oauth-authorization-server")).json()[
            "issuer"
        ] == ISSUER
        assert (await http.options("/mcp")).status_code == 204

        bad = await http.post("/mcp", json=init, headers=accept | {"Authorization": "Bearer junk"})
        assert bad.status_code == 401 and 'error="invalid_token"' in bad.headers["www-authenticate"]
        stranger = {"Authorization": f"Bearer {fake.jwt_token(STRANGER)}"}
        assert (await http.post("/mcp", json=init, headers=accept | stranger)).status_code == 403

        # Steve (opaque and JWT tokens both work) drives the tools with the official client.
        for token in (fake.opaque(), fake.jwt_token()):
            auth = {"Authorization": f"Bearer {token}"}
            async with (
                httpx2.AsyncClient(headers=auth, timeout=10) as h2,
                Client(streamable_http_client(f"http://{addr}/mcp", http_client=h2)) as c,
            ):
                names = {t.name for t in (await c.list_tools()).tools}
                assert {"set_category", "validate_game"} <= names
                r2 = await c.call_tool("list_games", {})
                assert r2.structured_content == {
                    "games": [
                        {
                            "id": 1,
                            "name": "Test",
                            "active": True,
                            "updated_at": r2.structured_content["games"][0]["updated_at"],
                        }
                    ]
                }

        # An edit to the active game reaches a connected board without disturbing the game.
        # (Titles are hidden from the board until revealed, so the host reveals them first.)
        async with host_page(addr) as host:
            await host.send({"type": "reveal_all_categories"})
            await host.state(lambda s: s["reveal"]["next"] is None)
        auth = {"Authorization": f"Bearer {fake.jwt_token()}"}
        async with (
            connect(f"ws://{addr}/ws") as board,
            httpx2.AsyncClient(headers=auth, timeout=10) as h2,
            Client(streamable_http_client(f"http://{addr}/mcp", http_client=h2)) as c,
        ):
            await board.send(json.dumps({"type": "hello", "role": "board"}))
            await c.call_tool(
                "set_category",
                {
                    "round": "single",
                    "category": 2,
                    "title": "Live Edit",
                    "clues": [{"clue": f"c{i}", "response": f"r{i}"} for i in range(5)],
                },
            )
            while True:
                msg = json.loads(await asyncio.wait_for(board.recv(), 3))
                if msg["type"] == "state" and "Live Edit" in json.dumps(msg["state"]):
                    assert msg["state"]["phase"] == "board"
                    break


def test_mcp_endpoint_auth_and_tools_over_http(tmp_path: Path) -> None:
    run(_mcp_http, tmp_path)
